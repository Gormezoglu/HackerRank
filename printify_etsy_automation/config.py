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
