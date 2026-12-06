"""Revenue analytics: correlate orders with products to find top sellers.

Fetches orders and products from Printify, joins them, and produces
breakdowns by design, product type, time period, and A/B title variant.

Collection and A/B membership come from the local tracking registry
(see registry.py), keyed by Printify product ID — not from product tags.
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from .printify_client import PrintifyClient
from . import registry


@dataclass
class DesignStats:
    """Revenue/unit stats for a single product (or design group)."""
    product_id: str = ""
    title: str = ""
    product_type: str = ""
    collection: str = ""
    ab_variant: str = ""
    ab_experiment: str = ""
    units_sold: int = 0
    revenue_cents: int = 0
    orders: list[str] = field(default_factory=list)

    @property
    def revenue_dollars(self) -> float:
        return self.revenue_cents / 100


def fetch_all_orders(
    client: PrintifyClient,
    days: int = 30,
    max_pages: int = 20,
) -> list[dict]:
    """Fetch orders from the last N days."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    all_orders: list[dict] = []

    for page in range(1, max_pages + 1):
        result = client.get_orders(page=page, limit=25)
        orders = result.get("data", [])
        if not orders:
            break

        for order in orders:
            created = order.get("created_at", "")
            try:
                order_time = datetime.fromisoformat(
                    created.replace("Z", "+00:00")
                )
                if order_time < cutoff:
                    return all_orders
            except (ValueError, AttributeError):
                pass
            all_orders.append(order)

        if result.get("last_page", page) <= page:
            break

    return all_orders


def fetch_product_map(
    client: PrintifyClient,
    max_pages: int = 10,
) -> dict[str, dict]:
    """Fetch all products, return {product_id: product_dict}."""
    products: dict[str, dict] = {}
    for page in range(1, max_pages + 1):
        result = client.list_products(page=page, limit=100)
        for p in result.get("data", []):
            products[p["id"]] = p
        if len(result.get("data", [])) < 100:
            break
    return products


def _load_tracking(registry_path: Optional[str] = None) -> dict[str, dict]:
    """Load the tracking registry; an unreadable one yields no tracking."""
    try:
        return registry.load_registry(registry_path)
    except registry.RegistryError as exc:
        print(f"  [warning] {exc} — collection and A/B breakdowns unavailable.")
        return {}


def compute_analytics(
    client: PrintifyClient,
    days: int = 30,
    registry_path: Optional[str] = None,
) -> dict:
    """Compute full analytics breakdown.

    Returns a dict with:
        by_product: list of DesignStats sorted by revenue (descending)
        by_product_type: {type: {units, revenue_cents}}
        by_collection: {collection: {units, revenue_cents}}
        by_ab_variant: {ab_experiment: {variants: {label: {units,
            revenue_cents, product_id, title}}, total_units, total_revenue,
            source_image, product_type}}
        totals: {units, revenue_cents, order_count}
    """
    orders = fetch_all_orders(client, days=days)
    products = fetch_product_map(client)
    tracking = _load_tracking(registry_path)

    # Build per-product stats
    stats: dict[str, DesignStats] = {}

    for order in orders:
        order_id = order.get("id", "")
        for li in order.get("line_items", []):
            pid = li.get("product_id", "")
            if not pid:
                continue

            if pid not in stats:
                product = products.get(pid, {})
                tracked = tracking.get(pid) or {}
                stats[pid] = DesignStats(
                    product_id=pid,
                    title=product.get("title", "Unknown"),
                    collection=tracked.get("collection", "") or "",
                    ab_variant=tracked.get("ab_label", "") or "",
                    ab_experiment=tracked.get("ab_experiment", "") or "",
                )

            qty = li.get("quantity", 1)
            price = li.get("metadata", {}).get("price", 0)
            stats[pid].units_sold += qty
            stats[pid].revenue_cents += price * qty
            if order_id not in stats[pid].orders:
                stats[pid].orders.append(order_id)

    # Sort by revenue descending
    by_product = sorted(
        stats.values(), key=lambda s: s.revenue_cents, reverse=True
    )

    # Aggregate by product type
    by_type: dict[str, dict] = defaultdict(lambda: {"units": 0, "revenue_cents": 0})
    for s in by_product:
        product = products.get(s.product_id, {})
        # Try to determine product type from blueprint
        bp_id = product.get("blueprint_id")
        ptype = _blueprint_to_type(bp_id) if bp_id else "unknown"
        s.product_type = ptype
        by_type[ptype]["units"] += s.units_sold
        by_type[ptype]["revenue_cents"] += s.revenue_cents

    # Aggregate by collection
    by_collection: dict[str, dict] = defaultdict(
        lambda: {"units": 0, "revenue_cents": 0}
    )
    for s in by_product:
        col = s.collection or "(no collection)"
        by_collection[col]["units"] += s.units_sold
        by_collection[col]["revenue_cents"] += s.revenue_cents

    # Aggregate A/B variants: all variants of one design + product type
    # share an ab_experiment id in the tracking registry.
    by_ab: dict[str, dict] = {}
    for s in by_product:
        if s.ab_variant and s.ab_experiment:
            tracked = tracking.get(s.product_id) or {}
            group = by_ab.setdefault(
                s.ab_experiment,
                {
                    "variants": {},
                    "total_units": 0,
                    "total_revenue": 0,
                    "source_image": tracked.get("source_image", ""),
                    "product_type": tracked.get("product_type", ""),
                },
            )
            group["variants"][s.ab_variant] = {
                "units": s.units_sold,
                "revenue_cents": s.revenue_cents,
                "product_id": s.product_id,
                "title": s.title,
            }
            group["total_units"] += s.units_sold
            group["total_revenue"] += s.revenue_cents

    # Totals
    total_units = sum(s.units_sold for s in by_product)
    total_revenue = sum(s.revenue_cents for s in by_product)

    return {
        "by_product": [
            {
                "product_id": s.product_id,
                "title": s.title,
                "product_type": s.product_type,
                "collection": s.collection,
                "ab_variant": s.ab_variant,
                "ab_experiment": s.ab_experiment,
                "units_sold": s.units_sold,
                "revenue_cents": s.revenue_cents,
                "order_count": len(s.orders),
            }
            for s in by_product
        ],
        "by_product_type": dict(by_type),
        "by_collection": dict(by_collection),
        "by_ab_variant": by_ab,
        "totals": {
            "units": total_units,
            "revenue_cents": total_revenue,
            "order_count": len(orders),
            "days": days,
        },
    }


# Map blueprint IDs back to our product type keys
_BLUEPRINT_TYPE_MAP: dict[int, str] = {}


def _blueprint_to_type(blueprint_id: int) -> str:
    """Convert a Printify blueprint ID to our product type key."""
    if not _BLUEPRINT_TYPE_MAP:
        from .products import PRODUCTS
        for key, bp in PRODUCTS.items():
            _BLUEPRINT_TYPE_MAP[bp.blueprint_id] = key
    return _BLUEPRINT_TYPE_MAP.get(blueprint_id, "other")


def print_analytics_report(data: dict) -> None:
    """Pretty-print analytics to stdout."""
    totals = data["totals"]

    print(f"\n{'=' * 65}")
    print(f"  Revenue Analytics — last {totals['days']} days")
    print(f"{'=' * 65}")
    print(
        f"  {totals['order_count']} orders | "
        f"{totals['units']} units | "
        f"${totals['revenue_cents'] / 100:.2f} revenue"
    )
    print()

    # Top sellers
    by_product = data["by_product"]
    if by_product:
        print(f"  Top Sellers")
        print(f"  {'-' * 58}")
        for i, p in enumerate(by_product[:15], 1):
            title = p["title"][:35]
            print(
                f"  {i:2d}. {title:35s}  "
                f"{p['units_sold']:4d} units  "
                f"${p['revenue_cents'] / 100:8.2f}"
            )
        print()

    # By product type
    by_type = data["by_product_type"]
    if by_type:
        print(f"  By Product Type")
        print(f"  {'-' * 45}")
        for ptype, stats in sorted(
            by_type.items(), key=lambda x: x[1]["revenue_cents"], reverse=True
        ):
            print(
                f"  {ptype:15s}  "
                f"{stats['units']:4d} units  "
                f"${stats['revenue_cents'] / 100:8.2f}"
            )
        print()

    # By collection
    by_col = data["by_collection"]
    if by_col and not (len(by_col) == 1 and "(no collection)" in by_col):
        print(f"  By Collection")
        print(f"  {'-' * 45}")
        for col, stats in sorted(
            by_col.items(), key=lambda x: x[1]["revenue_cents"], reverse=True
        ):
            print(
                f"  {col:20s}  "
                f"{stats['units']:4d} units  "
                f"${stats['revenue_cents'] / 100:8.2f}"
            )
        print()

    # A/B test results
    by_ab = data["by_ab_variant"]
    if by_ab:
        print(f"  A/B Test Results")
        print(f"  {'-' * 58}")
        for experiment, info in by_ab.items():
            label = " / ".join(
                part for part in
                (info.get("source_image"), info.get("product_type")) if part
            ) or experiment
            print(f"  {label[:40]}")
            for variant, vdata in sorted(info["variants"].items()):
                winner = ""
                # Mark the variant with most revenue
                best_rev = max(
                    v["revenue_cents"] for v in info["variants"].values()
                )
                if vdata["revenue_cents"] == best_rev and len(info["variants"]) > 1:
                    winner = " <-- winner"
                print(
                    f"    [{variant}] "
                    f"{vdata['units']:3d} units  "
                    f"${vdata['revenue_cents'] / 100:7.2f}"
                    f"{winner}  {str(vdata.get('title', ''))[:40]}"
                )
        print()

    print(f"{'=' * 65}\n")
