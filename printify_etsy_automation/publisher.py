"""High-level publish workflow: image → product → Etsy."""

import io

from .printify_client import PrintifyClient
from .products import (
    PRODUCTS,
    build_print_areas,
    build_variants,
    check_resolution,
    compute_scale,
    extract_placeholder_size,
)
from .image_utils import preprocess_image
from .seo import generate_seo, ETSY_MAX_TAGS


def _merge_tags(
    *sources: list[str] | None,
    limit: int = ETSY_MAX_TAGS,
) -> list[str]:
    """Merge multiple tag lists, dedup case-insensitively, cap at *limit*.

    Earlier sources win — SEO/user tags take priority, then product defaults
    fill the remaining slots. The result always has up to *limit* tags.
    """
    seen: set[str] = set()
    merged: list[str] = []
    for source in sources:
        if not source:
            continue
        for tag in source:
            key = tag.strip().lower()
            if key and key not in seen:
                seen.add(key)
                merged.append(tag.strip())
                if len(merged) >= limit:
                    return merged
    return merged


def _get_image_dimensions(
    image_path: str | None, image_bytes: bytes | None
) -> tuple[int, int] | None:
    """Try to read image width/height. Returns None if Pillow is unavailable."""
    try:
        from PIL import Image
    except ImportError:
        return None
    if image_path:
        with Image.open(image_path) as img:
            return img.size
    elif image_bytes:
        with Image.open(io.BytesIO(image_bytes)) as img:
            return img.size
    return None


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
    use_seo: bool = False,
    seo_hint: str = "",
    colors: list[str] | None = None,
    sizes: list[str] | None = None,
    size_upcharges: dict[str, int] | None = None,
    remove_bg: bool = False,
    auto_crop: bool = False,
    collection: str = "",
    ab_titles: int = 0,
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

    # Step 0: Image preprocessing (if requested)
    if remove_bg or auto_crop:
        print("  Preprocessing image...")
        raw = None
        if image_path:
            raw = None  # preprocess_image reads from path
        elif image_bytes:
            raw = image_bytes[0]
        proc_bytes, proc_name = preprocess_image(
            image_path=image_path,
            image_bytes=raw,
            remove_bg=remove_bg,
            auto_crop=auto_crop,
        )
        # Switch to the processed version for upload
        image_bytes = (proc_bytes, proc_name)
        image_path = None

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

    # Try to read image dimensions for smart scaling
    raw_bytes = None
    if image_bytes:
        raw_bytes = image_bytes[0]
    image_dims = _get_image_dimensions(image_path, raw_bytes)
    if image_dims:
        print(f"  Image dimensions: {image_dims[0]}x{image_dims[1]}px")

    # Optional: auto-generate SEO metadata from the image
    seo_meta = None
    if use_seo and (not title or not description or not tags):
        print("  Generating SEO metadata...")
        seo_meta = generate_seo(
            image_path=image_path,
            image_bytes=raw_bytes,
            hint=seo_hint,
            product_types=product_types,
        )
        print(f"  SEO source: {seo_meta.source}")
        if not title:
            title = seo_meta.title
        if not description:
            description = seo_meta.description
        if not tags:
            tags = seo_meta.tags

    # A/B title variants: generate alternative titles for split testing
    ab_title_variants: list[str] = []
    if ab_titles >= 2 and use_seo:
        ab_title_variants = _generate_ab_titles(
            base_title=title,
            hint=seo_hint,
            count=ab_titles,
            image_path=image_path,
            image_bytes=raw_bytes,
        )
        if ab_title_variants:
            print(f"  A/B title variants: {ab_title_variants}")

    results = []

    for pt in product_types:
        blueprint = PRODUCTS[pt]
        product_title = title or f"{blueprint.name} - Custom Design"
        product_price = price_cents or blueprint.default_price

        # Build a rich description: user/SEO text on top, then product details
        base_desc = description or blueprint.description
        if blueprint.rich_details_html:
            product_desc = f"<p>{base_desc}</p>\n{blueprint.rich_details_html}"
        else:
            product_desc = base_desc

        # Merge SEO/user tags with product defaults to always fill 13 slots.
        # Priority: user/SEO tags first, then product-specific defaults.
        product_tags = _merge_tags(tags, blueprint.default_tags)

        # Inject collection and A/B tracking tags (these use a reserved
        # prefix format so analytics can parse them back out).
        meta_tags: list[str] = []
        if collection:
            meta_tags.append(f"collection:{collection}")
        # Meta tags go at the end, after the 13 Etsy-visible tags.
        # Printify stores them all, Etsy only shows the first 13.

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

        variants = build_variants(
            raw_variants, product_price,
            default_keyword=blueprint.default_variant_keyword,
            colors=colors,
            sizes=sizes,
            size_upcharges=size_upcharges,
        )
        variant_ids = [v["id"] for v in raw_variants]

        # Step 3: Compute smart scale based on image vs print area dimensions
        scale = 1.0
        ph_size = extract_placeholder_size(
            raw_variants, blueprint.print_area_key
        )
        if ph_size and image_dims:
            img_w, img_h = image_dims
            ph_w, ph_h = ph_size
            scale = compute_scale(img_w, img_h, ph_w, ph_h, fit="contain")
            print(
                f"  Print area: {ph_w}x{ph_h}px | "
                f"Image: {img_w}x{img_h}px | Scale: {scale:.3f}"
            )
        elif ph_size:
            print(
                f"  Print area: {ph_size[0]}x{ph_size[1]}px | "
                f"Scale: 1.0 (install Pillow for smart scaling)"
            )

        # Step 4: Check resolution quality
        resolution_warning = None
        if ph_size and image_dims:
            img_w, img_h = image_dims
            ph_w, ph_h = ph_size
            res_check = check_resolution(img_w, img_h, ph_w, ph_h)
            if res_check["quality"] != "good":
                resolution_warning = res_check
                icon = "!!" if res_check["quality"] == "low" else "!"
                print(f"  [{icon}] {res_check['message']}")

        # Step 5: Build print areas
        print_areas = build_print_areas(
            image_id, blueprint.print_area_key, variant_ids, scale=scale
        )

        # Determine which titles to create (1 normally, N for A/B testing)
        titles_to_create: list[tuple[str, str]] = [(product_title, "")]
        if ab_title_variants:
            labels = "ABCDE"
            titles_to_create = [
                (variant_title, labels[i] if i < len(labels) else str(i + 1))
                for i, variant_title in enumerate(ab_title_variants)
            ]

        for variant_title, ab_label in titles_to_create:
            # Add A/B label to title and tags
            final_title = variant_title
            final_tags = list(product_tags) + list(meta_tags)
            if ab_label:
                final_title = f"{variant_title} [{ab_label}]"
                final_tags.append(f"ab:{ab_label}")
                print(f"  A/B variant [{ab_label}]: {final_title}")

            # Step 6: Create the product
            product = client.create_product(
                blueprint_id=blueprint.blueprint_id,
                print_provider_id=blueprint.print_provider_id,
                variants=variants,
                print_areas=print_areas,
                title=final_title,
                description=product_desc,
                tags=final_tags,
            )

            product_id = product["id"]
            print(f"  Product created. ID: {product_id}")

            # Printify's create endpoint silently drops tags —
            # update them via PUT immediately after creation.
            if final_tags:
                client.update_product(product_id, tags=final_tags[:13])
                print(f"  Tags set: {len(final_tags[:13])}/13")

            # Fetch mockup images generated by Printify
            mockup_urls = []
            try:
                images = product.get("images", [])
                mockup_urls = [
                    img["src"] for img in images
                    if img.get("src")
                ][:4]
                if mockup_urls:
                    print(f"  Mockups: {len(mockup_urls)} images available")
            except Exception:
                pass

            result = {
                "product_type": pt,
                "product_id": product_id,
                "title": final_title,
                "status": "created",
                "mockups": mockup_urls,
            }

            if collection:
                result["collection"] = collection
            if ab_label:
                result["ab_variant"] = ab_label

            if resolution_warning:
                result["resolution_warning"] = {
                    "quality": resolution_warning["quality"],
                    "coverage_pct": resolution_warning["coverage_pct"],
                    "message": resolution_warning["message"],
                    "recommended_width": resolution_warning["recommended_width"],
                    "recommended_height": resolution_warning["recommended_height"],
                }

            if seo_meta:
                result["seo"] = seo_meta.as_dict()

            # Step 7: Publish to Etsy
            if auto_publish:
                print(f"  Publishing to Etsy...")
                client.publish_product(product_id)
                result["status"] = "publishing"
                print(f"  Product is being published to Etsy!")

            results.append(result)

    return results


def _generate_ab_titles(
    base_title: str,
    hint: str,
    count: int,
    image_path: str | None = None,
    image_bytes: bytes | None = None,
) -> list[str]:
    """Generate multiple title variants for A/B testing.

    Uses Claude when available; falls back to simple heuristic permutations.
    """
    import os
    key = os.getenv("ANTHROPIC_API_KEY", "")

    if key:
        try:
            return _ab_titles_via_claude(key, base_title, hint, count)
        except Exception as exc:
            print(f"  [ab] Claude title generation failed: {exc}")

    return _ab_titles_heuristic(base_title, count)


def _ab_titles_via_claude(
    api_key: str, base_title: str, hint: str, count: int
) -> list[str]:
    """Use Claude to generate diverse Etsy title variants."""
    from anthropic import Anthropic
    import json

    client = Anthropic(api_key=api_key)
    resp = client.messages.create(
        model="claude-sonnet-4-20250514",
        max_tokens=512,
        messages=[{
            "role": "user",
            "content": (
                f"Generate {count} different Etsy listing title variants for "
                f"this product. Base title: \"{base_title}\". "
                f"{'Hint: ' + hint + '. ' if hint else ''}"
                f"Each title should be <=140 chars, keyword-rich, and take a "
                f"different angle (benefit-led, identity-led, gift-led, "
                f"feature-led, etc.). Return a JSON array of strings only."
            ),
        }],
    )
    text = resp.content[0].text.strip()
    # Strip code fences
    import re
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    titles = json.loads(text)
    return [str(t).strip() for t in titles[:count]]


def _ab_titles_heuristic(base_title: str, count: int) -> list[str]:
    """Generate simple title permutations without an LLM."""
    suffixes = [
        "",
        " — Perfect Gift Idea",
        " — Unique Handmade Design",
        " — Trending Custom Print",
        " — Best Seller Gift",
    ]
    variants = []
    for i in range(min(count, len(suffixes))):
        title = base_title.rstrip()
        if suffixes[i]:
            # Replace existing suffix if present
            for s in suffixes:
                if s and title.endswith(s):
                    title = title[: -len(s)]
                    break
            title = title + suffixes[i]
        if len(title) > 140:
            title = title[:139].rstrip() + "…"
        variants.append(title)
    return variants
