"""High-level publish workflow: image → product → Etsy."""

from .printify_client import PrintifyClient
from .products import PRODUCTS, build_print_areas, build_variants


def publish_design(
    image_path: str | None = None,
    image_bytes: tuple[bytes, str] | None = None,
    product_types: list[str] | None = None,
    title: str = "",
    description: str = "",
    tags: list[str] | None = None,
    price_cents: int = 0,
    api_token: str = "",
    shop_id: str = "",
    auto_publish: bool = True,
) -> list[dict]:
    """Publish a design to one or more product types on Etsy via Printify.

    Args:
        image_path: Path to a local PNG/JPG file.
        image_bytes: Tuple of (bytes, filename) for in-memory uploads.
        product_types: List of product keys (e.g. ["tshirt", "mug"]).
        title: Product title.
        description: Product description.
        tags: List of tags (max 13 for Etsy).
        price_cents: Price in cents (e.g. 2499 = $24.99).
        api_token: Printify API token (overrides .env).
        shop_id: Printify shop ID (overrides .env).
        auto_publish: If True, automatically publish to Etsy.

    Returns:
        List of result dicts with product info and status.
    """
    client = PrintifyClient(api_token=api_token, shop_id=shop_id)

    if not product_types:
        product_types = ["tshirt"]

    # Validate product types
    for pt in product_types:
        if pt not in PRODUCTS:
            available = ", ".join(PRODUCTS.keys())
            raise ValueError(
                f"Unknown product type '{pt}'. Available: {available}"
            )

    # Step 1: Upload the image
    if image_path:
        print(f"  Uploading image: {image_path}")
        image_info = client.upload_image_from_file(image_path)
    elif image_bytes:
        data, filename = image_bytes
        print(f"  Uploading image: {filename}")
        image_info = client.upload_image_from_bytes(data, filename)
    else:
        raise ValueError("Provide either image_path or image_bytes.")

    image_id = image_info["id"]
    print(f"  Image uploaded. ID: {image_id}")

    results = []

    for pt in product_types:
        blueprint = PRODUCTS[pt]
        product_title = title or f"{blueprint.name} - Custom Design"
        product_desc = description or blueprint.description
        product_price = price_cents or blueprint.default_price

        print(f"\n  Creating product: {blueprint.name}")

        # Step 2: Fetch available variants from the API
        variant_data = client.get_variants(
            blueprint.blueprint_id, blueprint.print_provider_id
        )
        raw_variants = variant_data.get("variants", [])
        if not raw_variants:
            results.append(
                {
                    "product_type": pt,
                    "status": "error",
                    "message": "No variants available for this blueprint/provider.",
                }
            )
            continue

        variants = build_variants(raw_variants, product_price)
        variant_ids = [v["id"] for v in raw_variants]

        # Step 3: Build print areas
        print_areas = build_print_areas(
            image_id, blueprint.print_area_key, variant_ids
        )

        # Step 4: Create the product
        product = client.create_product(
            blueprint_id=blueprint.blueprint_id,
            print_provider_id=blueprint.print_provider_id,
            variants=variants,
            print_areas=print_areas,
            title=product_title,
            description=product_desc,
            tags=tags,
        )

        product_id = product["id"]
        print(f"  Product created. ID: {product_id}")

        result = {
            "product_type": pt,
            "product_id": product_id,
            "title": product_title,
            "status": "created",
        }

        # Step 5: Publish to Etsy
        if auto_publish:
            print(f"  Publishing to Etsy...")
            client.publish_product(product_id)
            result["status"] = "publishing"
            print(f"  Product is being published to Etsy!")

        results.append(result)

    return results
