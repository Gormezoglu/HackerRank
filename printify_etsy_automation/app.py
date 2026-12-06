"""FastAPI web application with drag-and-drop image upload."""

import base64
import binascii
import ipaddress
import os
import secrets
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, File, Form, UploadFile, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pathlib import Path

from .config import PRINTIFY_API_TOKEN, PRINTIFY_SHOP_ID, DEFAULT_PRICE
from .pricing import dollars_to_cents
from .products import PRODUCTS, list_product_types
from .publisher import publish_design

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title="Printify → Etsy Publisher",
    description="Upload a design and publish products to Etsy via Printify",
)

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# Network exposure settings (see .env.example).
WEB_HOST_ENV = "PRINTIFY_WEB_HOST"
WEB_PASSWORD_ENV = "PRINTIFY_WEB_PASSWORD"
DEFAULT_WEB_HOST = "127.0.0.1"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _web_password() -> str:
    """The configured web password, or "" when authentication is off."""
    return os.environ.get(WEB_PASSWORD_ENV, "")


def _is_loopback_host(host: str) -> bool:
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip().strip("[]")).is_loopback
    except ValueError:
        return False


def _origin_matches_host(origin: str, host: str) -> bool:
    """True when an Origin header names the same host[:port] as the request."""
    netloc = urlsplit(origin.strip()).netloc.lower()
    return bool(netloc) and netloc == host.strip().lower()


def _password_from_basic_auth(header: str):
    """Extract the password from an ``Authorization: Basic`` header, or None."""
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError):
        return None
    _user, sep, password = decoded.partition(b":")
    if not sep:
        return None
    return password


@app.middleware("http")
async def guard_requests(request: Request, call_next):
    """Cross-origin write protection and optional HTTP Basic auth, all routes."""
    if request.method in UNSAFE_METHODS:
        origin = request.headers.get("origin")
        if origin is not None and not _origin_matches_host(
            origin, request.headers.get("host", "")
        ):
            return JSONResponse(
                status_code=403,
                content={"error": "Cross-origin request rejected."},
            )

    expected = _web_password()
    if expected:
        supplied = _password_from_basic_auth(
            request.headers.get("authorization", "")
        )
        if supplied is None or not secrets.compare_digest(
            supplied, expected.encode("utf-8")
        ):
            return JSONResponse(
                status_code=401,
                content={"error": "Authentication required."},
                headers={
                    "WWW-Authenticate":
                        'Basic realm="Printify Etsy Publisher", charset="UTF-8"'
                },
            )

    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {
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
    price: str = Form(""),
    auto_publish: bool = Form(False),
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
    # A blank (or zero) price means "use the product's default price".
    try:
        price_cents = dollars_to_cents(price) if price.strip() else 0
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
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


def start(host=None, port: int = 8000):
    """Entry point for running the web server.

    Binds 127.0.0.1 unless another host is given explicitly, either as the
    ``host`` argument or through the PRINTIFY_WEB_HOST environment variable.
    A non-loopback host is refused unless PRINTIFY_WEB_PASSWORD is set, since
    the routes publish to the real shop and expose order data.
    """
    host = host or os.environ.get(WEB_HOST_ENV, "").strip() or DEFAULT_WEB_HOST
    if not _is_loopback_host(host) and not _web_password():
        raise SystemExit(
            f"Refusing to start: host {host!r} is reachable from the network "
            f"but no password is configured. Set {WEB_PASSWORD_ENV} (HTTP "
            f"Basic auth) or bind a loopback address such as 127.0.0.1."
        )
    shown = f"[{host}]" if ":" in host else host
    print("\n  🚀 Printify → Etsy Publisher")
    print(f"  Open http://{shown}:{port} in your browser\n")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    start()
