"""FastAPI web application with drag-and-drop image upload."""

import uvicorn
from fastapi import FastAPI, File, Form, UploadFile, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pathlib import Path

from .config import PRINTIFY_API_TOKEN, PRINTIFY_SHOP_ID, DEFAULT_PRICE
from .products import PRODUCTS, list_product_types
from .publisher import publish_design

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="Printify → Etsy Publisher",
    description="Upload a design and publish products to Etsy via Printify",
)

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "product_types": list_product_types(),
            "has_token": bool(PRINTIFY_API_TOKEN),
            "default_price": DEFAULT_PRICE / 100,
        },
    )


@app.post("/publish")
async def publish(
    image: UploadFile = File(...),
    product_types: str = Form("tshirt"),
    title: str = Form(""),
    description: str = Form(""),
    tags: str = Form(""),
    price: float = Form(0),
    auto_publish: bool = Form(True),
    use_seo: bool = Form(False),
    seo_hint: str = Form(""),
    colors: str = Form(""),
    sizes: str = Form(""),
    size_upcharge: bool = Form(True),
    remove_bg: bool = Form(False),
    auto_crop: bool = Form(False),
    collection: str = Form(""),
    ab_titles: int = Form(0),
):
    """Handle the publish form submission."""
    # Validate file type
    if not image.content_type or not image.content_type.startswith("image/"):
        return JSONResponse(
            status_code=400,
            content={"error": "Please upload a valid image file (PNG or JPG)."},
        )

    # Read image bytes
    image_bytes = await image.read()
    filename = image.filename or "design.png"

    # Parse form values
    selected_products = [
        p.strip() for p in product_types.split(",") if p.strip()
    ]
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else None
    price_cents = int(price * 100) if price else 0
    color_list = [c.strip() for c in colors.split(",") if c.strip()] if colors else None
    size_list = [s.strip() for s in sizes.split(",") if s.strip()] if sizes else None

    try:
        results = publish_design(
            image_bytes=(image_bytes, filename),
            product_types=selected_products,
            title=title,
            description=description,
            tags=tag_list,
            price_cents=price_cents,
            auto_publish=auto_publish,
            use_seo=use_seo,
            seo_hint=seo_hint,
            colors=color_list,
            sizes=size_list,
            size_upcharges=None if size_upcharge else {},
            remove_bg=remove_bg,
            auto_crop=auto_crop,
            collection=collection,
            ab_titles=ab_titles,
        )
        # A partial result is reported honestly: every per-product result is
        # returned, and "success" is false as soon as one of them failed.
        failed = [
            r for r in results if r.get("status") not in ("created", "publishing")
        ]
        content = {"success": not failed, "results": results}
        if failed:
            content["error"] = (
                f"{len(failed)} of {len(results)} product(s) failed."
            )
        return JSONResponse(content=content)

    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except RuntimeError as e:
        return JSONResponse(status_code=502, content={"error": str(e)})


@app.get("/api/products")
async def api_product_types():
    return list_product_types()


@app.get("/api/shop-products")
async def api_shop_products(page: int = 1):
    """List products in the Printify shop."""
    from .printify_client import PrintifyClient
    client = PrintifyClient()
    return client.list_products(page=page)


@app.get("/api/orders")
async def api_orders(page: int = 1, limit: int = 25):
    """List recent orders."""
    from .printify_client import PrintifyClient
    client = PrintifyClient()
    return client.get_orders(page=page, limit=limit)


@app.put("/api/products/{product_id}")
async def api_update_product(product_id: str, request: Request):
    """Update a product's fields."""
    from .printify_client import PrintifyClient
    client = PrintifyClient()
    body = await request.json()
    return client.update_product(product_id, **body)


@app.get("/api/analytics")
async def api_analytics(days: int = 30):
    """Revenue analytics with breakdowns."""
    from .analytics import compute_analytics
    from .printify_client import PrintifyClient
    client = PrintifyClient()
    return compute_analytics(client, days=days)


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "has_token": bool(PRINTIFY_API_TOKEN),
        "has_shop_id": bool(PRINTIFY_SHOP_ID),
    }


def start():
    """Entry point for running the web server."""
    print("\n  🚀 Printify → Etsy Publisher")
    print("  Open http://localhost:8000 in your browser\n")
    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    start()
