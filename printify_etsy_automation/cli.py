"""CLI interface for Printify-Etsy automation.

Usage:
    # Publish a design as a t-shirt
    python -m printify_etsy_automation.cli publish design.png --product tshirt

    # Publish to multiple product types
    python -m printify_etsy_automation.cli publish design.png --product tshirt --product mug

    # Custom title and price
    python -m printify_etsy_automation.cli publish design.png \\
        --product tshirt \\
        --title "Cool Cat Tee" \\
        --price 19.99 \\
        --tags "cat,funny,custom"

    # List available product types
    python -m printify_etsy_automation.cli list-products

    # List your Printify shops (to find your shop ID)
    python -m printify_etsy_automation.cli list-shops

    # Browse Printify catalog
    python -m printify_etsy_automation.cli list-blueprints
    python -m printify_etsy_automation.cli list-providers --blueprint-id 6

    # Read-only shipping audit (authorize Etsy once, then audit)
    python -m printify_etsy_automation.cli etsy-auth start
    python -m printify_etsy_automation.cli etsy-auth finish '<redirected URL>'
    python -m printify_etsy_automation.cli shipping-audit --countries US,CA,GB
"""

import argparse
import json
import sys

import requests

from .pricing import dollars_to_cents
from .printify_client import PrintifyClient
from .products import PRODUCTS, list_product_types
from .publisher import publish_design


def _price_cents_or_exit(price) -> int:
    """Convert a --price value to cents; print one line and exit if invalid."""
    try:
        return dollars_to_cents(price)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)


def cmd_publish(args):
    product_types = args.product or ["tshirt"]
    tags = [t.strip() for t in args.tags.split(",")] if args.tags else None
    # An omitted (or zero) price means "use the product's default price".
    price_cents = _price_cents_or_exit(args.price) if args.price else 0
    colors = [c.strip() for c in args.colors.split(",")] if args.colors else None
    sizes = [s.strip() for s in args.sizes.split(",")] if args.sizes else None

    print(f"\n{'='*50}")
    print(f"  Printify → Etsy Publisher")
    print(f"{'='*50}")
    print(f"  Image:    {args.image}")
    print(f"  Products: {', '.join(product_types)}")
    if args.title:
        print(f"  Title:    {args.title}")
    if price_cents:
        print(f"  Price:    ${args.price:.2f}")
    if colors:
        print(f"  Colors:   {', '.join(colors)}")
    if sizes:
        print(f"  Sizes:    {', '.join(sizes)}")
    print(f"{'='*50}\n")

    results = publish_design(
        image_path=args.image,
        product_types=product_types,
        title=args.title or "",
        description=args.description or "",
        tags=tags,
        price_cents=price_cents,
        auto_publish=not args.no_publish,
        use_seo=args.seo,
        seo_hint=args.seo_hint or "",
        colors=colors,
        sizes=sizes,
        size_upcharges={} if args.no_upcharge else None,
        remove_bg=args.remove_bg,
        auto_crop=args.auto_crop,
        collection=args.collection or "",
        ab_titles=args.ab_titles or 0,
    )

    print(f"\n{'='*50}")
    print(f"  Results")
    print(f"{'='*50}")
    failures = [r for r in results if r["status"] not in ("created", "publishing")]
    for r in results:
        status_icon = "✓" if r["status"] in ("created", "publishing") else "✗"
        label = r["product_type"]
        if r.get("ab_variant"):
            label += f" [{r['ab_variant']}]"
        print(f"  {status_icon} {label}: {r['status']}")
        if "product_id" in r:
            print(f"    Product ID: {r['product_id']}")
        if "message" in r:
            print(f"    Message: {r['message']}")
        if "tracking_warning" in r:
            print(f"    [WARNING] {r['tracking_warning']}")
        if "resolution_warning" in r:
            warn = r["resolution_warning"]
            severity = "WARNING" if warn["quality"] == "low" else "Note"
            print(f"    [{severity}] {warn['message']}")
    print()

    if failures:
        print(f"  {len(failures)} of {len(results)} product(s) FAILED:")
        for r in failures:
            where = f" (product {r['product_id']} exists)" if r.get("product_id") else ""
            print(
                f"    ✗ {r['product_type']}{where}: "
                f"{r.get('message', r['status'])}"
            )
        print()
        sys.exit(1)


def cmd_analytics(args):
    """Show revenue analytics with breakdowns."""
    from .analytics import compute_analytics, print_analytics_report

    client = PrintifyClient()
    print(f"\n  Fetching data for the last {args.days} days...")
    data = compute_analytics(client, days=args.days)
    print_analytics_report(data)


def cmd_batch(args):
    from .batch import batch_publish

    product_types = args.product or ["tshirt"]
    batch_publish(
        folder=args.folder,
        product_types=product_types,
        use_seo=not args.no_seo,
        seo_hint=args.hint or "",
        hints_file=args.hints_file,
        recursive=args.recursive,
        force=args.force,
        auto_publish=args.publish,
        rate_limit_sec=args.rate_limit,
        dry_run=args.dry_run,
        collection=args.collection or "",
    )


def cmd_bulk_edit(args):
    """Update fields across multiple existing products."""
    client = PrintifyClient()
    product_ids = [pid.strip() for pid in args.product_ids.split(",")]

    updates = {}
    if args.title:
        updates["title"] = args.title
    if args.description:
        updates["description"] = args.description
    if args.tags:
        updates["tags"] = [t.strip() for t in args.tags.split(",")][:13]
    if args.price is not None:
        # Update all variant prices — requires fetching current product first
        pass  # handled below

    if not updates and args.price is None:
        print("No fields to update. Use --title, --description, --tags, or --price.")
        return

    price_cents = (
        _price_cents_or_exit(args.price) if args.price is not None else None
    )
    if price_cents == 0:
        print("Error: --price must be greater than 0 for bulk-edit.", file=sys.stderr)
        sys.exit(1)

    print(f"\n{'='*50}")
    print(f"  Bulk Edit — {len(product_ids)} products")
    print(f"{'='*50}")
    if updates:
        print(f"  Fields: {', '.join(updates.keys())}")
    if args.price is not None:
        print(f"  New price: ${args.price:.2f}")
    print()

    for pid in product_ids:
        try:
            if args.price is not None:
                # Fetch product to get variants, then update prices
                product = client.get_product(pid)
                variant_updates = []
                for v in product.get("variants", []):
                    variant_updates.append({
                        "id": v["id"],
                        "price": price_cents,
                    })
                updates["variants"] = variant_updates

            client.update_product(pid, **updates)
            print(f"  Updated: {pid}")
        except Exception as e:
            print(f"  FAILED: {pid} — {e}")

    print()


def cmd_list_shop_products(args):
    """List products currently in the Printify shop."""
    client = PrintifyClient()
    total = 0
    print(f"\n{'='*60}")
    print(f"  Products in your Printify shop")
    print(f"{'='*60}")

    for p in client.list_all_products():
        total += 1
        status = "published" if p.get("visible") else "draft"
        print(f"  {p['id']}  [{status:9s}]  {p.get('title', 'Untitled')}")

    print(f"\n  Total: {total} products\n")


def cmd_orders(args):
    """Show recent orders from Printify."""
    client = PrintifyClient()
    page = 1
    all_orders = []

    while True:
        result = client.get_orders(page=page, limit=25)
        orders = result.get("data", [])
        if not orders:
            break
        all_orders.extend(orders)
        if len(all_orders) >= args.limit:
            all_orders = all_orders[: args.limit]
            break
        if result.get("last_page", page) <= page:
            break
        page += 1

    print(f"\n{'='*70}")
    print(f"  Orders ({len(all_orders)} shown)")
    print(f"{'='*70}")

    if not all_orders:
        print("  No orders found.\n")
        return

    total_revenue = 0
    for order in all_orders:
        oid = order.get("id", "?")
        status = order.get("status", "unknown")
        created = order.get("created_at", "")[:10]
        line_items = order.get("line_items", [])
        item_count = len(line_items)

        # Sum line item costs
        order_total = 0
        for li in line_items:
            cost = li.get("metadata", {}).get("price", 0)
            qty = li.get("quantity", 1)
            order_total += cost * qty
        total_revenue += order_total

        status_icon = {
            "fulfilled": "+",
            "on-hold": "~",
            "pending": ".",
            "canceled": "x",
        }.get(status, "?")

        print(
            f"  [{status_icon}] {oid}  {created}  "
            f"{status:12s}  {item_count} item(s)  "
            f"${order_total / 100:.2f}"
        )

    print(f"\n  Revenue total: ${total_revenue / 100:.2f}")
    print()


def _fail(exc) -> None:
    """Print one error line and exit non-zero (a read failed)."""
    print(f"Error: {exc}", file=sys.stderr)
    sys.exit(1)


def _print_etsy_status(status: dict) -> None:
    """Describe the stored Etsy authorization; never prints a token."""
    if not status["authorized"]:
        print("  Etsy: not authorized.")
        if status.get("pending_authorization"):
            print("  An authorization is in progress: run 'etsy-auth finish <redirected URL>'.")
        else:
            print("  Run 'etsy-auth start' to begin.")
        return
    print("  Etsy: authorized.")
    print(f"  Scopes: {status.get('scope') or 'unknown'}")
    left = status["access_token_expires_in"]
    print(
        "  Access token: "
        + (f"valid for {left // 60} more minute(s)" if left > 0 else "expired")
        + " (refreshed automatically)"
    )
    refresh_left = status.get("refresh_token_expires_in")
    if not status.get("has_refresh_token"):
        print("  Refresh token: missing; authorize again when the access token expires.")
    elif refresh_left is not None:
        print(f"  Refresh token: about {max(refresh_left, 0) // 86400} day(s) left")


def cmd_etsy_auth(args):
    """Authorize read-only access to the Etsy shop (start/finish/listen/status)."""
    from . import config, etsy_auth

    try:
        if args.etsy_auth_command == "start":
            url = etsy_auth.start_authorization()
            print("\n  1. Open this URL in your browser and approve read access:\n")
            print(f"  {url}\n")
            print(
                "  2. Etsy then redirects the browser to "
                f"{config.ETSY_REDIRECT_URI}?code=...&state=...\n"
                "     The page itself may fail to load; that is expected. Copy the\n"
                "     full address from the browser's address bar and run:\n\n"
                "       python -m printify_etsy_automation etsy-auth finish "
                "'<redirected URL>'\n"
            )
        elif args.etsy_auth_command == "finish":
            if len(args.redirect) > 2:
                _fail("Give the redirected URL, or the code followed by the state.")
            status = etsy_auth.finish_authorization(
                args.redirect[0],
                args.redirect[1] if len(args.redirect) > 1 else "",
            )
            print("\n  Etsy authorization stored.")
            _print_etsy_status(status)
            print()
        elif args.etsy_auth_command == "listen":
            def announce(url):
                print("\n  Open this URL in a browser on this computer:\n")
                print(f"  {url}\n")
                print(
                    f"  Waiting up to {args.timeout} seconds for Etsy to redirect "
                    f"to {config.ETSY_REDIRECT_URI} ..."
                )

            status = etsy_auth.authorize_with_listener(
                timeout=args.timeout, announce=announce
            )
            print("\n  Etsy authorization stored.")
            _print_etsy_status(status)
            print()
        else:
            print()
            _print_etsy_status(etsy_auth.token_status())
            print()
    except (etsy_auth.EtsyError, OSError, requests.RequestException) as exc:
        _fail(exc)


def cmd_shipping_audit(args):
    """Compare Printify shipping costs with the Etsy shipping profiles."""
    from . import shipping_audit
    from .etsy_auth import EtsyError
    from .etsy_client import EtsyClient

    countries = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
    if not countries:
        print("Error: --countries is empty.", file=sys.stderr)
        sys.exit(2)
    if args.threshold < 0:
        print("Error: --threshold must not be negative.", file=sys.stderr)
        sys.exit(2)

    try:
        report = shipping_audit.build_audit(
            PrintifyClient(), EtsyClient(), countries, args.threshold
        )
    except (EtsyError, RuntimeError, ValueError, OSError,
            requests.RequestException) as exc:
        _fail(exc)

    # Mismatches are findings, not failures: the exit code stays 0.
    if args.json:
        print(json.dumps(shipping_audit.to_jsonable(report), indent=2))
    else:
        print(shipping_audit.format_report(report))


def cmd_list_products(args):
    print("\nAvailable product types:")
    print("-" * 40)
    for pt in list_product_types():
        print(f"  {pt['key']:15s} → {pt['name']}")
    print()


def cmd_list_shops(args):
    client = PrintifyClient()
    shops = client.get_shops()
    print("\nYour Printify shops:")
    print("-" * 40)
    for shop in shops:
        print(f"  ID: {shop['id']}")
        print(f"  Title: {shop['title']}")
        print(f"  Sales Channel: {shop.get('sales_channel', 'N/A')}")
        print()


def cmd_list_blueprints(args):
    client = PrintifyClient()
    blueprints = client.get_blueprints()
    print(f"\nPrintify Catalog ({len(blueprints)} blueprints):")
    print("-" * 60)

    query = args.search.lower() if args.search else None
    for bp in blueprints:
        if query and query not in bp["title"].lower():
            continue
        print(f"  ID: {bp['id']:5d}  {bp['title']}")

    print()


def cmd_list_providers(args):
    client = PrintifyClient()
    providers = client.get_print_providers(args.blueprint_id)
    print(f"\nPrint providers for blueprint {args.blueprint_id}:")
    print("-" * 60)
    for p in providers:
        print(f"  ID: {p['id']:5d}  {p['title']}")
    print()


def main():
    parser = argparse.ArgumentParser(
        prog="printify-etsy",
        description="Automate publishing designs from Printify to Etsy",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # ── publish ───────────────────────────────────────────────────
    pub = subparsers.add_parser("publish", help="Publish a design to Etsy")
    pub.add_argument("image", help="Path to the PNG/JPG image file")
    pub.add_argument(
        "--product", "-p",
        action="append",
        choices=list(PRODUCTS.keys()),
        help="Product type (can specify multiple). Default: tshirt",
    )
    pub.add_argument("--title", "-t", help="Product title")
    pub.add_argument("--description", "-d", help="Product description")
    pub.add_argument(
        "--tags",
        help="Comma-separated tags (max 13 for Etsy)",
    )
    pub.add_argument(
        "--price",
        type=float,
        help="Price in dollars (e.g. 24.99). Default: $24.99",
    )
    pub.add_argument(
        "--colors",
        help="Comma-separated colors to enable (e.g. 'Black,White,Navy'). "
        "Omit to enable all colors.",
    )
    pub.add_argument(
        "--sizes",
        help="Comma-separated sizes to enable (e.g. 'S,M,L,XL'). "
        "Omit to enable all sizes.",
    )
    pub.add_argument(
        "--no-upcharge",
        action="store_true",
        help="Disable automatic price upcharge for larger sizes (2XL+)",
    )
    pub.add_argument(
        "--remove-bg",
        action="store_true",
        help="Remove image background before upload (requires rembg)",
    )
    pub.add_argument(
        "--auto-crop",
        action="store_true",
        help="Auto-crop transparent/white borders before upload",
    )
    pub.add_argument(
        "--no-publish",
        action="store_true",
        help="Create product but don't publish to Etsy yet",
    )
    pub.add_argument(
        "--seo",
        action="store_true",
        help="Auto-generate title/tags/description via Claude Vision "
        "(requires ANTHROPIC_API_KEY, falls back to heuristic)",
    )
    pub.add_argument(
        "--seo-hint",
        help="Optional hint to guide SEO generation "
        "(e.g. 'minimalist cat illustration')",
    )
    pub.add_argument(
        "--collection",
        help="Collection name to group this product under "
        "(e.g. 'Motivational Quotes'). Stored in the local tracking "
        "registry for analytics.",
    )
    pub.add_argument(
        "--ab-titles",
        type=int,
        default=0,
        help="Create N title variants per product for A/B testing "
        "(e.g. --ab-titles 3). Requires --seo. Default: 0 (off).",
    )
    pub.set_defaults(func=cmd_publish)

    # ── batch ─────────────────────────────────────────────────────
    bat = subparsers.add_parser(
        "batch",
        help="Publish every image in a folder. Writes batch_manifest.json "
        "for progress/resume. Supports --dry-run, --recursive, --publish.",
    )
    bat.add_argument("folder", help="Path to a folder of PNG/JPG/WEBP images")
    bat.add_argument(
        "--product", "-p",
        action="append",
        choices=list(PRODUCTS.keys()),
        help="Product type (repeat for multiple). Default: tshirt",
    )
    bat.add_argument(
        "--no-seo",
        action="store_true",
        help="Disable SEO generation (default: on in batch mode)",
    )
    bat.add_argument(
        "--hint",
        help="Global SEO hint, overridden per-file by hints.txt if present",
    )
    bat.add_argument(
        "--hints-file",
        help="Path to a custom hints file (default: <folder>/hints.txt)",
    )
    bat.add_argument("--recursive", "-r", action="store_true")
    bat.add_argument(
        "--force", "-f",
        action="store_true",
        help="Reprocess images already recorded in the manifest",
    )
    bat.add_argument(
        "--publish",
        action="store_true",
        help="Auto-publish to Etsy. Default: create Printify drafts only.",
    )
    bat.add_argument(
        "--rate-limit",
        type=float,
        default=1.0,
        help="Seconds between images (default: 1.0) to avoid API throttling",
    )
    bat.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview SEO output only; skip all Printify API calls",
    )
    bat.add_argument(
        "--collection",
        help="Collection name recorded (in the local tracking registry) "
        "for all products in this batch",
    )
    bat.set_defaults(func=cmd_batch)

    # ── analytics ─────────────────────────────────────────────────
    ana = subparsers.add_parser(
        "analytics",
        help="Revenue analytics: top sellers, by product type, by collection, A/B results",
    )
    ana.add_argument(
        "--days", "-d",
        type=int,
        default=30,
        help="Analyze orders from the last N days (default: 30)",
    )
    ana.set_defaults(func=cmd_analytics)

    # ── orders ────────────────────────────────────────────────────
    ords = subparsers.add_parser(
        "orders",
        help="Show recent orders and revenue from Printify",
    )
    ords.add_argument(
        "--limit", "-n",
        type=int,
        default=50,
        help="Max orders to show (default: 50)",
    )
    ords.set_defaults(func=cmd_orders)

    # ── bulk-edit ─────────────────────────────────────────────────
    be = subparsers.add_parser(
        "bulk-edit",
        help="Update title/description/tags/price across multiple products",
    )
    be.add_argument(
        "product_ids",
        help="Comma-separated Printify product IDs",
    )
    be.add_argument("--title", help="New title for all products")
    be.add_argument("--description", help="New description")
    be.add_argument("--tags", help="Comma-separated tags (max 13)")
    be.add_argument("--price", type=float, help="New price in dollars")
    be.set_defaults(func=cmd_bulk_edit)

    # ── shop-products ────────────────────────────────────────────
    sp = subparsers.add_parser(
        "shop-products",
        help="List all products in your Printify shop",
    )
    sp.set_defaults(func=cmd_list_shop_products)

    # ── etsy-auth ─────────────────────────────────────────────────
    ea = subparsers.add_parser(
        "etsy-auth",
        help="Authorize read-only access to your Etsy shop (for shipping-audit)",
    )
    ea_sub = ea.add_subparsers(dest="etsy_auth_command", required=True)
    ea_sub.add_parser(
        "start",
        help="Print the authorization URL (works when this runs on a remote machine)",
    )
    ea_finish = ea_sub.add_parser(
        "finish",
        help="Complete the authorization with the redirected URL, or code and state",
    )
    ea_finish.add_argument(
        "redirect",
        nargs="+",
        metavar="URL_OR_CODE",
        help="The full redirected URL (quote it), or the code followed by the state",
    )
    ea_listen = ea_sub.add_parser(
        "listen",
        help="Authorize with a local callback listener (your own computer only)",
    )
    ea_listen.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Seconds to wait for the callback (default: 300)",
    )
    ea_sub.add_parser("status", help="Show whether Etsy access is authorized")
    ea.set_defaults(func=cmd_etsy_auth)

    # ── shipping-audit ────────────────────────────────────────────
    sa = subparsers.add_parser(
        "shipping-audit",
        help="Read-only: compare Printify shipping costs with what each "
        "Etsy listing's shipping profile charges, per country",
    )
    sa.add_argument(
        "--countries",
        default="US,CA,GB,DE,AU",
        help="Comma-separated ISO country codes (default: US,CA,GB,DE,AU)",
    )
    sa.add_argument(
        "--threshold",
        type=float,
        default=0.50,
        help="Flag when Etsy charges less than Printify by more than this "
        "amount (default: 0.50)",
    )
    sa.add_argument("--json", action="store_true", help="Output JSON")
    sa.set_defaults(func=cmd_shipping_audit)

    # ── list-products ─────────────────────────────────────────────
    lp = subparsers.add_parser("list-products", help="List available product types")
    lp.set_defaults(func=cmd_list_products)

    # ── list-shops ────────────────────────────────────────────────
    ls = subparsers.add_parser("list-shops", help="List your Printify shops")
    ls.set_defaults(func=cmd_list_shops)

    # ── list-blueprints ───────────────────────────────────────────
    lb = subparsers.add_parser(
        "list-blueprints", help="Browse Printify catalog blueprints"
    )
    lb.add_argument("--search", "-s", help="Filter by name")
    lb.set_defaults(func=cmd_list_blueprints)

    # ── list-providers ────────────────────────────────────────────
    lprov = subparsers.add_parser(
        "list-providers", help="List print providers for a blueprint"
    )
    lprov.add_argument(
        "--blueprint-id", "-b", type=int, required=True, help="Blueprint ID"
    )
    lprov.set_defaults(func=cmd_list_providers)

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
