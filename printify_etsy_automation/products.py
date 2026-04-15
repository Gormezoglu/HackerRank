"""Product blueprint definitions for Printify.

Each product type defines:
- blueprint_id: Printify catalog blueprint
- print_provider_id: The print provider to use
- variant_builder: Function to build variant list from provider's available variants
- print_area_builder: Function to build print areas with the uploaded image

These IDs come from the Printify catalog. The defaults below use popular,
well-reviewed providers. You can discover others via the CLI:
    python -m printify_etsy_automation.cli list-blueprints
    python -m printify_etsy_automation.cli list-providers --blueprint-id 6
"""

from dataclasses import dataclass, field

from .config import DEFAULT_PRICE


@dataclass
class ProductBlueprint:
    name: str
    blueprint_id: int
    print_provider_id: int
    description: str
    # Placeholder IDs for the front print area (Printify standard)
    print_area_key: str = "front"
    # Default variant IDs — these are populated at runtime from the API
    # but we keep sensible static defaults for offline/fast mode
    default_variant_ids: list[int] = field(default_factory=list)
    default_price: int = DEFAULT_PRICE


# ── Pre-configured product types ─────────────────────────────────────
# NOTE: blueprint_id and print_provider_id reflect typical Printify catalog
# entries at time of writing. Printify updates its catalog regularly, so verify
# against the live catalog before relying on these in production:
#     python -m printify_etsy_automation.cli list-blueprints --search hoodie
#     python -m printify_etsy_automation.cli list-providers --blueprint-id 77

PRODUCTS: dict[str, ProductBlueprint] = {
    "tshirt": ProductBlueprint(
        name="Unisex Jersey Short Sleeve Tee (Bella+Canvas 3001)",
        blueprint_id=6,
        print_provider_id=99,  # Monster Digital
        description="Soft, comfortable unisex tee with a custom design.",
        print_area_key="front",
    ),
    "hoodie": ProductBlueprint(
        name="Unisex Heavy Blend Hoodie (Gildan 18500)",
        blueprint_id=77,
        print_provider_id=29,  # Monster Digital
        description="Cozy unisex pullover hoodie with a custom print.",
        print_area_key="front",
    ),
    "sweatshirt": ProductBlueprint(
        name="Unisex Heavy Blend Crewneck Sweatshirt (Gildan 18000)",
        blueprint_id=49,
        print_provider_id=29,
        description="Classic crewneck sweatshirt with a custom print.",
        print_area_key="front",
    ),
    "phone_case": ProductBlueprint(
        name="Tough Phone Cases",
        blueprint_id=269,
        print_provider_id=1,  # SPOKE Custom Products
        description="Durable phone case featuring a custom design.",
        print_area_key="front",
    ),
    "mug": ProductBlueprint(
        name="Mug 11oz",
        blueprint_id=68,
        print_provider_id=16,  # DrinkStuff
        description="Classic white ceramic mug with a custom design.",
        print_area_key="front",
    ),
    "tote": ProductBlueprint(
        name="Organic Canvas Tote Bag",
        blueprint_id=609,
        print_provider_id=74,  # Ink Blot
        description="Reusable organic canvas tote bag with a custom design.",
        print_area_key="front",
    ),
    "poster": ProductBlueprint(
        name="Matte Vertical Posters",
        blueprint_id=282,
        print_provider_id=2,  # Sensaria
        description="High-quality matte poster, perfect for wall art.",
        print_area_key="front",
    ),
    "canvas": ProductBlueprint(
        name="Matte Canvas, Stretched, 0.75\" (Multi-Size)",
        blueprint_id=937,
        print_provider_id=99,  # Printify Choice
        description="Gallery-wrapped canvas print, ready to hang.",
        print_area_key="front",
    ),
    "sticker": ProductBlueprint(
        name="Kiss-Cut Stickers",
        blueprint_id=400,
        print_provider_id=99,  # Printify Choice
        description="Durable vinyl kiss-cut sticker with a custom design.",
        print_area_key="front",
    ),
}


def list_product_types() -> list[dict]:
    return [
        {
            "key": key,
            "name": bp.name,
            "blueprint_id": bp.blueprint_id,
            "print_provider_id": bp.print_provider_id,
        }
        for key, bp in PRODUCTS.items()
    ]


def build_variants(
    variant_data: list[dict], price_cents: int = DEFAULT_PRICE
) -> list[dict]:
    """Build the variants payload from Printify's variant list.

    Enables all variants with the given price and marks them as published.
    """
    variants = []
    for v in variant_data:
        variants.append(
            {
                "id": v["id"],
                "price": price_cents,
                "is_enabled": True,
            }
        )
    return variants


def extract_placeholder_size(
    raw_variants: list[dict], position: str = "front"
) -> tuple[int, int] | None:
    """Extract (width, height) in pixels for a print area position.

    Reads placeholder dimensions from the first variant that has the
    requested position. Returns None if not found.
    """
    for v in raw_variants:
        for ph in v.get("placeholders", []):
            if ph.get("position") == position:
                return ph["width"], ph["height"]
    return None


def compute_scale(
    image_width: int,
    image_height: int,
    placeholder_width: int,
    placeholder_height: int,
    fit: str = "contain",
) -> float:
    """Compute the Printify scale value for image placement.

    Printify's `scale` = image_display_width / placeholder_width.
    With scale=1, the image fills the placeholder width exactly.

    Args:
        image_width: Uploaded image width in pixels.
        image_height: Uploaded image height in pixels.
        placeholder_width: Print area width in pixels.
        placeholder_height: Print area height in pixels.
        fit: Sizing strategy:
            - "contain": Fit entire image inside the area (no crop).
            - "cover": Fill entire area (may crop one axis).
            - "fill_width": Match placeholder width exactly (default Printify behavior).

    Returns:
        Scale value for Printify's image placement.
    """
    # Aspect ratios
    img_ratio = image_width / image_height
    area_ratio = placeholder_width / placeholder_height

    if fit == "contain":
        if img_ratio > area_ratio:
            # Image is wider than area → fit to width
            return 1.0
        else:
            # Image is taller than area → fit to height
            return (placeholder_height / placeholder_width) * img_ratio
    elif fit == "cover":
        if img_ratio > area_ratio:
            # Image is wider → match height, crop sides
            return (placeholder_height / placeholder_width) * img_ratio
        else:
            # Image is taller → match width, crop top/bottom
            return 1.0
    else:  # fill_width
        return 1.0


def check_resolution(
    image_width: int,
    image_height: int,
    placeholder_width: int,
    placeholder_height: int,
) -> dict:
    """Check if the image resolution is sufficient for the print area.

    Returns a dict with:
        quality: "good", "acceptable", or "low"
        coverage_pct: how much of the print area the image covers (%)
        message: human-readable warning (empty if quality is good)
        recommended_width: ideal width in pixels
        recommended_height: ideal height in pixels
    """
    # Coverage = what % of the print area pixels the image can fill
    # without upscaling (comparing area, not just one axis)
    w_ratio = image_width / placeholder_width
    h_ratio = image_height / placeholder_height
    coverage = min(w_ratio, h_ratio)
    coverage_pct = round(coverage * 100, 1)

    recommended_width = placeholder_width
    recommended_height = placeholder_height

    if coverage >= 0.9:
        return {
            "quality": "good",
            "coverage_pct": coverage_pct,
            "message": "",
            "recommended_width": recommended_width,
            "recommended_height": recommended_height,
        }
    elif coverage >= 0.5:
        return {
            "quality": "acceptable",
            "coverage_pct": coverage_pct,
            "message": (
                f"Image resolution is slightly low ({image_width}x{image_height}px, "
                f"{coverage_pct}% of print area). "
                f"Recommended: at least {recommended_width}x{recommended_height}px. "
                f"Print may appear slightly soft."
            ),
            "recommended_width": recommended_width,
            "recommended_height": recommended_height,
        }
    else:
        return {
            "quality": "low",
            "coverage_pct": coverage_pct,
            "message": (
                f"WARNING: Image resolution is too low ({image_width}x{image_height}px, "
                f"only {coverage_pct}% of print area). "
                f"Recommended: at least {recommended_width}x{recommended_height}px. "
                f"Print will likely appear blurry/pixelated!"
            ),
            "recommended_width": recommended_width,
            "recommended_height": recommended_height,
        }


def build_print_areas(
    image_id: str,
    print_area_key: str = "front",
    variant_ids: list[int] | None = None,
    scale: float = 1.0,
    x: float = 0.5,
    y: float = 0.5,
    angle: float = 0,
) -> list[dict]:
    """Build the print_areas payload for a product creation request.

    Positioning uses a normalized 0.0-1.0 coordinate system:
        x, y: Center point of the image (0.5, 0.5 = centered).
        scale: image_display_width / placeholder_width (1.0 = fill width).
        angle: Rotation in degrees.
    """
    area = {
        "variant_ids": variant_ids or [],
        "placeholders": [
            {
                "position": print_area_key,
                "images": [
                    {
                        "id": image_id,
                        "x": x,
                        "y": y,
                        "scale": scale,
                        "angle": angle,
                    }
                ],
            }
        ],
    }
    return [area]
