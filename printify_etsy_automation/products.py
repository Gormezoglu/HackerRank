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

import re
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
    # Rich HTML description appended after the SEO/user description
    rich_details_html: str = ""
    # Default tags when no SEO or user tags are provided
    default_tags: list[str] = field(default_factory=list)
    # Keyword to match for marking a variant as is_default (e.g. "M" for Medium)
    default_variant_keyword: str = ""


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
        default_variant_keyword="M",
        default_tags=[
            "graphic tee", "custom tshirt", "unisex shirt",
            "printed tee", "gift for him", "gift for her",
            "unique tshirt", "cotton shirt", "casual wear",
            "trendy tee", "custom design", "unique gift",
            "birthday gift",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>100% Airlume combed and ring-spun cotton (fiber content may vary for different colors)</li>"
            "<li>Fabric weight: 4.2 oz/yd² (142 g/m²)</li>"
            "<li>Pre-shrunk fabric</li>"
            "<li>Side-seamed construction</li>"
            "<li>Shoulder-to-shoulder taping</li>"
            "</ul>"
            "<h3>Size Guide</h3>"
            "<ul>"
            "<li>S: Width 18\", Length 28\"</li>"
            "<li>M: Width 20\", Length 29\"</li>"
            "<li>L: Width 22\", Length 30\"</li>"
            "<li>XL: Width 24\", Length 31\"</li>"
            "<li>2XL: Width 26\", Length 32\"</li>"
            "<li>3XL: Width 28\", Length 33\"</li>"
            "</ul>"
            "<h3>Care Instructions</h3>"
            "<ul>"
            "<li>Machine wash cold, inside out</li>"
            "<li>Tumble dry low</li>"
            "<li>Do not iron directly on the design</li>"
            "<li>Do not bleach</li>"
            "</ul>"
        ),
    ),
    "hoodie": ProductBlueprint(
        name="Unisex Heavy Blend Hoodie (Gildan 18500)",
        blueprint_id=77,
        print_provider_id=29,  # Monster Digital
        description="Cozy unisex pullover hoodie with a custom print.",
        print_area_key="front",
        default_variant_keyword="M",
        default_tags=[
            "graphic hoodie", "custom hoodie", "pullover hoodie",
            "cozy hoodie", "unisex hoodie", "printed hoodie",
            "gift idea", "winter wear", "streetwear",
            "warm hoodie", "custom design", "unique gift",
            "birthday gift",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>50% cotton, 50% polyester (fiber content may vary for different colors)</li>"
            "<li>Fabric weight: 8.0 oz/yd² (271 g/m²)</li>"
            "<li>Medium-heavy fabric</li>"
            "<li>Classic fit with front pouch pocket</li>"
            "<li>Matching drawcord</li>"
            "<li>Double-lined hood with color-matched drawcord</li>"
            "<li>1x1 athletic rib-knit cuffs and waistband with spandex</li>"
            "<li>Double-needle stitching throughout</li>"
            "</ul>"
            "<h3>Size Guide</h3>"
            "<ul>"
            "<li>S: Width 20\", Length 27\"</li>"
            "<li>M: Width 22\", Length 28\"</li>"
            "<li>L: Width 24\", Length 29\"</li>"
            "<li>XL: Width 26\", Length 30\"</li>"
            "<li>2XL: Width 28\", Length 31\"</li>"
            "</ul>"
            "<h3>Care Instructions</h3>"
            "<ul>"
            "<li>Machine wash cold, inside out</li>"
            "<li>Tumble dry low</li>"
            "<li>Do not iron directly on the design</li>"
            "<li>Do not bleach</li>"
            "</ul>"
        ),
    ),
    "sweatshirt": ProductBlueprint(
        name="Unisex Heavy Blend Crewneck Sweatshirt (Gildan 18000)",
        blueprint_id=49,
        print_provider_id=29,
        description="Classic crewneck sweatshirt with a custom print.",
        print_area_key="front",
        default_variant_keyword="M",
        default_tags=[
            "graphic sweatshirt", "custom crewneck", "cozy sweater",
            "unisex sweatshirt", "printed sweatshirt", "crew neck",
            "casual pullover", "gift idea", "layering piece",
            "fall fashion", "custom design", "unique gift",
            "birthday gift",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>50% cotton, 50% polyester (fiber content may vary for different colors)</li>"
            "<li>Fabric weight: 8.0 oz/yd² (271 g/m²)</li>"
            "<li>Medium-heavy fabric</li>"
            "<li>Classic fit</li>"
            "<li>1x1 athletic rib-knit collar, cuffs, and waistband with spandex</li>"
            "<li>Double-needle stitching at waistband and cuffs</li>"
            "<li>Tear-away label</li>"
            "</ul>"
            "<h3>Size Guide</h3>"
            "<ul>"
            "<li>S: Width 20\", Length 27\"</li>"
            "<li>M: Width 22\", Length 28\"</li>"
            "<li>L: Width 24\", Length 29\"</li>"
            "<li>XL: Width 26\", Length 30\"</li>"
            "<li>2XL: Width 28\", Length 31\"</li>"
            "</ul>"
            "<h3>Care Instructions</h3>"
            "<ul>"
            "<li>Machine wash cold, inside out</li>"
            "<li>Tumble dry low</li>"
            "<li>Do not iron directly on the design</li>"
            "<li>Do not bleach</li>"
            "</ul>"
        ),
    ),
    "phone_case": ProductBlueprint(
        name="Tough Phone Cases",
        blueprint_id=269,
        print_provider_id=1,  # SPOKE Custom Products
        description="Durable phone case featuring a custom design.",
        print_area_key="front",
        default_variant_keyword="iPhone 17 Pro Max",
        default_tags=[
            "phone case gift", "custom phone case", "iphone case",
            "samsung phone case", "tough phone case", "cute phone case",
            "protective case", "birthday gift", "unique phone case",
            "aesthetic case", "minimalist case", "gift for her",
            "gift for him",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>Dual-layer case: solid polycarbonate back + flexible TPU liner</li>"
            "<li>Impact-resistant — protects against drops and scratches</li>"
            "<li>Precisely aligned port openings for easy access</li>"
            "<li>Supports wireless charging</li>"
            "<li>Glossy finish with vibrant edge-to-edge print</li>"
            "<li>Available for the latest iPhone and Samsung Galaxy models</li>"
            "</ul>"
            "<h3>Care Instructions</h3>"
            "<ul>"
            "<li>Wipe clean with a damp cloth</li>"
            "<li>Avoid prolonged exposure to direct sunlight to preserve print quality</li>"
            "</ul>"
        ),
    ),
    "mug": ProductBlueprint(
        name="Mug 11oz",
        blueprint_id=68,
        print_provider_id=16,  # DrinkStuff
        description="Classic white ceramic mug with a custom design.",
        print_area_key="front",
        default_tags=[
            "custom mug", "coffee mug", "ceramic mug",
            "personalized mug", "gift mug", "tea cup",
            "office mug", "drinkware", "unique gift",
            "funny mug", "custom design", "birthday gift",
            "coworker gift",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>White ceramic body</li>"
            "<li>11 oz (0.33 l) capacity</li>"
            "<li>Rounded corners for comfortable grip</li>"
            "<li>C-handle</li>"
            "<li>Vibrant, full-color wrap-around print</li>"
            "<li>Lead and BPA free</li>"
            "</ul>"
            "<h3>Care Instructions</h3>"
            "<ul>"
            "<li>Dishwasher safe</li>"
            "<li>Microwave safe</li>"
            "</ul>"
        ),
    ),
    "tote": ProductBlueprint(
        name="Organic Canvas Tote Bag",
        blueprint_id=609,
        print_provider_id=74,  # Ink Blot
        description="Reusable organic canvas tote bag with a custom design.",
        print_area_key="front",
        default_tags=[
            "canvas tote", "tote bag", "reusable bag",
            "eco bag", "shopping bag", "custom tote",
            "organic tote", "gift bag", "shoulder bag",
            "market bag", "custom design", "unique gift",
            "everyday bag",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>100% certified organic cotton</li>"
            "<li>Fabric weight: 8 oz/yd² (272 g/m²)</li>"
            "<li>Dimensions: 16\" x 14.5\" x 5\"</li>"
            "<li>Max weight capacity: 30 lbs</li>"
            "<li>Reinforced self-fabric handles, 22\" length</li>"
            "<li>Open main compartment</li>"
            "<li>Vivid full-color print on one side</li>"
            "</ul>"
            "<h3>Care Instructions</h3>"
            "<ul>"
            "<li>Spot clean or hand wash cold</li>"
            "<li>Air dry</li>"
            "<li>Do not iron directly on the design</li>"
            "</ul>"
        ),
    ),
    "poster": ProductBlueprint(
        name="Matte Vertical Posters",
        blueprint_id=282,
        print_provider_id=2,  # Sensaria
        description="High-quality matte poster, perfect for wall art.",
        print_area_key="front",
        default_tags=[
            "wall art", "poster print", "art print",
            "home decor", "matte poster", "room decor",
            "custom poster", "wall decor", "gallery wall",
            "dorm decor", "custom design", "unique gift",
            "housewarming gift",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>Premium matte finish — no glare, rich color depth</li>"
            "<li>175 gsm fine art paper</li>"
            "<li>Giclée printing for museum-quality reproduction</li>"
            "<li>Vibrant, fade-resistant archival inks</li>"
            "<li>Available in multiple sizes (8x10 to 24x36)</li>"
            "<li>Ships rolled in a sturdy tube</li>"
            "</ul>"
            "<p><em>Frame not included.</em></p>"
        ),
    ),
    "canvas": ProductBlueprint(
        name="Matte Canvas, Stretched, 0.75\" (Multi-Size)",
        blueprint_id=937,
        print_provider_id=99,  # Printify Choice
        description="Gallery-wrapped canvas print, ready to hang.",
        print_area_key="front",
        default_tags=[
            "canvas print", "wall art", "gallery canvas",
            "stretched canvas", "home decor", "ready to hang",
            "custom canvas", "art print", "living room art",
            "office decor", "custom design", "unique gift",
            "housewarming gift",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>Matte canvas with a satin finish</li>"
            "<li>350 gsm poly-cotton blend canvas</li>"
            "<li>0.75\" (1.9 cm) deep stretcher bars</li>"
            "<li>Gallery-wrapped — edges are printed, no staples visible</li>"
            "<li>Ready to hang with built-in hanging hardware</li>"
            "<li>Fade-resistant archival inks</li>"
            "<li>Available in multiple sizes</li>"
            "</ul>"
            "<p><em>Arrives ready to hang — no additional framing needed.</em></p>"
        ),
    ),
    "sticker": ProductBlueprint(
        name="Kiss-Cut Stickers",
        blueprint_id=400,
        print_provider_id=99,  # Printify Choice
        description="Durable vinyl kiss-cut sticker with a custom design.",
        print_area_key="front",
        default_tags=[
            "vinyl sticker", "custom sticker", "laptop sticker",
            "kiss cut sticker", "water bottle sticker", "decal",
            "die cut sticker", "planner sticker", "unique sticker",
            "cute sticker", "custom design", "unique gift",
            "party favor",
        ],
        rich_details_html=(
            "<h3>Product Details</h3>"
            "<ul>"
            "<li>White glossy vinyl film</li>"
            "<li>Sticker thickness: 0.003\" (95 microns) with liner</li>"
            "<li>Kiss-cut to shape on a 0.25\" white border</li>"
            "<li>Waterproof and durable</li>"
            "<li>Removable without residue</li>"
            "<li>Vivid full-color print</li>"
            "<li>Available in multiple sizes (2\" to 6\")</li>"
            "</ul>"
            "<p>Perfect for laptops, water bottles, notebooks, phone cases, and more.</p>"
        ),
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


def _variant_matches(title: str, filters: list[str]) -> bool:
    """Check if a variant title matches any of the filter keywords."""
    title_lower = title.lower()
    for f in filters:
        if re.search(rf"\b{re.escape(f)}\b", title_lower, re.IGNORECASE):
            return True
    return False


# Size tiers for automatic upcharges.  Keys are matched as whole words
# against the variant title (case-insensitive).
DEFAULT_SIZE_UPCHARGES: dict[str, int] = {
    "2XL": 200,   # +$2.00
    "3XL": 400,   # +$4.00
    "4XL": 500,   # +$5.00
    "5XL": 600,   # +$6.00
}


def build_variants(
    variant_data: list[dict],
    price_cents: int = DEFAULT_PRICE,
    default_keyword: str = "",
    colors: list[str] | None = None,
    sizes: list[str] | None = None,
    size_upcharges: dict[str, int] | None = None,
) -> list[dict]:
    """Build the variants payload from Printify's variant list.

    Args:
        variant_data: Raw variant dicts from Printify's API.
        price_cents: Base price in cents for all variants.
        default_keyword: Word to match for ``is_default`` (e.g. "M").
        colors: If given, only enable variants whose title contains
            one of these color names. Others are disabled.
        sizes: If given, only enable variants whose title contains
            one of these size names. Others are disabled.
        size_upcharges: Dict mapping size keywords to extra cents,
            e.g. ``{"2XL": 200, "3XL": 400}``.  Defaults to
            ``DEFAULT_SIZE_UPCHARGES`` when *None*.
    """
    if size_upcharges is None:
        size_upcharges = DEFAULT_SIZE_UPCHARGES

    variants = []
    default_set = False
    for v in variant_data:
        title = v.get("title", "")

        # Determine whether this variant should be enabled
        enabled = True
        if colors and not _variant_matches(title, colors):
            enabled = False
        if sizes and not _variant_matches(title, sizes):
            enabled = False

        # Compute price with size upcharges
        variant_price = price_cents
        for size_key, upcharge in size_upcharges.items():
            if re.search(
                rf"\b{re.escape(size_key)}\b", title, re.IGNORECASE
            ):
                variant_price = price_cents + upcharge
                break

        entry: dict = {
            "id": v["id"],
            "price": variant_price,
            "is_enabled": enabled,
        }
        if default_keyword and not default_set and enabled:
            if re.search(
                rf"\b{re.escape(default_keyword)}\b", title, re.IGNORECASE
            ):
                entry["is_default"] = True
                default_set = True
        variants.append(entry)

    # If no variant matched the keyword, mark the first enabled one as default
    if not default_set:
        for entry in variants:
            if entry["is_enabled"]:
                entry["is_default"] = True
                break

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
