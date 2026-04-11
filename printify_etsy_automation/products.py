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

PRODUCTS: dict[str, ProductBlueprint] = {
    "tshirt": ProductBlueprint(
        name="Unisex Jersey Short Sleeve Tee (Bella+Canvas 3001)",
        blueprint_id=6,
        print_provider_id=99,  # Monster Digital
        description="Soft, comfortable unisex tee with a custom design.",
        print_area_key="front",
    ),
    "phone_case": ProductBlueprint(
        name="Tough Phone Cases",
        blueprint_id=233,
        print_provider_id=80,  # Case Station
        description="Durable phone case featuring a custom design.",
        print_area_key="front",
    ),
    "mug": ProductBlueprint(
        name="White Glossy Mug (11oz)",
        blueprint_id=68,
        print_provider_id=16,  # DrinkStuff
        description="Classic white ceramic mug with a custom design.",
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


def build_print_areas(
    image_id: str,
    print_area_key: str = "front",
    variant_ids: list[int] | None = None,
) -> list[dict]:
    """Build the print_areas payload for a product creation request."""
    area = {
        "variant_ids": variant_ids or [],
        "placeholders": [
            {
                "position": print_area_key,
                "images": [
                    {
                        "id": image_id,
                        "x": 0.5,
                        "y": 0.5,
                        "scale": 1,
                        "angle": 0,
                    }
                ],
            }
        ],
    }
    return [area]
