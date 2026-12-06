"""Tests for analytics.py — tracking comes from the registry, not tags."""

from datetime import datetime, timezone

from printify_etsy_automation import analytics, registry


class FakeClient:
    def __init__(self, products, orders):
        self._products = products
        self._orders = orders

    def get_orders(self, page=1, limit=25):
        return {"data": self._orders if page == 1 else [], "last_page": 1}

    def list_products(self, page=1, limit=100):
        return {"data": self._products if page == 1 else []}


def _order(oid, pid, qty, price):
    return {
        "id": oid,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "line_items": [
            {"product_id": pid, "quantity": qty, "metadata": {"price": price}}
        ],
    }


def test_collection_and_ab_come_from_registry(tmp_path):
    reg = tmp_path / "reg.json"
    common = dict(product_type="mug", source_image="cat.png", path=reg)
    registry.record_product(
        "p1", collection="Cats", ab_experiment="exp1", ab_label="A", **common)
    registry.record_product(
        "p2", collection="Cats", ab_experiment="exp1", ab_label="B", **common)
    registry.record_product(
        "p3", collection="Dogs", ab_experiment="exp2", ab_label="A", **common)

    client = FakeClient(
        products=[
            # Completely different titles, and misleading tags: neither
            # may influence grouping.
            {"id": "p1", "title": "Funny Cat Mug", "tags": ["collection:Wrong", "ab:Z"]},
            {"id": "p2", "title": "Gift For Cat Lovers", "tags": []},
            {"id": "p3", "title": "Funny Cat Mug", "tags": []},
            {"id": "p4", "title": "Untracked", "tags": []},
        ],
        orders=[
            _order("o1", "p1", 1, 1000),
            _order("o2", "p2", 2, 1000),
            _order("o3", "p3", 1, 500),
            _order("o4", "p4", 1, 300),
        ],
    )

    data = analytics.compute_analytics(client, days=30, registry_path=str(reg))

    assert data["by_collection"] == {
        "Cats": {"units": 3, "revenue_cents": 3000},
        "Dogs": {"units": 1, "revenue_cents": 500},
        "(no collection)": {"units": 1, "revenue_cents": 300},
    }
    by_ab = data["by_ab_variant"]
    assert set(by_ab) == {"exp1", "exp2"}
    assert set(by_ab["exp1"]["variants"]) == {"A", "B"}
    assert by_ab["exp1"]["variants"]["A"]["product_id"] == "p1"
    assert by_ab["exp1"]["variants"]["B"]["revenue_cents"] == 2000
    assert by_ab["exp1"]["total_units"] == 3
    assert by_ab["exp1"]["total_revenue"] == 3000
    assert set(by_ab["exp2"]["variants"]) == {"A"}

    row = {r["product_id"]: r for r in data["by_product"]}
    assert row["p1"]["collection"] == "Cats"
    assert row["p1"]["ab_variant"] == "A"
    assert row["p4"]["collection"] == "" and row["p4"]["ab_variant"] == ""

    analytics.print_analytics_report(data)  # must not raise


def test_default_registry_path_is_used(_isolated_tracking_registry):
    registry.record_product("p1", collection="Cats")
    client = FakeClient(
        products=[{"id": "p1", "title": "T", "tags": []}],
        orders=[_order("o1", "p1", 1, 100)],
    )
    data = analytics.compute_analytics(client)
    assert data["by_collection"] == {"Cats": {"units": 1, "revenue_cents": 100}}


def test_unreadable_registry_degrades_to_no_tracking(tmp_path):
    reg = tmp_path / "reg.json"
    reg.write_text("{broken", encoding="utf-8")
    client = FakeClient(
        products=[{"id": "p1", "title": "T", "tags": []}],
        orders=[_order("o1", "p1", 1, 100)],
    )
    data = analytics.compute_analytics(client, registry_path=str(reg))
    assert data["totals"]["units"] == 1
    assert data["by_ab_variant"] == {}
