import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DATA_DIR}/queue.db")

SHOW_NAME = os.environ.get("SHOW_NAME", "ChaosQueue")
# The family name in the app's own wording: "Radar" turns ChaosQueue, ChaosVault... into RadarQueue, RadarVault...
BRAND_WORD = os.environ.get("BRAND_WORD", "").strip() or "Chaos"
# A folder with this show's own artwork and colors (docs/BRANDING.md). Empty = the built-in ones.
BRANDING_DIR = os.environ.get("BRANDING_DIR", "").strip()
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")

# Prices in cents
SKIP_PRICE_CENTS = _int("SKIP_PRICE_CENTS", 700)
SUPER_SKIP_PRICE_CENTS = _int("SUPER_SKIP_PRICE_CENTS", 1500)
CURRENCY = os.environ.get("CURRENCY", "usd")

MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 200)
# Minimum seconds between submissions (and edits) from one visitor; 0 turns the burst limit off.
SUBMIT_MIN_INTERVAL_S = _int("SUBMIT_MIN_INTERVAL_S", 5)
# Queue length limits (0 = unlimited). These are the starting values; the operator can change them on the
# control panel. FREE_QUEUE_MAX caps free songs waiting; MAX_QUEUE_LENGTH caps ALL songs waiting (free + paid).
FREE_QUEUE_MAX = _int("FREE_QUEUE_MAX", 0)
MAX_QUEUE_LENGTH = _int("MAX_QUEUE_LENGTH", 0)
# Most songs one YouTube username may have in a show (0 = unlimited). Rejected and removed songs don't count.
# The operator can change it on the control panel; this is the starting value.
USER_SUBMISSION_MAX = _int("USER_SUBMISSION_MAX", 0)
# Most FREE songs one account may send for a show (0 = no limit). While it is on, a guest gets one, by YouTube username.
USER_FREE_MAX = _int("USER_FREE_MAX", 0)

# People can create their own "submitter" account (to see and edit their songs and be emailed when one is sent back).
# Set ALLOW_REGISTRATION=0 to close sign-up (existing accounts keep working).
ALLOW_REGISTRATION = os.environ.get("ALLOW_REGISTRATION", "1").strip() not in ("0", "false", "no", "off")
# A guest who submits a song is asked to log in or sign up first; the song is saved meanwhile, and they can still send it
# as a guest. 0 = guests submit directly. No effect while sign-up is closed.
GUEST_SIGNUP_PROMPT = os.environ.get("GUEST_SIGNUP_PROMPT", "1").strip() not in ("0", "false", "no", "off")
# The address shown on /privacy for questions and deletion requests. Empty = the address the site's email comes from.
PRIVACY_CONTACT = os.environ.get("PRIVACY_CONTACT", "").strip()
# Sign in with Google / Apple / Facebook, for submitters (docs/SOCIAL_LOGIN.md). A button shows once all of a provider's
# values are set.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
FACEBOOK_APP_ID = os.environ.get("FACEBOOK_APP_ID", "").strip()
FACEBOOK_APP_SECRET = os.environ.get("FACEBOOK_APP_SECRET", "").strip()
APPLE_CLIENT_ID = os.environ.get("APPLE_CLIENT_ID", "").strip()              # the Services ID, not the App ID
APPLE_TEAM_ID = os.environ.get("APPLE_TEAM_ID", "").strip()
APPLE_KEY_ID = os.environ.get("APPLE_KEY_ID", "").strip()
APPLE_PRIVATE_KEY = os.environ.get("APPLE_PRIVATE_KEY", "").strip().strip("\"'").replace("\\n", "\n")   # one line, \n between lines

# Optional email, used to tell a submitter their song was sent back. Leave SMTP_HOST empty to turn email off
# (submitters can still see the request on their private status page).
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = _int("SMTP_PORT", 587)
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip()
SMTP_SECURITY = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()      # starttls | ssl | none
# Fetch the file behind a submitted link (direct audio/video links only; never video sites) so ChaosShield can screen it.
# 0 turns it off: links are then only vetted by eye, as before.
LINK_FETCH = os.environ.get("LINK_FETCH", "1").strip().lower() not in ("0", "false", "no", "off")
LINK_FETCH_MAX_MB = _int("LINK_FETCH_MAX_MB", 0) or _int("MAX_UPLOAD_MB", 200)
LINK_FETCH_TIMEOUT_S = _int("LINK_FETCH_TIMEOUT_S", 300)
# Malware scan of uploads and fetched files (malware.py). The compose files run ClamAV and set CLAMAV_HOST; with no host, or
# MALWARE_SCAN=0, files are not scanned. CLAMAV_MAX_MB must not exceed the scanner's own StreamMaxLength.
MALWARE_SCAN = os.environ.get("MALWARE_SCAN", "1").strip().lower() not in ("0", "false", "no", "off")
CLAMAV_HOST = os.environ.get("CLAMAV_HOST", "").strip()
CLAMAV_PORT = _int("CLAMAV_PORT", 3310)
CLAMAV_MAX_MB = _int("CLAMAV_MAX_MB", 300)
# Look up the site name of an "other" profile link on Cloudflare's malware-blocking DNS before saving it (profile_links.py).
LINK_REPUTATION = os.environ.get("LINK_REPUTATION", "1").strip().lower() not in ("0", "false", "no", "off")
ALLOWED_AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac"}

# Accounts live in the database. If no user exists yet and ADMIN_PASSWORD is set, an initial
# administrator (ADMIN_USERNAME) is created from it once at startup; manage users in /admin/users.
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
# Administrator logins and admin actions are only accepted from these networks (CIDR, comma separated)
# plus loopback. Moderators have no network restriction (they may come in through Cloudflare), and neither do
# operators unless OPERATOR_REMOTE_LOGIN=0 (below).
# Operators (run the queue, Kill Video) may sign in over the internet, e.g. so a co-host can take over remotely if
# something goes wrong. Set to 0 to make operator accounts local-network-only like administrators.
OPERATOR_REMOTE_LOGIN = os.environ.get("OPERATOR_REMOTE_LOGIN", "1") != "0"
ADMIN_ALLOWED_NETS = [n.strip() for n in os.environ.get("ADMIN_ALLOWED_NETS", "").split(",") if n.strip()]
# Administrators may also act from the internet with a client certificate (docs/CLIENT_CERTIFICATES.md). Caddy checks the
# certificate and passes on its fingerprint together with this shared key; ADMIN_CERTS_FILE says whose it is.
# Empty = off, and nothing in a request can claim to have a certificate.
ADMIN_CERT_PROXY_KEY = os.environ.get("ADMIN_CERT_PROXY_KEY", "").strip()
ADMIN_CERTS_FILE = os.environ.get("ADMIN_CERTS_FILE", "").strip()
# Extra https origins that may POST (e.g. both https://chaosqueue.lan and the public Cloudflare hostname)
EXTRA_ORIGINS = [o.strip().rstrip("/") for o in os.environ.get("EXTRA_ORIGINS", "").split(",") if o.strip()]
SECRET_KEY = os.environ.get("SECRET_KEY", "")

# "stripe" for real payments (cards, plus PayPal if its keys are set), "paypal" for PayPal ONLY, "mock" for a fake pay page (development only), "off" for FREE-ONLY: Skip and
# Priority Skip are not offered and no payment keys are needed.
PAYMENT_MODE = os.environ.get("PAYMENT_MODE", "mock")
# Fake payments are normally refused unless BASE_URL is localhost. This explicit opt-in allows them on a
# private LAN for testing only (requests that came through Cloudflare are still refused). Never use in production.
ALLOW_MOCK_PAYMENTS = os.environ.get("ALLOW_MOCK_PAYMENTS", "0") == "1"
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
# Cash App Pay goes through the same Stripe account (US businesses, USD only). Turn it on in Stripe's payment method
# settings first; this adds the "Cash App" choice to the submit form.
STRIPE_CASHAPP = os.environ.get("STRIPE_CASHAPP", "0") == "1"
# PayPal is offered next to Stripe when both of these are set, or on its own with PAYMENT_MODE=paypal.
PAYPAL_CLIENT_ID = os.environ.get("PAYPAL_CLIENT_ID", "").strip()
PAYPAL_CLIENT_SECRET = os.environ.get("PAYPAL_CLIENT_SECRET", "").strip()
PAYPAL_ENV = os.environ.get("PAYPAL_ENV", "live").strip().lower()       # live | sandbox (pretend money)

# Venmo goes through the same PayPal account (US businesses and US buyers, USD only). Needs the PayPal keys above.
PAYPAL_VENMO = os.environ.get("PAYPAL_VENMO", "0") == "1"

TIERS = {
    "free": {"label": "Free", "price": 0, "rank": 2},
    "skip": {"label": "Skip", "price": SKIP_PRICE_CENTS, "rank": 1},
    "super": {"label": "Super Skip", "price": SUPER_SKIP_PRICE_CENTS, "rank": 0},
}



def available_tiers() -> dict:
    """The queue options on offer: only the free one in free-only mode (PAYMENT_MODE=off)."""
    return {k: v for k, v in TIERS.items() if k == "free"} if PAYMENT_MODE == "off" else TIERS


TERMS_VERSION = "2026-12-12"

# ---- ChaosShield (photosensitivity screening + playback protection)
ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
# Starting value of the on/off switch on the ChaosShield page (an administrator's choice there overrides it). While it is
# off nothing is screened for flashing, and uploaded videos play as sound only.
CHAOSSHIELD = os.environ.get("CHAOSSHIELD", "0") == "1"
SHIELD_ENFORCE = os.environ.get("SHIELD_ENFORCE", "1") == "1"      # queue advancement requires safe media
# Video playback is OFF until the operator turns it on after validation sign-off
# (docs/chaosshield/VALIDATION.md). With it off, screened videos play audio-only.
SHIELD_VIDEO_PLAYBACK_ENABLED = os.environ.get("SHIELD_VIDEO_PLAYBACK_ENABLED", "0") == "1"
SHIELD_WORKER_MODE = os.environ.get("SHIELD_WORKER_MODE", "subprocess")   # subprocess | off
SHIELD_MAX_DURATION_MIN = _int("SHIELD_MAX_DURATION_MIN", 20)
SHIELD_HWACCEL = os.environ.get("SHIELD_HWACCEL", "none")           # none | videotoolbox
SHIELD_NICE = _int("SHIELD_NICE", 10)
SHIELD_THREADS = _int("SHIELD_THREADS", 2)
SHIELD_MAX_LOAD_PER_CORE = float(os.environ.get("SHIELD_MAX_LOAD_PER_CORE", "0.8"))
SHIELD_STORAGE_LIMIT_MB = _int("SHIELD_STORAGE_LIMIT_MB", 4096)
SHIELD_PLAYER_TOKEN = os.environ.get("SHIELD_PLAYER_TOKEN", "")    # OBS browser source key
SHIELD_API_TOKEN = os.environ.get("SHIELD_API_TOKEN", "")          # kill switch for Stream Deck/Shortcuts
# Stream Deck plugin (/deck/*): bearer token, refused for anything that came through Cloudflare. Blank = API off.
DECK_API_TOKEN = os.environ.get("DECK_API_TOKEN", "")
# Read-only twin for display-only plugins (a clock, an infobar): accepted by GET /deck/state and nothing else.
DECK_READ_TOKEN = os.environ.get("DECK_READ_TOKEN", "")
# Lets the helper on the host (deploy/tunnel/) read the public-access switch and report the tunnel's state. Off when empty.
TUNNEL_CONTROL_TOKEN = os.environ.get("TUNNEL_CONTROL_TOKEN", "")
SHIELD_GRANT_TTL_S = _int("SHIELD_GRANT_TTL_S", 6 * 3600)
SHIELD_HEARTBEAT_STALE_S = _int("SHIELD_HEARTBEAT_STALE_S", 20)

# ---- ChaosShield OBS guard (obs-websocket v5). Empty URL = guard disabled.
SHIELD_OBS_URL = os.environ.get("SHIELD_OBS_URL", "")                       # e.g. ws://host.docker.internal:4455
SHIELD_OBS_PASSWORD = os.environ.get("SHIELD_OBS_PASSWORD", "")
SHIELD_OBS_COVER_SOURCE = os.environ.get("SHIELD_OBS_COVER_SOURCE", "ChaosShield Cover")
SHIELD_OBS_STATE_URL = os.environ.get("SHIELD_OBS_STATE_URL", "http://127.0.0.1:8000")

# Behind a Cloudflare Tunnel: take the visitor IP from CF-Connecting-IP (Cloudflare overwrites it, so a
# visitor cannot forge it). Only enable when the app is reachable ONLY through the tunnel.
TRUST_CF_CONNECTING_IP = os.environ.get("TRUST_CF_CONNECTING_IP", "0") == "1"
# Strict-Transport-Security max-age in seconds (sent only when BASE_URL is https). Use a short value such as
# 86400 while a certificate or hostname is still being shaken out, then leave the default.
HSTS_MAX_AGE = max(0, int(os.environ.get("HSTS_MAX_AGE", "31536000")))

# Link songs (YouTube etc.) cannot be screened by ChaosShield. When allowed, the operator can start them (Next,
# Previous, click a queue entry) and Play opens the link in a new browser tab that is captured in OBS (the same
# workflow as Nero). That tab is OUTSIDE ChaosShield: the moderator's manual review of the link and the
# flashing-lights warning are the protection. OFF by default; an administrator switches it on in the ChaosShield
# panel (the saved choice overrides this starting value).
LINK_PLAYBACK = os.environ.get("LINK_PLAYBACK", "0") == "1"

# When nothing is on air, the head of the queue takes the now-playing slot by itself (no Next press needed).
# A song with a flashing-lights warning is never started automatically: it waits for the operator's confirmation.
AUTO_START = os.environ.get("AUTO_START_QUEUE", "1") == "1"
