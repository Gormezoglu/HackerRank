import os
from pathlib import Path

from dotenv import load_dotenv

# Load .env from project root
env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(env_path)

PRINTIFY_API_TOKEN = os.getenv("PRINTIFY_API_TOKEN", "")
PRINTIFY_SHOP_ID = os.getenv("PRINTIFY_SHOP_ID", "")
PRINTIFY_BASE_URL = "https://api.printify.com/v1"

# Default product settings
DEFAULT_TITLE_PREFIX = os.getenv("DEFAULT_TITLE_PREFIX", "Custom Design")
DEFAULT_DESCRIPTION = os.getenv(
    "DEFAULT_DESCRIPTION",
    "Beautiful custom-designed product. Printed with care and shipped to your door.",
)
DEFAULT_PRICE = int(os.getenv("DEFAULT_PRICE_CENTS", "2499"))  # price in cents

# Local tracking registry (collection / A-B membership per Printify product).
# Kept out of Etsy tags; override the location with PRINTIFY_TRACKING_REGISTRY.
TRACKING_REGISTRY_PATH = os.getenv("PRINTIFY_TRACKING_REGISTRY") or str(
    Path(__file__).resolve().parent.parent / "printify_tracking_registry.json"
)

# Printify v2 catalog API (per-method shipping costs).
PRINTIFY_BASE_URL_V2 = "https://api.printify.com/v2"

# ── Etsy (read-only shipping audit) ──────────────────────────────────
# ETSY_KEYSTRING is the app's public keystring (the OAuth client_id).
# ETSY_SHARED_SECRET is optional: when unset the x-api-key header is sent as
# "<keystring>:proxy-injected" and a network proxy is expected to replace it.
ETSY_KEYSTRING = os.getenv("ETSY_KEYSTRING", "")
ETSY_SHARED_SECRET = os.getenv("ETSY_SHARED_SECRET", "")
ETSY_REDIRECT_URI = (
    os.getenv("ETSY_REDIRECT_URI") or "http://localhost:3742/callback"
)
# OAuth tokens and the in-progress authorization live in their own local
# files (mode 0600, git-ignored), never in .env.
ETSY_TOKEN_PATH = os.getenv("ETSY_TOKEN_PATH") or str(
    Path(__file__).resolve().parent.parent / ".etsy_tokens.json"
)
ETSY_PENDING_PATH = os.getenv("ETSY_PENDING_PATH") or str(
    Path(__file__).resolve().parent.parent / ".etsy_oauth_pending.json"
)
