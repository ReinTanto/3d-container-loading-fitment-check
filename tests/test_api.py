"""API tests using FastAPI TestClient."""

from fastapi.testclient import TestClient

from fitcheck.api import app

client = TestClient(app)


def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_check_fits():
    r = client.post(
        "/check",
        json={
            "box": {"length": 1200, "width": 235, "height": 235},
            "products": [
                {
                    "id": "pallet",
                    "length": 120,
                    "width": 80,
                    "height": 100,
                    "quantity": 10,
                    "weight": 500,
                }
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["fits"] is True
    assert data["units_placed"] == 10
    assert data["units_total"] == 10
    assert data["weight_ok"] is True
    assert data["first_unplaced"] is None
    assert len(data["placements"]) == 10
    # Response must carry the remaining-space numbers.
    assert 0 <= data["remaining_volume_pct"] <= 100
    assert data["remaining_volume"] > 0
    # Placements must be inside the box.
    b = {"length": 1200, "width": 235, "height": 235}
    for p in data["placements"]:
        assert p["x"] + p["dx"] <= b["length"]
        assert p["y"] + p["dy"] <= b["width"]
        assert p["z"] + p["dz"] <= b["height"]


def test_check_does_not_fit():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [
                {
                    "id": "big",
                    "length": 101,
                    "width": 10,
                    "height": 10,
                    "quantity": 1,
                }
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["fits"] is False
    assert data["units_placed"] == 0
    assert data["first_unplaced"] == {"product_id": "big", "unit": 1}


def test_check_weight_rejected():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100, "max_weight": 10},
            "products": [
                {
                    "id": "heavy",
                    "length": 10,
                    "width": 10,
                    "height": 10,
                    "quantity": 2,
                    "weight": 10,
                }
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["fits"] is False
    assert data["weight_ok"] is False


def test_missing_weight_with_max_weight_is_422():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100, "max_weight": 100},
            "products": [
                {
                    "id": "noweight",
                    "length": 10,
                    "width": 10,
                    "height": 10,
                    "quantity": 1,
                }
            ],
        },
    )
    assert r.status_code == 422


def test_validation_negative_dimension():
    r = client.post(
        "/check",
        json={
            "box": {"length": -5, "width": 100, "height": 100},
            "products": [
                {
                    "id": "a",
                    "length": 10,
                    "width": 10,
                    "height": 10,
                    "quantity": 1,
                }
            ],
        },
    )
    assert r.status_code == 422


def test_validation_empty_products():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [],
        },
    )
    assert r.status_code == 422


def test_orientation_fixed_rejects_tilt():
    """A fixed-orientation unit that only fits tilted must not fit."""
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 50},
            "products": [
                {
                    "id": "tall",
                    "length": 10,
                    "width": 10,
                    "height": 60,
                    "quantity": 1,
                    "orientation": "fixed",
                }
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["fits"] is False
    assert data["units_placed"] == 0


def test_orientation_any_allows_tilt():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 50},
            "products": [
                {
                    "id": "tall",
                    "length": 10,
                    "width": 10,
                    "height": 60,
                    "quantity": 1,
                    "orientation": "any",
                }
            ],
        },
    )
    assert r.status_code == 200
    assert r.json()["fits"] is True


def test_invalid_orientation_is_422():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [
                {
                    "id": "a",
                    "length": 10,
                    "width": 10,
                    "height": 10,
                    "quantity": 1,
                    "orientation": "sideways",
                }
            ],
        },
    )
    assert r.status_code == 422


# ---- shape: rectangle vs cylinder ----

def test_cylinder_product_uses_diameter_footprint():
    """A cylinder is placed as a diameter x diameter x height block."""
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [
                {
                    "id": "drum",
                    "shape": "cylinder",
                    "diameter": 20,
                    "height": 30,
                    "quantity": 4,
                }
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["fits"] is True
    assert data["units_placed"] == 4
    for p in data["placements"]:
        assert p["dx"] == 20
        assert p["dy"] == 20
        assert p["dz"] == 30


def test_cylinder_missing_diameter_is_422():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [
                {"id": "drum", "shape": "cylinder", "height": 30, "quantity": 1}
            ],
        },
    )
    assert r.status_code == 422


def test_rectangle_missing_width_is_422():
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [
                {"id": "a", "length": 10, "height": 10, "quantity": 1}
            ],
        },
    )
    assert r.status_code == 422


def test_rectangle_still_works_without_shape_field():
    """Backward compatibility: no shape -> rectangle with l/w/h."""
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [
                {"id": "a", "length": 10, "width": 10, "height": 10, "quantity": 1}
            ],
        },
    )
    assert r.status_code == 200
    assert r.json()["fits"] is True


def test_cylinder_ignores_length_and_width():
    """length/width sent alongside a cylinder are ignored."""
    r = client.post(
        "/check",
        json={
            "box": {"length": 100, "width": 100, "height": 100},
            "products": [
                {
                    "id": "drum",
                    "shape": "cylinder",
                    "diameter": 20,
                    "height": 30,
                    "length": 999,
                    "width": 999,
                    "quantity": 1,
                }
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    (p,) = data["placements"]
    assert (p["dx"], p["dy"], p["dz"]) == (20, 20, 30)


# ---- vertical_stack_only ----

def test_vertical_stack_only_forms_own_column():
    r = client.post(
        "/check",
        json={
            "box": {"length": 10, "width": 10, "height": 100},
            "products": [
                {
                    "id": "a",
                    "length": 10,
                    "width": 10,
                    "height": 50,
                    "quantity": 2,
                    "vertical_stack_only": True,
                }
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["fits"] is True
    assert sorted(p["z"] for p in data["placements"]) == [0, 50]


def test_vertical_stack_only_rejects_cross_product_support():
    """A vso unit cannot rest on a different product -> does not fit.

    'b' (taller volume) sorts first and takes the floor; 'a' (vso) has no
    same-product support available, so it cannot be placed.
    """
    r = client.post(
        "/check",
        json={
            "box": {"length": 10, "width": 10, "height": 100},
            "products": [
                {"id": "b", "length": 10, "width": 10, "height": 50, "quantity": 1},
                {
                    "id": "a",
                    "length": 10,
                    "width": 10,
                    "height": 40,
                    "quantity": 1,
                    "vertical_stack_only": True,
                },
            ],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["fits"] is False
    assert data["first_unplaced"] == {"product_id": "a", "unit": 1}


def test_packing_staggered_cylinder_fits():
    """A cylinder with packing='staggered' is accepted and packed in offset
    rows (more units than the bounding-box grid in a hex-favouring box)."""
    def post(packing):
        return client.post(
            "/check",
            json={
                "box": {"length": 10, "width": 16, "height": 50},
                "products": [
                    {"id": "drum", "shape": "cylinder", "diameter": 2,
                     "height": 40, "quantity": 60, "packing": packing},
                ],
            },
        )
    g = post("grid").json()
    s = post("staggered").json()
    assert post("grid").status_code == 200
    assert s["units_placed"] > g["units_placed"]  # staggered nests into gaps


def test_packing_staggered_requires_cylinder():
    """packing='staggered' on a rectangle is a validation error (422)."""
    r = client.post(
        "/check",
        json={
            "box": {"length": 10, "width": 16, "height": 50},
            "products": [
                {"id": "box", "length": 2, "width": 2, "height": 40,
                 "quantity": 1, "packing": "staggered"},
            ],
        },
    )
    assert r.status_code == 422


def test_packing_default_for_cylinder_is_staggered():
    """Omitting `packing` on a cylinder defaults to 'staggered' — the densest
    (hexagonal) layout — not the wasteful bounding-box grid. An explicit
    'grid' is still honoured (see test_packing_staggered_cylinder_fits)."""
    r = client.post(
        "/check",
        json={
            "box": {"length": 10, "width": 16, "height": 50},
            "products": [
                {"id": "drum", "shape": "cylinder", "diameter": 2,
                 "height": 40, "quantity": 60},
            ],
        },
    )
    assert r.status_code == 200
    # Same count as an explicit staggered request ...
    s = client.post(
        "/check",
        json={
            "box": {"length": 10, "width": 16, "height": 50},
            "products": [
                {"id": "drum", "shape": "cylinder", "diameter": 2,
                 "height": 40, "quantity": 60, "packing": "staggered"},
            ],
        },
    ).json()
    assert r.json()["units_placed"] == s["units_placed"]
    # ... and at least as many as the bounding-box grid would place.
    g = client.post(
        "/check",
        json={
            "box": {"length": 10, "width": 16, "height": 50},
            "products": [
                {"id": "drum", "shape": "cylinder", "diameter": 2,
                 "height": 40, "quantity": 60, "packing": "grid"},
            ],
        },
    ).json()
    assert r.json()["units_placed"] >= g["units_placed"]


def test_openapi_served():
    r = client.get("/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    assert "/check" in spec["paths"]
    assert "/health" in spec["paths"]
