"""Printify API client for image upload, product creation, and publishing."""

import base64
import time
from pathlib import Path

import requests

from .config import (
    PRINTIFY_API_TOKEN,
    PRINTIFY_BASE_URL,
    PRINTIFY_BASE_URL_V2,
    PRINTIFY_SHOP_ID,
)

# Shipping methods of the v2 catalog shipping endpoint.
SHIPPING_METHODS = ("standard", "economy", "priority", "express")
READ_TIMEOUT = 30  # seconds, for the read-only audit calls


class PrintifyClient:
    def __init__(self, api_token: str = "", shop_id: str = ""):
        self.api_token = api_token or PRINTIFY_API_TOKEN
        self.shop_id = shop_id or PRINTIFY_SHOP_ID
        self.base_url = PRINTIFY_BASE_URL
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {self.api_token}",
                "Content-Type": "application/json",
                "User-Agent": "PrintifyEtsyAutomation/1.0",
            }
        )

    def _check_config(self):
        if not self.api_token:
            raise ValueError(
                "PRINTIFY_API_TOKEN is not set. "
                "Add it to your .env file or pass it directly."
            )

    def _request(
        self, method: str, endpoint: str, *, base_url: str = "", **kwargs
    ) -> dict:
        self._check_config()
        url = f"{base_url or self.base_url}{endpoint}"
        resp = self.session.request(method, url, **kwargs)
        if not resp.ok:
            raise RuntimeError(
                f"Printify API error {resp.status_code}: {resp.text}"
            )
        if resp.status_code == 204:
            return {}
        return resp.json()

    # ── Shop ──────────────────────────────────────────────────────────

    def get_shops(self) -> list[dict]:
        return self._request("GET", "/shops.json")

    def resolve_shop_id(self) -> str:
        if self.shop_id:
            return self.shop_id
        shops = self.get_shops()
        if not shops:
            raise RuntimeError("No shops found on your Printify account.")
        self.shop_id = str(shops[0]["id"])
        return self.shop_id

    # ── Image Upload ──────────────────────────────────────────────────

    def upload_image_from_file(self, file_path: str) -> dict:
        """Upload a local PNG/JPG file to Printify. Returns image dict with 'id'."""
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Image file not found: {file_path}")

        with open(path, "rb") as f:
            image_data = base64.b64encode(f.read()).decode("utf-8")

        return self._request(
            "POST",
            "/uploads/images.json",
            json={
                "file_name": path.name,
                "contents": image_data,
            },
        )

    def upload_image_from_bytes(self, image_bytes: bytes, filename: str) -> dict:
        """Upload image bytes to Printify. Returns image dict with 'id'."""
        image_data = base64.b64encode(image_bytes).decode("utf-8")
        return self._request(
            "POST",
            "/uploads/images.json",
            json={
                "file_name": filename,
                "contents": image_data,
            },
        )

    def upload_image_from_url(self, image_url: str, filename: str) -> dict:
        """Upload an image from URL to Printify."""
        return self._request(
            "POST",
            "/uploads/images.json",
            json={
                "file_name": filename,
                "url": image_url,
            },
        )

    # ── Product ───────────────────────────────────────────────────────

    def create_product(
        self,
        blueprint_id: int,
        print_provider_id: int,
        variants: list[dict],
        print_areas: list[dict],
        title: str,
        description: str,
        tags: list[str] | None = None,
    ) -> dict:
        """Create a product in the Printify shop."""
        shop_id = self.resolve_shop_id()
        payload = {
            "title": title,
            "description": description,
            "blueprint_id": blueprint_id,
            "print_provider_id": print_provider_id,
            "variants": variants,
            "print_areas": print_areas,
        }
        if tags:
            payload["tags"] = tags[:13]  # Etsy allows max 13 tags
        payload["is_economy_shipping_enabled"] = True
        return self._request(
            "POST", f"/shops/{shop_id}/products.json", json=payload
        )

    def publish_product(self, product_id: str) -> dict:
        """Publish product to the connected sales channel (Etsy)."""
        shop_id = self.resolve_shop_id()

        # First, set publish details
        self._request(
            "POST",
            f"/shops/{shop_id}/products/{product_id}/publish.json",
            json={
                "title": True,
                "description": True,
                "images": True,
                "variants": True,
                "tags": True,
                "keyFeatures": True,
                "shipping_template": True,
            },
        )
        return {"status": "publishing", "product_id": product_id}

    def get_product(self, product_id: str) -> dict:
        shop_id = self.resolve_shop_id()
        return self._request(
            "GET", f"/shops/{shop_id}/products/{product_id}.json"
        )

    def get_product_images(self, product_id: str) -> list[dict]:
        """Fetch mockup images for a product (generated by Printify)."""
        product = self.get_product(product_id)
        return product.get("images", [])

    def list_products(
        self, page: int = 1, limit: int = 100
    ) -> dict:
        """List products in the shop. Returns {current_page, data: [...]}."""
        shop_id = self.resolve_shop_id()
        return self._request(
            "GET",
            f"/shops/{shop_id}/products.json",
            params={"page": page, "limit": limit},
        )

    def list_all_products(self, limit: int = 50) -> list[dict]:
        """Every product in the shop, following last_page."""
        shop_id = self.resolve_shop_id()
        products: list[dict] = []
        page = 1
        while True:
            result = self._request(
                "GET",
                f"/shops/{shop_id}/products.json",
                params={"page": page, "limit": limit},
                timeout=READ_TIMEOUT,
            )
            data = result.get("data", [])
            products.extend(data)
            try:
                last_page = int(result.get("last_page") or page)
            except (TypeError, ValueError):
                last_page = page
            if not data or page >= last_page:
                return products
            page += 1

    def update_product(self, product_id: str, **fields) -> dict:
        """Update a product's fields (title, description, tags, variants, etc.)."""
        shop_id = self.resolve_shop_id()
        return self._request(
            "PUT",
            f"/shops/{shop_id}/products/{product_id}.json",
            json=fields,
        )

    def delete_product(self, product_id: str) -> dict:
        """Delete a product from the shop."""
        shop_id = self.resolve_shop_id()
        return self._request(
            "DELETE", f"/shops/{shop_id}/products/{product_id}.json"
        )

    # ── Orders ───────────────────────────────────────────────────────

    def get_orders(self, page: int = 1, limit: int = 25) -> dict:
        """List orders. Returns {current_page, data: [...]}."""
        shop_id = self.resolve_shop_id()
        return self._request(
            "GET",
            f"/shops/{shop_id}/orders.json",
            params={"page": page, "limit": limit},
        )

    def get_order(self, order_id: str) -> dict:
        shop_id = self.resolve_shop_id()
        return self._request(
            "GET", f"/shops/{shop_id}/orders/{order_id}.json"
        )

    # ── Catalog helpers ───────────────────────────────────────────────

    def get_blueprints(self) -> list[dict]:
        return self._request("GET", "/catalog/blueprints.json")

    def get_print_providers(self, blueprint_id: int) -> list[dict]:
        return self._request(
            "GET", f"/catalog/blueprints/{blueprint_id}/print_providers.json"
        )

    def get_variants(self, blueprint_id: int, print_provider_id: int) -> dict:
        return self._request(
            "GET",
            f"/catalog/blueprints/{blueprint_id}/print_providers/{print_provider_id}/variants.json",
        )

    def get_shipping_costs(
        self, blueprint_id: int, print_provider_id: int, method: str = "standard"
    ) -> list[dict]:
        """Per-variant, per-country shipping costs for one shipping method.

        Read-only v2 catalog call. Returns the "data" rows (each with
        attributes.country.code, attributes.shippingCost.firstItem /
        additionalItems); an empty list when the provider does not offer
        the method.
        """
        if method not in SHIPPING_METHODS:
            raise ValueError(
                f"Unknown shipping method {method!r}; "
                f"expected one of {', '.join(SHIPPING_METHODS)}."
            )
        result = self._request(
            "GET",
            f"/catalog/blueprints/{blueprint_id}/print_providers/"
            f"{print_provider_id}/shipping/{method}.json",
            base_url=PRINTIFY_BASE_URL_V2,
            timeout=READ_TIMEOUT,
        )
        data = result.get("data") if isinstance(result, dict) else None
        return data or []
