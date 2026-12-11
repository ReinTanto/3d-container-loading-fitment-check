"""Core 3D bin-packing feasibility solver.

Algorithm: extreme-points constructive heuristic, accelerated with a 3D
interval tree (octree) for fast overlap and "top of supporting boxes"
queries (see ``octree.py``).

1. Expand product quantities into individual units.
2. Sort units by volume, largest first (ties broken by product id, then
   unit index, so the result is deterministic).
3. For each unit, try all 6 axis-aligned rotations. For each rotation,
   look for the lowest valid position among "extreme points" — candidate
   positions derived from the corners of already-placed boxes. A position
   is valid when the unit's AABB does not overlap any already-placed box
   and stays inside the container.
4. A unit that does not fit now may fit after later (smaller) units are
   placed, so placement is done in bounded multi-pass: stop a pass at the
   first failure, and only retry if a later unit was placed (which is what
   changes the arrangement).
5. Products flagged `vertical_stack_only` may only be supported by units of
   the same product (or the floor), so they form vertical columns of
   themselves only.
6. Cylinder products with `packing="staggered"` are placed upright with
   their true circular footprint in offset (zigzag) rows that nest into the
   gaps between neighbours, the way cylinders are actually loaded; their
   lying-down rotations still use the bounding box.
7. All units placed -> fits; otherwise the first unit that could not be
   placed is reported.

Honesty caveat: a "fits" answer is reliable (a valid placement is
returned). A "does not fit" answer means this heuristic did not find an
arrangement; it is not a proof that none exists.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import permutations

from .octree import Octree


@dataclass(frozen=True)
class Box:
    """The container. Dimensions in the caller's units."""

    length: float
    width: float
    height: float
    max_weight: float | None = None


@dataclass(frozen=True)
class Product:
    """A product type. Quantity is expanded into individual units.

    `orientation` controls how the unit may be rotated:
      - "any"   (default): all 6 axis-aligned rotations are tried.
      - "fixed": the unit must keep its given orientation (height stays
        vertical); only the length/width swap is allowed, since turning a
        box 90° about the vertical axis is usually fine.

    `vertical_stack_only` restricts *what may support* a unit: when true, a
    unit may only stand on the floor or on top of units of the *same*
    product — it can never rest on a different product, so the product can
    only be stacked vertically with itself (columns of one product only).
    Other products may still be placed on top of such a column; the
    constraint is about what *this* product is stacked on.

    `packing` is the layout for cylinder products (it is ignored for
    rectangles):
      - "grid"      (default): the unit is packed on a square grid at box
        corners, using its bounding box (conservative, corner-based).
      - "staggered": upright units are packed with their true circular
        footprint in offset (zigzag) rows that nest into the gaps between
        neighbours, the way cylinders are actually loaded. Lying-down
        rotations still use the bounding box.
    """

    id: str
    length: float
    width: float
    height: float
    quantity: int
    weight: float | None = None
    orientation: str = "any"
    vertical_stack_only: bool = False
    packing: str = "grid"


@dataclass
class Placement:
    """Where one unit sits. (x, y, z) is the corner at the container
    origin; (dx, dy, dz) are the placed (possibly rotated) dimensions."""

    product_id: str
    unit: int
    x: float
    y: float
    z: float
    dx: float
    dy: float
    dz: float

    def volume(self) -> float:
        return self.dx * self.dy * self.dz


@dataclass
class CheckResult:
    fits: bool
    units_total: int
    units_placed: int
    box_volume: float
    used_volume: float
    remaining_volume: float
    remaining_volume_pct: float
    used_volume_pct: float
    total_weight: float
    max_weight: float | None
    weight_ok: bool
    placements: list[Placement] = field(default_factory=list)
    first_unplaced: tuple[str, int] | None = None


def _rotations(l: float, w: float, h: float, orientation: str = "any") -> list[tuple[float, float, float]]:
    """Allowed orientations of a box.

    - "any": all 6 distinct axis-aligned permutations.
    - "fixed": height stays vertical; only the (l, w) base swap is allowed.
    """
    if orientation == "fixed":
        return list(dict.fromkeys([(l, w, h), (w, l, h)]))
    return list(dict.fromkeys(permutations((l, w, h))))


def check(box: Box, products: list[Product]) -> CheckResult:
    """Run the fitment check. Deterministic."""
    if box.length <= 0 or box.width <= 0 or box.height <= 0:
        raise ValueError("box dimensions must be positive")
    for p in products:
        if p.quantity < 0:
            raise ValueError(f"product {p.id!r}: quantity must be >= 0")
        if p.length <= 0 or p.width <= 0 or p.height <= 0:
            raise ValueError(f"product {p.id!r}: dimensions must be positive")
        if p.orientation not in ("any", "fixed"):
            raise ValueError(f"product {p.id!r}: orientation must be 'any' or 'fixed'")
        if p.packing not in ("grid", "staggered"):
            raise ValueError(f"product {p.id!r}: packing must be 'grid' or 'staggered'")

    # 1. Expand quantities into units (deterministic order).
    # Each unit carries its orientation, stacking and packing rules so they
    # are enforced per-product.
    units: list[tuple[str, int, float, float, float, float | None, str, bool, str]] = []
    for p in products:
        for i in range(1, p.quantity + 1):
            units.append(
                (p.id, i, p.length, p.width, p.height, p.weight,
                 p.orientation, p.vertical_stack_only, p.packing)
            )

    # 2. Largest volume first; deterministic tie-break.
    units.sort(key=lambda u: (-(u[2] * u[3] * u[4]), u[0], u[1]))

    # Rotation order per distinct (size, orientation) pair: canonical
    # orientation first, then the allowed permutations in fixed order.
    rotation_order: dict[tuple[float, float, float, str], list[tuple[float, float, float]]] = {}
    for (pid, idx, l, w, h, _, orient, _, _) in units:
        key = (l, w, h, orient)
        if key not in rotation_order:
            rotation_order[key] = _rotations(l, w, h, orient)

    box_volume = box.length * box.width * box.height
    # Epsilon scales with the input magnitude: a fixed 1e-9 breaks when the
    # caller uses large units (e.g. millimetres), because float64 spacing at
    # 1e6 is ~1e-10 — "0.0 + 1e-9" is not 0.0, so the floor corner is
    # rejected and stacking silently fails.
    scale = max(box.length, box.width, box.height, 1.0)
    eps = max(1e-9, scale * 1e-9)

    # Occupancy structure for fast overlap / top-z queries.
    tree = Octree(box.length, box.width, box.height)
    # Per-product support trees for `vertical_stack_only` products: their
    # units may only be supported by units of the *same* product, so support
    # queries for them run against their own tree instead of the global one.
    vso_trees: dict[str, Octree] = {}
    # Flat list of placed boxes (rectangles + bounding-box cylinders), for
    # candidate generation and the fast overlap scan. Entry:
    # (x, y, z, dx, dy, dz).
    placed: list[tuple[float, float, float, float, float, float]] = []
    # Flat list of upright staggered-packing cylinders, kept separate so the
    # rectangle hot path stays a plain 6-tuple scan. Entry:
    # (cx, cy, z, r, dz, pid) — centre, radius, bottom z, product id.
    circles: list[tuple[float, float, float, float, float, str]] = []
    placements: list[Placement] = []
    total_weight = 0.0
    first_unplaced: tuple[str, int] | None = None

    for (pid, idx, l, w, h, weight, _, _, _) in units:
        total_weight += weight or 0.0

    def _circle_circle(x1: float, y1: float, r1: float,
                      x2: float, y2: float, r2: float) -> bool:
        """Overlap of two circles (centre + radius), eps-tolerant: touching
        circles (distance == r1 + r2) do not overlap."""
        dx = x1 - x2
        dy = y1 - y2
        return dx * dx + dy * dy < (r1 + r2 - eps) ** 2

    def _circle_rect(cx: float, cy: float, r: float,
                    px: float, py: float, pdx: float, pdy: float) -> bool:
        """Overlap of a circle (centre + radius) and an axis-aligned rect:
        true iff the circle's centre is closer than `r` to the rect."""
        qx = min(max(cx, px), px + pdx)
        qy = min(max(cy, py), py + pdy)
        dx = cx - qx
        dy = cy - qy
        return dx * dx + dy * dy < (r - eps) ** 2

    def overlaps_any(
        x: float, y: float, z: float, dx: float, dy: float, dz: float,
        is_circle: bool,
    ) -> bool:
        """Does the candidate overlap any placed unit? Flat scan — for the
        dense, uniform loads this handles, a flat list beats the octree (which
        degrades when many boxes share a cell).

        Circle-aware: upright staggered-packing cylinders are checked with
        their true circular geometry, so they can nest diagonally (zigzag)
        instead of being limited to their bounding boxes."""
        # 1. Placed boxes (the common case; kept as a plain 6-tuple scan).
        for (px, py, pz, pdx, pdy, pdz) in placed:
            if z + dz <= pz + eps or pz + pdz <= z + eps:
                continue
            if is_circle:
                if _circle_rect(x + dx / 2, y + dy / 2, dx / 2, px, py, pdx, pdy):
                    return True
            elif not (
                x + dx <= px + eps
                or px + pdx <= x + eps
                or y + dy <= py + eps
                or py + pdy <= y + eps
            ):
                return True
        # 2. Placed upright cylinders (true circular geometry).
        if is_circle:
            cx, cy, cr = x + dx / 2, y + dy / 2, dx / 2
            for (ccx, ccy, cz, cr2, cdz, _pid) in circles:
                if z + dz <= cz + eps or cz + cdz <= z + eps:
                    continue
                if _circle_circle(cx, cy, cr, ccx, ccy, cr2):
                    return True
        else:
            for (ccx, ccy, cz, cr2, cdz, _pid) in circles:
                if z + dz <= cz + eps or cz + cdz <= z + eps:
                    continue
                if _circle_rect(ccx, ccy, cr2, x, y, dx, dy):
                    return True
        return False

    def circle_supported(
        pid: str, cx: float, cy: float, z: float, r: float, vso: bool,
    ) -> bool:
        """Support for an upright cylinder: the floor always supports.
        Otherwise the unit is supported by a placed cylinder with the same
        centre and radius (a column — same product only when `vso`), or by a
        placed box whose top surface at `z` fully contains the circle (a drum
        standing on a flat pallet). A box cannot rest on a cylinder top
        (point contact is unstable), so circles never support boxes."""
        if z <= eps:
            return True
        for (ccx, ccy, cz, cr, cdz, cid) in circles:
            # A column: the placed circle's TOP (cz + cdz) sits exactly at the
            # candidate's bottom (z), same centre and radius.
            if (
                abs(ccx - cx) <= eps
                and abs(ccy - cy) <= eps
                and abs(cr - r) <= eps
                and abs(cz + cdz - z) <= eps
                and (not vso or cid == pid)
            ):
                return True
        for (px, py, pz, pdx, pdy, pdz) in placed:
            if abs(pz + pdz - z) <= eps:
                if (
                    px <= cx - r + eps
                    and py <= cy - r + eps
                    and px + pdx >= cx + r - eps
                    and py + pdy >= cy + r - eps
                ):
                    return True
        return False

    def circle_candidates(r: float) -> list[tuple[float, float]]:
        """Candidate centres for an upright cylinder: the container corners,
        the 6 hexagonal neighbours of every placed cylinder (the zigzag /
        valley positions), and positions touching placed boxes. Sorted by
        (y, x) so rows fill from the bottom, left to right."""
        L, W = box.length, box.width
        cands: set[tuple[float, float]] = set()
        for cx in (r, L - r):
            for cy in (r, W - r):
                cands.add((cx, cy))
        sq3 = math.sqrt(3.0)
        for (ccx, ccy, _cz, cr, _cdz, _pid) in circles:
            d = cr + r
            # The 6 hexagonal (staggered) neighbours only. Straight up/down in
            # the plane ((0, ±1)·d) is deliberately NOT a neighbour: it is what
            # produces a square grid. Stacking is handled separately, by
            # re-using the same centre at a higher z (see the `zs` loop), so
            # the in-plane candidates stay purely hexagonal.
            for (ux, uy) in (
                (1.0, 0.0), (-1.0, 0.0),
                (0.5, sq3 / 2.0), (0.5, -sq3 / 2.0),
                (-0.5, sq3 / 2.0), (-0.5, -sq3 / 2.0),
            ):
                cands.add((ccx + ux * d, ccy + uy * d))
        for (px, py, _pz, pdx, pdy, _pdz) in placed:
            for (cx0, cy0) in (
                (px, py), (px + pdx, py), (px, py + pdy), (px + pdx, py + pdy),
            ):
                for sx in (-1.0, 1.0):
                    for sy in (-1.0, 1.0):
                        cands.add((cx0 + sx * r * 0.7071067811865476,
                                  cy0 + sy * r * 0.7071067811865476))
            cands.add((px - r, py))
            cands.add((px + pdx + r, py))
            cands.add((px, py - r))
            cands.add((px, py + pdy + r))
        out = [
            (cx, cy)
            for (cx, cy) in cands
            if r - eps <= cx <= L - r + eps and r - eps <= cy <= W - r + eps
        ]
        # Row-by-row: bottom row first (y ascending), left to right (x
        # ascending) within a row — the order that yields a clean staggered
        # (zigzag) layout.
        out.sort(key=lambda c: (c[1], c[0]))
        return out

    def fully_supported(
        pid: str, x: float, y: float, z: float, dx: float, dy: float, vso: bool,
    ) -> bool:
        """Full-support rule: the unit's ENTIRE bottom face must rest on
        solid support. The floor (z == 0) always supports. Otherwise, the
        placed boxes whose top surface sits exactly at `z` and whose footprint
        overlaps the unit must *together* cover the whole unit footprint — no
        partial overhang / ledge is allowed. Uses the octree for a fast
        (sub-linear) area query.

        For `vertical_stack_only` products (`vso`), support may only come
        from units of the *same* product: the query runs against that
        product's own support tree, so a unit can never rest on a different
        product (it forms vertical columns of itself only)."""
        if z <= eps:
            return True
        area = dx * dy
        if area <= 0:
            return False
        if vso:
            support = vso_trees.get(pid)
            if support is None:
                return False  # no unit of this product placed yet
            return support.support_area(x, y, dx, dy, z, eps) >= area - eps
        return tree.support_area(x, y, dx, dy, z, eps) >= area - eps

    def try_place(
        pid: str, l: float, w: float, h: float, orient: str, vso: bool,
        packing: str,
        xs: list[float],
        ys: list[float],
    ) -> tuple[float, float, float, float, float, float] | None:
        """Find the lowest valid spot for one unit, or None.

        `xs`/`ys` (candidate coordinates) are shared by every unit in the
        pass, so building them once per pass keeps per-unit cost low."""
        rots = rotation_order[(l, w, h, orient)]
        # Short-circuit: if no rotation fits the box's dimensions, the unit
        # can never be placed — return immediately.
        if not any(
            dx <= box.length + eps and dy <= box.width + eps and dz <= box.height + eps
            for (dx, dy, dz) in rots
        ):
            return None
        for (dx, dy, dz) in rots:
            if dx > box.length + eps or dy > box.width + eps or dz > box.height + eps:
                continue
            # Upright staggered-packing cylinder: true circular footprint with
            # zigzag / valley candidate centres. (A rotation is upright iff the
            # product height stays vertical: dx == dy and dz == h.)
            if packing == "staggered" and abs(dx - dy) <= eps and abs(dz - h) <= eps:
                r = dx / 2
                for (cx, cy) in circle_candidates(r):
                    # Candidate z: 0 plus the top of every placed unit whose
                    # footprint overlaps this circle's bounding square (a drum
                    # on a flat pallet, or a column of the same cylinder).
                    zs = {0.0}
                    for (px, py, pz, pdx, pdy, pdz) in placed:
                        if (
                            cx + r > px + eps and px + pdx > cx - r + eps
                            and cy + r > py + eps and py + pdy > cy - r + eps
                        ):
                            zs.add(pz + pdz)
                    for (ccx, ccy, cz, cr, cdz, _pid) in circles:
                        if (
                            cx + r > ccx - cr + eps and ccx + cr > cx - r + eps
                            and cy + r > ccy - cr + eps and ccy + cr > cy - r + eps
                        ):
                            zs.add(cz + cdz)
                    for z in sorted(zs):
                        if z + dz > box.height + eps:
                            continue
                        if not overlaps_any(cx - r, cy - r, z, 2 * r, 2 * r, dz, True) \
                                and circle_supported(pid, cx, cy, z, r, vso):
                            return (cx - r, cy - r, z, 2 * r, 2 * r, dz)
                continue
            for x in xs:
                if x + dx > box.length + eps:
                    continue
                for y in ys:
                    if y + dy > box.width + eps:
                        continue
                    # Candidate z: 0 plus the top of every placed box whose
                    # footprint overlaps this unit's footprint in 2D. (Circle
                    # tops are deliberately excluded: a box cannot rest on a
                    # cylinder top — point contact is unstable.)
                    zs = {0.0}
                    for (px, py, pz, pdx, pdy, pdz) in placed:
                        if (
                            x + dx > px + eps and px + pdx > x + eps
                            and y + dy > py + eps and py + pdy > y + eps
                        ):
                            zs.add(pz + pdz)
                    for z in sorted(zs):
                        if z + dz > box.height + eps:
                            continue
                        # Valid only if there is no overlap AND the whole
                        # bottom face is supported (no ledges / floating,
                        # and same-product-only support for vso units).
                        if not overlaps_any(x, y, z, dx, dy, dz, False) and fully_supported(
                            pid, x, y, z, dx, dy, vso
                        ):
                            return (x, y, z, dx, dy, dz)
        return None

    # 3. Bounded multi-pass placement.
    #
    # A single pass is order-dependent: a unit that does not fit now may fit
    # after later (smaller) units are placed. So we walk `pending` in order,
    # stop a pass at the first failure, and only retry if a later unit was
    # placed (which is the only thing that changes the arrangement). This
    # keeps an over-capacity load (many fitting + some not) at O(n^2)
    # instead of re-attempting the same failing unit on every pass.
    pending: list[tuple[str, int, float, float, float, str, bool, str]] = [
        (pid, idx, l, w, h, orient, vso, packing)
        for (pid, idx, l, w, h, _, orient, vso, packing) in units
    ]

    while pending:
        # Candidate coordinates, built once per pass and shared by every unit
        # (they depend only on `placed`).
        xs = sorted({0.0} | {b[0] for b in placed} | {b[0] + b[3] for b in placed})
        ys = sorted({0.0} | {b[1] for b in placed} | {b[1] + b[4] for b in placed})
        placed_this_pass = 0
        fail_index: int | None = None
        for i, (pid, idx, l, w, h, orient, vso, packing) in enumerate(pending):
            spot = try_place(pid, l, w, h, orient, vso, packing, xs, ys)
            if spot is None:
                fail_index = i
                if first_unplaced is None:
                    first_unplaced = (pid, idx)
                break
            # A spot is a circle iff it came from the upright cylinder path.
            is_circle = (
                packing == "staggered"
                and abs(spot[3] - spot[4]) <= eps
                and abs(spot[5] - h) <= eps
            )
            if is_circle:
                # Record the true circle (centre, radius) for the overlap /
                # support / candidate scans. Circles are deliberately NOT added
                # to `placed` (which drives the box-touching candidate
                # generation and the box support octrees): a circle's bounding
                # box is not a box, and a flat box cannot be fully supported
                # by a cylinder top (point contact is unstable), so circles
                # only support same-centre cylinders (see circle_supported).
                circles.append(
                    (spot[0] + spot[3] / 2, spot[1] + spot[4] / 2,
                     spot[2], spot[3] / 2, spot[5], pid)
                )
            else:
                placed.append(spot)
                tree.add(spot[0], spot[1], spot[2], spot[3], spot[4], spot[5])
                if vso:
                    # Track same-product support separately for vso units.
                    vso_tree = vso_trees.get(pid)
                    if vso_tree is None:
                        vso_tree = vso_trees[pid] = Octree(box.length, box.width, box.height)
                    vso_tree.add(spot[0], spot[1], spot[2], spot[3], spot[4], spot[5])
            placements.append(
                Placement(pid, idx, spot[0], spot[1], spot[2], spot[3], spot[4], spot[5])
            )
            placed_this_pass += 1
            if first_unplaced is not None and (pid, idx) == first_unplaced:
                first_unplaced = None
        if fail_index is None:
            break  # everything placed
        if placed_this_pass == 0:
            break  # nothing changed; no further pass can help
        # Resume from the failed unit; drop the already-placed prefix.
        pending = pending[fail_index:]

    used_volume = sum(pl.volume() for pl in placements)
    remaining = max(0.0, box_volume - used_volume)
    weight_ok = True
    if box.max_weight is not None:
        weight_ok = total_weight <= box.max_weight + eps

    fits = first_unplaced is None and weight_ok

    return CheckResult(
        fits=fits,
        units_total=len(units),
        units_placed=len(placements),
        box_volume=box_volume,
        used_volume=used_volume,
        remaining_volume=remaining,
        remaining_volume_pct=100.0 * remaining / box_volume if box_volume else 0.0,
        used_volume_pct=100.0 * used_volume / box_volume if box_volume else 0.0,
        total_weight=total_weight,
        max_weight=box.max_weight,
        weight_ok=weight_ok,
        placements=placements,
        first_unplaced=first_unplaced,
    )
