"""Unit tests for the core solver."""

from fitcheck.solver import Box, Product, check


def box(l=100, w=100, h=100, max_weight=None):
    return Box(l, w, h, max_weight)


def prod(pid, l, w, h, qty=1, weight=None):
    return Product(pid, l, w, h, qty, weight)


def vso_prod(pid, l, w, h, qty=1, weight=None):
    """A product that may only be stacked vertically with itself."""
    return Product(pid, l, w, h, qty, weight, "any", vertical_stack_only=True)


def cyl_prod(pid, d, h, qty=1, weight=None, packing="grid"):
    """A cylinder product: diameter `d`, height `h`, layout `packing`.

    (The API maps a cylinder's diameter to length == width == diameter; the
    solver sees a square-footprint product.)"""
    return Product(pid, d, d, h, qty, weight, "any", False, packing)


def test_trivially_fits():
    r = check(box(100, 100, 100), [prod("a", 10, 10, 10, qty=5)])
    assert r.fits
    assert r.units_placed == 5
    # 5 units * 10^3 = 5000; box = 100^3 = 1,000,000.
    assert r.used_volume == 5000
    assert r.remaining_volume == 995000
    assert r.remaining_volume_pct == 99.5


def test_exact_fit():
    # 2 x 2 x 2 grid of 50x50x50 boxes in a 100x100x100 box.
    # 8 * 125,000 = 1,000,000 = 100^3 -> exact fit.
    r = check(box(100, 100, 100), [prod("a", 50, 50, 50, qty=8)])
    assert r.fits
    assert r.used_volume == 1_000_000
    assert r.remaining_volume == 0
    assert r.remaining_volume_pct == 0.0


def test_does_not_fit_too_tall():
    r = check(box(100, 100, 100), [prod("a", 10, 10, 101)])
    assert not r.fits
    assert r.first_unplaced == ("a", 1)
    assert r.units_placed == 0


def test_does_not_fit_volume():
    # 30 units of 40x40x40 = 192000 > 100000 box volume.
    r = check(box(100, 100, 100), [prod("a", 40, 40, 40, qty=30)])
    assert not r.fits
    assert r.first_unplaced is not None


def test_rotation_dependent_fit():
    # Box 100 x 50 x 100. A 60x40x100 unit does not fit upright
    # (60 > 50 width? no: 60 fits in 100 length, 40 in 50 width, 100 in 100
    # height — that fits upright). Use a unit that only fits rotated:
    # box 100 x 30 x 100, unit 40 x 20 x 100 -> upright: 40 in 100 ok,
    # 20 in 30 ok, 100 in 100 ok. Still upright.
    # True rotation case: box 100 x 20 x 100, unit 30 x 15 x 90.
    # Upright: 30 in 100 ok, 15 in 20 ok, 90 in 100 ok -> fits upright.
    # Force rotation: box 25 x 100 x 100, unit 30 x 20 x 50.
    # Upright: 30 > 25 -> no. Rotated (20, 30, 50): 20 in 25 ok, 30 in 100
    # ok, 50 in 100 ok -> fits.
    r = check(box(25, 100, 100), [prod("a", 30, 20, 50)])
    assert r.fits
    # The placed orientation must be rotated (dx != 30).
    (pl,) = r.placements
    assert (pl.dx, pl.dy, pl.dz) != (30, 20, 50)
    assert sorted((pl.dx, pl.dy, pl.dz)) == [20, 30, 50]


def test_stacking():
    # Box 10 x 10 x 100. Two units of 10x10x60 must stack (60+60 > 100?
    # no, 120 > 100 -> does NOT fit). Use 10x10x50: two fit stacked.
    r = check(box(10, 10, 100), [prod("a", 10, 10, 50, qty=2)])
    assert r.fits
    (p1, p2) = r.placements
    assert p1.z == 0
    assert p2.z == 50  # stacked on top


def test_weight_limit_ok():
    r = check(box(100, 100, 100, max_weight=1000), [prod("a", 10, 10, 10, qty=5, weight=100)])
    assert r.fits
    assert r.weight_ok
    assert r.total_weight == 500


def test_weight_limit_exceeded():
    r = check(box(100, 100, 100, max_weight=400), [prod("a", 10, 10, 10, qty=5, weight=100)])
    assert not r.fits
    assert not r.weight_ok
    assert r.units_placed == 5  # geometry fits, weight does not


def test_deterministic():
    products = [
        prod("a", 30, 20, 10, qty=3),
        prod("b", 15, 15, 15, qty=5),
        prod("c", 40, 10, 20, qty=2),
    ]
    r1 = check(box(100, 60, 50), products)
    r2 = check(box(100, 60, 50), list(reversed(products)))
    assert r1.fits == r2.fits
    assert [(p.x, p.y, p.z, p.dx, p.dy, p.dz) for p in r1.placements] == [
        (p.x, p.y, p.z, p.dx, p.dy, p.dz) for p in r2.placements
    ]


def test_zero_quantity_product():
    r = check(box(10, 10, 10), [prod("a", 5, 5, 5, qty=0)])
    assert r.fits
    assert r.units_total == 0
    assert r.remaining_volume_pct == 100.0


def test_no_overlap_invariant():
    """Sanity: no two placements may overlap (AABB)."""
    products = [
        prod("a", 30, 25, 20, qty=6),
        prod("b", 15, 15, 15, qty=10),
        prod("c", 45, 10, 30, qty=4),
    ]
    r = check(box(100, 80, 60), products)
    assert r.fits
    eps = 1e-9
    for i, a in enumerate(r.placements):
        for b in r.placements[i + 1:]:
            overlap = not (
                a.x + a.dx <= b.x + eps
                or b.x + b.dx <= a.x + eps
                or a.y + a.dy <= b.y + eps
                or b.y + b.dy <= a.y + eps
                or a.z + a.dz <= b.z + eps
                or b.z + b.dz <= a.z + eps
            )
            assert not overlap, f"overlap between {a} and {b}"


def test_invalid_dimensions_raise():
    import pytest

    with pytest.raises(ValueError):
        check(box(0, 10, 10), [prod("a", 5, 5, 5)])
    with pytest.raises(ValueError):
        check(box(10, 10, 10), [prod("a", -5, 5, 5)])


def test_invalid_orientation_raises():
    import pytest

    with pytest.raises(ValueError):
        check(box(10, 10, 10), [Product("a", 5, 5, 5, 1, None, "sideways")])


def test_fixed_orientation_forces_upright():
    """A 'fixed' unit that only fits tilted must NOT fit when fixed.

    Box 100 x 100 x 30 (short height). Unit 10 x 10 x 40: upright, its 40
    height exceeds the 30 box height, so it only fits if tilted (40 along a
    horizontal axis). 'any' fits; 'fixed' must not.
    """
    any_r = check(box(100, 100, 30), [prod("a", 10, 10, 40)])
    assert any_r.fits
    fixed_r = check(box(100, 100, 30), [Product("a", 10, 10, 40, 1, None, "fixed")])
    assert not fixed_r.fits
    assert fixed_r.units_placed == 0


def test_fixed_orientation_allows_base_swap():
    """A 'fixed' unit may still swap its base (l<->w), just not tilt.

    Box 40 x 30 x 100. Unit 30 x 40 x 50 (fixed): upright (30 in 40, 40 in
    30 fails) but base-swapped (40 in 40, 30 in 30) fits. So 'fixed' fits.
    """
    r = check(box(40, 30, 100), [Product("a", 30, 40, 50, 1, None, "fixed")])
    assert r.fits
    (pl,) = r.placements
    # height must stay 50 (upright); base is the 40x30 swap.
    assert pl.dz == 50
    assert sorted((pl.dx, pl.dy)) == [30, 40]


def test_fixed_tall_unit_cannot_tilt():
    """A tall 'fixed' unit that would need to lie on its side cannot fit.

    Box 100 x 100 x 50. Unit 10 x 10 x 60 (fixed): 60 > 50 height, so it
    cannot stand; 'any' would let it lie down (60 along a horizontal axis)
    and fit, but 'fixed' must reject it.
    """
    any_r = check(box(100, 100, 50), [prod("a", 10, 10, 60)])
    assert any_r.fits
    fixed_r = check(box(100, 100, 50), [Product("a", 10, 10, 60, 1, None, "fixed")])
    assert not fixed_r.fits


# ---- vertical_stack_only: stack only with the same product ----

def test_vertical_stack_only_stacks_with_itself():
    """Two vso units form one column: floor + on top of the same product."""
    r = check(box(10, 10, 100), [vso_prod("a", 10, 10, 50, qty=2)])
    assert r.fits
    (p1, p2) = r.placements
    assert p1.z == 0
    assert p2.z == 50  # stacked on the first unit of the same product


def test_vertical_stack_only_rejects_other_product_support():
    """A vso unit may not rest on a *different* product.

    Box 10 x 10 x 100. 'b' (10x10x50, larger volume so it sorts first)
    takes the floor; 'a' (10x10x40, vso) has no unit of its own below it,
    so it cannot be placed anywhere.
    """
    r = check(box(10, 10, 100), [
        prod("b", 10, 10, 50),
        vso_prod("a", 10, 10, 40),
    ])
    assert not r.fits
    assert r.first_unplaced == ("a", 1)
    assert r.units_placed == 1  # only 'b' on the floor


def test_vertical_stack_only_allows_floor_side_by_side():
    """Two different products can still stand side by side on the floor."""
    r = check(box(20, 10, 100), [
        vso_prod("a", 10, 10, 50),
        prod("b", 10, 10, 60),  # too tall to ride on top of 'a'
    ])
    assert r.fits
    assert all(p.z == 0 for p in r.placements)


def test_vertical_stack_only_column_is_pure():
    """Every elevated vso unit must sit on a unit of the same product.

    Two vso columns of 10x10x25 units in a 20 x 10 x 100 box: each column
    may only contain units of its own product.
    """
    r = check(box(20, 10, 100), [
        vso_prod("a", 10, 10, 25, qty=4),
        vso_prod("b", 10, 10, 25, qty=4),
    ])
    assert r.fits
    assert r.units_placed == 8
    # Group placements by product and check the support of each elevated unit.
    eps = 1e-6
    by_product = {}
    for p in r.placements:
        by_product.setdefault(p.product_id, []).append(p)
    for pid, units in by_product.items():
        others = [p for p in r.placements if p.product_id != pid]
        for u in units:
            if u.z <= eps:
                continue  # on the floor
            # The unit's whole bottom face must be covered by units of `pid`.
            covered = 0.0
            for s in units:
                if abs(s.z + s.dz - u.z) > eps:
                    continue
                ox = min(u.x + u.dx, s.x + s.dx) - max(u.x, s.x)
                oy = min(u.y + u.dy, s.y + s.dy) - max(u.y, s.y)
                if ox > eps and oy > eps:
                    covered += ox * oy
            assert covered >= u.dx * u.dy - eps, f"{pid} unit rests on another product"
            # No other product may contribute support at that level.
            for o in others:
                if abs(o.z + o.dz - u.z) <= eps:
                    ox = min(u.x + u.dx, o.x + o.dx) - max(u.x, o.x)
                    oy = min(u.y + u.dy, o.y + o.dy) - max(u.y, o.y)
                    assert ox <= eps or oy <= eps, "other product supports a vso unit"


def test_vertical_stack_only_does_not_block_others_on_top():
    """The constraint is about what a vso product is stacked *on*.

    A non-vso product may still be placed on top of a vso column (that is
    the other product's stacking, not the vso product's).
    """
    r = check(box(10, 10, 100), [
        vso_prod("a", 10, 10, 25, qty=2),
        prod("b", 10, 10, 10),
    ])
    assert r.fits
    a_units = [p for p in r.placements if p.product_id == "a"]
    assert sorted(p.z for p in a_units) == [0, 25]  # pure vso column
    (b,) = [p for p in r.placements if p.product_id == "b"]
    assert b.z == 50  # rests on top of the vso column — allowed


# ---------------------------------------------------------------------------
# Staggered (zigzag / crisscross) cylinder packing
# ---------------------------------------------------------------------------

import math


def _rows(placements, r):
    """Group upright placements into rows by (rounded) centre-y, returning
    {y: [x-centres]}."""
    rows: dict[float, list[float]] = {}
    for p in placements:
        cy = p.y + p.dy / 2
        cx = p.x + p.dx / 2
        key = round(cy, 3)
        rows.setdefault(key, []).append(round(cx, 3))
    return {k: sorted(v) for k, v in rows.items()}


def test_staggered_layout_is_hexagonal():
    """Staggered packing yields offset (zigzag) rows at sqrt(3)·r spacing —
    not a square grid. W=10, H=16, r=1 gives 9 rows (5/4 alternating)."""
    r = check(box(10, 16, 50), [cyl_prod("drum", 2, 40, qty=41, packing="staggered")])
    assert r.fits
    assert r.units_placed == 41
    rows = _rows(r.placements, 1)
    ys = sorted(rows)
    assert len(ys) == 9
    # Consecutive rows are sqrt(3) apart (the hexagonal row pitch), not 2·r.
    gaps = [ys[i + 1] - ys[i] for i in range(len(ys) - 1)]
    assert all(abs(g - math.sqrt(3)) < 1e-3 for g in gaps)
    # Rows alternate full (5) / offset (4); the offset is r = 1 in x.
    counts = [len(rows[y]) for y in ys]
    assert counts == [5, 4, 5, 4, 5, 4, 5, 4, 5]
    full_x = rows[ys[0]]
    off_x = rows[ys[1]]
    assert all(abs(ox - (fx + 1)) < 1e-3 for fx, ox in zip(full_x, off_x))


def test_staggered_packs_more_than_grid():
    """In a box where the hexagonal row pitch wins, staggered places more
    units than the bounding-box grid."""
    g = check(box(10, 16, 50), [cyl_prod("drum", 2, 40, qty=60, packing="grid")])
    s = check(box(10, 16, 50), [cyl_prod("drum", 2, 40, qty=60, packing="staggered")])
    assert s.units_placed > g.units_placed  # 41 > 40


def test_staggered_no_circle_overlap():
    """No two upright circles overlap: every pair of centres in a layer is at
    least 2·r apart (the true circular geometry, not the bounding box)."""
    r = check(box(10, 16, 50), [cyl_prod("drum", 2, 40, qty=41, packing="staggered")])
    assert r.fits
    ps = r.placements
    for i in range(len(ps)):
        for j in range(i + 1, len(ps)):
            a, b = ps[i], ps[j]
            if abs(a.z - b.z) > 1e-6:
                continue  # different layers may sit directly above
            d2 = (a.x + a.dx / 2 - (b.x + b.dx / 2)) ** 2 + \
                 (a.y + a.dy / 2 - (b.y + b.dy / 2)) ** 2
            assert d2 >= (2 - 1e-6) ** 2, f"circles {i},{j} overlap"


def test_staggered_stacks_in_columns():
    """Staggered cylinders stack vertically in columns (same centre, next
    layer), so a two-layer load fits at two z-levels."""
    r = check(box(10, 16, 80), [cyl_prod("drum", 2, 40, qty=82, packing="staggered")])
    assert r.fits
    assert r.units_placed == 82
    assert sorted(set(round(p.z, 3) for p in r.placements)) == [0.0, 40.0]
    # Each second-layer drum sits directly above a first-layer drum.
    bottom = {(round(p.x + p.dx / 2, 3), round(p.y + p.dy / 2, 3))
              for p in r.placements if p.z == 0}
    for p in r.placements:
        if p.z == 40:
            assert (round(p.x + p.dx / 2, 3), round(p.y + p.dy / 2, 3)) in bottom


def test_staggered_ignored_for_rectangles():
    """`packing` is a cylinder-only option: a (non-square-footprint) rectangle
    with packing='staggered' packs identically to packing='grid'. (A cube
    can't be told apart from a cylinder by dimensions alone; the API blocks
    'staggered' on rectangles, so this is a solver-level no-op check.)"""
    a = check(box(100, 100, 100), [Product("a", 50, 40, 30, 8, None, "any", False, "grid")])
    b = check(box(100, 100, 100), [Product("a", 50, 40, 30, 8, None, "any", False, "staggered")])
    assert a.fits and b.fits
    assert [(p.x, p.y, p.z, p.dx, p.dy, p.dz) for p in a.placements] == \
           [(p.x, p.y, p.z, p.dx, p.dy, p.dz) for p in b.placements]
