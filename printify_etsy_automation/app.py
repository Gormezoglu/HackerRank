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
        )
        return JSONResponse(content={"success": True, "results": results})

    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except RuntimeError as e:
        return JSONResponse(status_code=502, content={"error": str(e)})


@app.get("/api/products")
async def api_product_types():
    return list_product_types()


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
