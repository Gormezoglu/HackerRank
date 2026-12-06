"""High-level publish workflow: image → product → Etsy."""

import io
import uuid
from datetime import datetime, timezone
from pathlib import Path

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
from .seo import generate_seo_per_product, ETSY_MAX_TAGS
from . import registry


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
    created_at: str | None = None,
    registry_path: str | None = None,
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
        collection: Collection name, stored in the local tracking registry.
        ab_titles: Number of A/B title variants per product type.
        created_at: Timestamp stored in the tracking registry (ISO 8601);
            defaults to the current UTC time when the function is called.
        registry_path: Tracking registry file (defaults to
            ``config.TRACKING_REGISTRY_PATH``).

    Returns:
        List of result dicts, one per product (per A/B variant). Each has
        ``product_type`` and ``status``: "created" / "publishing" on
        success, or "error" with ``message``, the failed ``step``
        ("variants", "prepare", "create", "tags" or "publish") and ``product_id`` if
        the product had already been created (a "tags" / "publish" failure
        also carries the ``tags`` that were meant to be set, so the product
        can be finished later with ``finish_product``). A failure on one product
        never discards the results of the others. Only problems that occur
        before anything is created (bad arguments, image upload) raise.
    """
    if created_at is None:
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Remember the original file name before preprocessing renames it.
    if image_path:
        source_image = Path(image_path).name
    elif image_bytes:
        source_image = image_bytes[1]
    else:
        source_image = ""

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

    # Optional: auto-generate SEO metadata from the image. The design is
    # analysed once; every product type gets its own title/tags so a
    # listing never carries the keywords of the other product types.
    seo_by_type: dict = {}
    if use_seo and (not title or not description or not tags):
        print("  Generating SEO metadata...")
        seo_by_type = generate_seo_per_product(
            image_path=image_path,
            image_bytes=raw_bytes,
            hint=seo_hint,
            product_types=product_types,
            filename=source_image,
        )
        sources = sorted({m.source for m in seo_by_type.values()})
        print(f"  SEO source: {', '.join(sources)}")

    # A/B title variants are generated per base title (see the loop below);
    # product types that share a base title share one generation.
    ab_titles_by_base: dict[str, list[str]] = {}

    results = []

    for pt in product_types:
        blueprint = PRODUCTS[pt]
        seo_meta = seo_by_type.get(pt)
        # Explicit title/description/tags always win over generated ones.
        seo_title = seo_meta.title if seo_meta else ""
        seo_description = seo_meta.description if seo_meta else ""
        seo_tags = seo_meta.tags if seo_meta else None
        product_title = title or seo_title or f"{blueprint.name} - Custom Design"
        product_price = price_cents or blueprint.default_price

        # A/B title variants: alternative titles for split testing
        ab_title_variants: list[str] = []
        if ab_titles >= 2 and use_seo:
            ab_base = title or seo_title
            if ab_base not in ab_titles_by_base:
                ab_titles_by_base[ab_base] = _generate_ab_titles(
                    base_title=ab_base,
                    hint=seo_hint,
                    count=ab_titles,
                    image_path=image_path,
                    image_bytes=raw_bytes,
                )
                if ab_titles_by_base[ab_base]:
                    print(
                        f"  A/B title variants: {ab_titles_by_base[ab_base]}"
                    )
            ab_title_variants = ab_titles_by_base[ab_base]

        # Build a rich description: user/SEO text on top, then product details
        base_desc = description or seo_description or blueprint.description
        if blueprint.rich_details_html:
            product_desc = f"<p>{base_desc}</p>\n{blueprint.rich_details_html}"
        else:
            product_desc = base_desc

        # Merge SEO/user tags with product defaults to always fill 13 slots.
        # Priority: user/SEO tags first, then product-specific defaults.
        product_tags = _merge_tags(tags or seo_tags, blueprint.default_tags)

        print(f"\n  Creating product: {blueprint.name}")

        # Step 2: Fetch available variants from the API
        try:
            variant_data = client.get_variants(
                blueprint.blueprint_id, blueprint.print_provider_id
            )
            raw_variants = variant_data.get("variants", [])
        except Exception as exc:  # noqa: BLE001 - one product must not sink the rest
            print(f"  [error] Fetching variants failed: {exc}")
            results.append(
                {
                    "product_type": pt,
                    "status": "error",
                    "step": "variants",
                    "message": f"Fetching variants failed: {exc}",
                }
            )
            continue
        if not raw_variants:
            results.append(
                {
                    "product_type": pt,
                    "status": "error",
                    "step": "variants",
                    "message": "No variants available for this blueprint/provider.",
                }
            )
            continue

        try:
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
        except Exception as exc:  # noqa: BLE001
            print(f"  [error] Preparing product failed: {exc}")
            results.append(
                {
                    "product_type": pt,
                    "status": "error",
                    "step": "prepare",
                    "message": f"Preparing product failed: {exc}",
                }
            )
            continue

        # Determine which titles to create (1 normally, N for A/B testing)
        titles_to_create: list[tuple[str, str]] = [(product_title, "")]
        if ab_title_variants:
            labels = "ABCDE"
            titles_to_create = [
                (variant_title, labels[i] if i < len(labels) else str(i + 1))
                for i, variant_title in enumerate(ab_title_variants)
            ]

        # All A/B variants of this design + product type share one id.
        ab_experiment = uuid.uuid4().hex if ab_title_variants else ""

        for variant_title, ab_label in titles_to_create:
            # The A/B label is tracked in the registry and the result dict,
            # never in the buyer-visible title or tags.
            final_title = variant_title
            final_tags = list(product_tags)
            if ab_label:
                print(f"  A/B variant [{ab_label}]: {final_title}")

            result = {
                "product_type": pt,
                "title": final_title,
                "status": "error",
            }
            if collection:
                result["collection"] = collection
            if ab_label:
                result["ab_variant"] = ab_label
                result["ab_experiment"] = ab_experiment

            # Step 6: Create the product
            try:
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
            except Exception as exc:  # noqa: BLE001
                print(f"  [error] Creating product failed: {exc}")
                result["step"] = "create"
                result["message"] = f"Creating product failed: {exc}"
                results.append(result)
                continue

            result["product_id"] = product_id
            result["status"] = "created"
            print(f"  Product created. ID: {product_id}")

            # Record tracking data locally as soon as the product exists.
            try:
                registry.record_product(
                    product_id,
                    collection=collection,
                    ab_experiment=ab_experiment if ab_label else "",
                    ab_label=ab_label,
                    product_type=pt,
                    source_image=source_image,
                    created_at=created_at,
                    path=registry_path,
                )
            except Exception as exc:  # noqa: BLE001 - never lose the result
                print(f"  [warning] Tracking registry not updated: {exc}")
                result["tracking_warning"] = (
                    f"Tracking registry not updated: {exc}"
                )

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
            result["mockups"] = mockup_urls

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

            # Tag update + publish. On failure the result records the step
            # and the tags, so finish_product() can complete it later.
            outcome = _tag_and_publish(
                client, product_id, final_tags, auto_publish,
                failure_prefix="Product was created but ",
            )
            result.update(outcome)
            if outcome["status"] == "error":
                result["tags"] = list(final_tags)

            results.append(result)

    return results


def _tag_and_publish(
    client,
    product_id: str,
    tags: list[str] | None,
    auto_publish: bool,
    set_tags: bool = True,
    failure_prefix: str = "",
) -> dict:
    """Run the steps that follow product creation: tag update, then publish.

    Returns ``{"status": "created"}`` (draft) or ``{"status": "publishing"}``
    on success, or ``{"status": "error", "step": "tags" | "publish",
    "message": ...}``. A failed tag update never publishes.
    """
    # Printify's create endpoint silently drops tags —
    # update them via PUT after creation.
    if set_tags and tags:
        try:
            client.update_product(product_id, tags=tags)
        except Exception as exc:  # noqa: BLE001
            print(f"  [error] Setting tags failed: {exc}")
            return {
                "status": "error",
                "step": "tags",
                "message": (
                    f"{failure_prefix}setting tags failed "
                    f"(not published): {exc}"
                ),
            }
        print(f"  Tags set: {len(tags)}/{ETSY_MAX_TAGS}")

    # Publish to Etsy
    if auto_publish:
        print(f"  Publishing to Etsy...")
        try:
            client.publish_product(product_id)
        except Exception as exc:  # noqa: BLE001
            print(f"  [error] Publishing failed: {exc}")
            return {
                "status": "error",
                "step": "publish",
                "message": f"{failure_prefix}publishing failed: {exc}",
            }
        print(f"  Product is being published to Etsy!")
        return {"status": "publishing"}

    return {"status": "created"}


def finish_product(
    product_id: str,
    step: str,
    tags: list[str] | None = None,
    auto_publish: bool = False,
    api_token: str = "",
    shop_id: str = "",
) -> dict:
    """Finish an existing product whose tag update or publish step failed.

    Never creates a product. ``step`` is the step that failed earlier:

    * ``"tags"``: set ``tags``, then publish only if ``auto_publish``.
    * ``"publish"``: publish only if ``auto_publish`` (tags are already
      set, so without it nothing is called and the product is a draft).

    Returns a dict with ``product_id`` and ``status``: "created" (draft,
    tags set) or "publishing" on success, or "error" with the ``step``
    that failed this time and a ``message``.
    """
    result: dict = {"product_id": product_id}
    if step not in ("tags", "publish"):
        result.update(
            status="error", step=step,
            message=f"Cannot finish a product that failed at step {step!r}.",
        )
        return result
    if step == "tags" and not tags:
        result.update(
            status="error", step="tags",
            message="Cannot set tags: no tags were stored for this product.",
        )
        return result

    if step == "publish" and not auto_publish:
        # Nothing left to do: tags are set and no publish was asked for.
        result["status"] = "created"
        return result

    client = PrintifyClient(api_token=api_token, shop_id=shop_id)
    outcome = _tag_and_publish(
        client, product_id, tags, auto_publish, set_tags=(step == "tags"),
    )
    if outcome["status"] == "error":
        # Same wording as publish_design, minus "Product was created but".
        outcome["message"] = outcome["message"][:1].upper() + outcome["message"][1:]
    result.update(outcome)
    return result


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
