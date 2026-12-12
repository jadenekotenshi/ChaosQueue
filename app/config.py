import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DATA_DIR}/queue.db")

SHOW_NAME = os.environ.get("SHOW_NAME", "ChaosQueue")
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")

# Prices in cents
SKIP_PRICE_CENTS = _int("SKIP_PRICE_CENTS", 700)
SUPER_SKIP_PRICE_CENTS = _int("SUPER_SKIP_PRICE_CENTS", 1500)
CURRENCY = os.environ.get("CURRENCY", "usd")

MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 50)
ALLOWED_AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac"}

# Moderator login (single shared password; set a strong one in production)
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")

# "stripe" for real payments, "mock" for a fake pay page (development only)
PAYMENT_MODE = os.environ.get("PAYMENT_MODE", "mock")
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")

TIERS = {
    "free": {"label": "Free", "price": 0, "rank": 2},
    "skip": {"label": "Skip", "price": SKIP_PRICE_CENTS, "rank": 1},
    "super": {"label": "Super Skip", "price": SUPER_SKIP_PRICE_CENTS, "rank": 0},
}

TERMS_VERSION = "2026-12-12"
