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
"""

import argparse
import json
import sys

from .printify_client import PrintifyClient
from .products import PRODUCTS, list_product_types
from .publisher import publish_design


def cmd_publish(args):
    product_types = args.product or ["tshirt"]
    tags = [t.strip() for t in args.tags.split(",")] if args.tags else None
    price_cents = int(args.price * 100) if args.price else 0

    print(f"\n{'='*50}")
    print(f"  Printify → Etsy Publisher")
    print(f"{'='*50}")
    print(f"  Image:    {args.image}")
    print(f"  Products: {', '.join(product_types)}")
    if args.title:
        print(f"  Title:    {args.title}")
    if price_cents:
        print(f"  Price:    ${args.price:.2f}")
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
    )

    print(f"\n{'='*50}")
    print(f"  Results")
    print(f"{'='*50}")
    for r in results:
        status_icon = "✓" if r["status"] in ("created", "publishing") else "✗"
        print(f"  {status_icon} {r['product_type']}: {r['status']}")
        if "product_id" in r:
            print(f"    Product ID: {r['product_id']}")
        if "message" in r:
            print(f"    Message: {r['message']}")
        if "resolution_warning" in r:
            warn = r["resolution_warning"]
            severity = "WARNING" if warn["quality"] == "low" else "Note"
            print(f"    [{severity}] {warn['message']}")
    print()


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
    )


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
    bat.set_defaults(func=cmd_batch)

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
