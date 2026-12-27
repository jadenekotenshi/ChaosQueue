import hashlib
import asyncio
import hmac
import os
import re
import json
import logging
import subprocess
import sys
import threading
import random
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import accounts, audit, branding, config, db as dbmod, deck, export, linkfetch, notify, payments, paypal, queues, shows, logmask
from . import terms as terms_mod
from . import drafts, erase, malware, profile_links, social, tunnel
from . import youtube
from .chaosshield import auth as shield_auth, jobs as shield_jobs, scan as shield_scan
from .db import Submission, get_db, get_setting, set_setting, utcnow

log = logging.getLogger("chaosqueue")
if not log.handlers:
    # uvicorn only configures its own loggers, so without this every INFO line below (refusals, staff actions) is dropped
    log.setLevel(logging.INFO)
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
    log.addHandler(_handler)
logmask.install()                       # uvicorn's access log must not record the player key or submitters' edit links
BASE = Path(__file__).parent
templates = Jinja2Templates(directory=BASE / "templates")
templates.env.loader = branding.Loader(BASE / "templates")      # puts the show's family name in our wording
_asset_versions: dict[str, str] = {}


def asset(name: str) -> str:
    """URL of a CSS/JS file with a short content hash, so a changed file is fetched afresh. Without it browsers and
    Cloudflare keep serving the old file for hours (static files are cached for 4 hours) and a deploy looks broken."""
    v = _asset_versions.get(name)
    if v is None:
        try:
            v = hashlib.sha1((BASE / "static" / name).read_bytes()).hexdigest()[:10]
        except OSError:
            v = "0"
        _asset_versions[name] = v
    return f"/static/{name}?v={v}"


templates.env.globals["asset"] = asset
templates.env.globals.update(theme_url=branding.theme_url, banner_url=branding.banner_url)
templates.env.globals.update(config=config, money=lambda c: f"${c / 100:.2f}")
templates.env.globals["fetch_label"] = linkfetch.label
templates.env.globals["pay_places"] = payments.places


def stamp(dt):
    """A time as UTC text that /static/time.js shows in the viewer's own timezone (the UTC time stays in the tooltip)."""
    if not dt:
        return ""
    from markupsafe import Markup
    text = dt.strftime("%Y-%m-%d %H:%M UTC")
    return Markup('<time class="stamp" datetime="{}" title="{}">{}</time>').format(dt.strftime("%Y-%m-%dT%H:%M:%SZ"), text, text)


templates.env.globals["stamp"] = stamp


def _start_worker():
    """Run the ChaosShield worker (and the OBS guard, if configured) as separate processes; restart if they die."""
    if config.SHIELD_WORKER_MODE != "subprocess":
        return None
    state = {"proc": None, "obs": None, "stop": False}

    def supervise():
        while not state["stop"]:
            if state["proc"] is None or state["proc"].poll() is not None:
                log.info("starting ChaosShield worker")
                state["proc"] = subprocess.Popen([sys.executable, "-m", "app.chaosshield.worker"])
            if config.SHIELD_OBS_URL and (state["obs"] is None or state["obs"].poll() is not None):
                log.info("starting ChaosShield OBS guard")
                state["obs"] = subprocess.Popen([sys.executable, "-m", "app.chaosshield.obs_guard"])
            time.sleep(5)

    threading.Thread(target=supervise, daemon=True).start()
    return state


def _prune_drafts() -> None:
    db = dbmod.SessionLocal()
    try:
        n = drafts.prune(db)
        if n:
            log.info("deleted %d saved song(s) that were never sent", n)
    except Exception:            # noqa: BLE001  (try again in an hour)
        log.exception("could not clear out old saved songs")
    finally:
        db.close()


async def _hourly_prune() -> None:
    while True:
        await run_in_threadpool(_prune_drafts)
        await asyncio.sleep(60 * 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    dbmod.init_db()
    payments.configure()
    # ChaosShield: every app start begins DISARMED (video hidden) until the operator arms it
    _db = dbmod.SessionLocal()
    try:
        set_setting(_db, "shield_armed", "0")
        shield_jobs.ensure_current(_db)
    finally:
        _db.close()
    branding.check()
    for w in social.startup_warnings() + paypal.startup_warnings():
        log.warning(w)
    worker = _start_worker()
    local = urlparse(config.BASE_URL).hostname in ("localhost", "127.0.0.1", "::1")
    if config.PAYMENT_MODE not in ("mock", "stripe", "paypal", "off"):
        raise RuntimeError("PAYMENT_MODE must be 'mock', 'stripe', 'paypal' (PayPal only) or 'off' (free-only)")
    if config.PAYMENT_MODE == "off":
        log.info("Free-only mode (PAYMENT_MODE=off): Skip and Priority Skip are not offered.")
    if config.PAYMENT_MODE == "mock" and not local and config.ALLOW_MOCK_PAYMENTS:
        log.warning("*** FAKE PAYMENTS ARE ENABLED (ALLOW_MOCK_PAYMENTS=1): anyone on this network can mark a "
                    "submission as paid. Testing only; switch to PAYMENT_MODE=stripe before real use. ***")
    elif config.PAYMENT_MODE == "mock" and not local:
        raise RuntimeError("PAYMENT_MODE=mock lets anyone mark a submission paid; "
                           "it is only allowed when BASE_URL is localhost")
    if config.PAYMENT_MODE == "stripe" and not config.STRIPE_WEBHOOK_SECRET:
        raise RuntimeError("PAYMENT_MODE=stripe requires STRIPE_WEBHOOK_SECRET")
    if not local and (len(config.SECRET_KEY) < 32 or not config.BASE_URL.startswith("https://")):
        raise RuntimeError("Non-local deployments need an https BASE_URL and a SECRET_KEY of 32+ chars")
    if config.ADMIN_PASSWORD and len(config.ADMIN_PASSWORD) < 12 and not local:
        raise RuntimeError("ADMIN_PASSWORD must be at least 12 characters")
    if config.DECK_API_TOKEN and len(config.DECK_API_TOKEN) < 24:
        raise RuntimeError("DECK_API_TOKEN must be at least 24 characters (it controls the queue from a Stream Deck)")
    if config.DECK_READ_TOKEN and len(config.DECK_READ_TOKEN) < 24:
        raise RuntimeError("DECK_READ_TOKEN must be at least 24 characters")
    if config.TUNNEL_CONTROL_TOKEN and len(config.TUNNEL_CONTROL_TOKEN) < 24:
        raise RuntimeError("TUNNEL_CONTROL_TOKEN must be at least 24 characters")
    if config.TUNNEL_CONTROL_TOKEN and config.TUNNEL_CONTROL_TOKEN in (config.DECK_API_TOKEN, config.DECK_READ_TOKEN):
        raise RuntimeError("TUNNEL_CONTROL_TOKEN must differ from the Stream Deck tokens")
    if config.DECK_READ_TOKEN and config.DECK_READ_TOKEN == config.DECK_API_TOKEN:
        raise RuntimeError("DECK_READ_TOKEN must differ from DECK_API_TOKEN (otherwise it is not read-only)")
    try:
        accounts.validate_nets()
    except ValueError as e:
        raise RuntimeError(f"ADMIN_ALLOWED_NETS is invalid: {e}")
    try:
        accounts.validate_certs()
    except ValueError as e:
        raise RuntimeError(str(e))
    if config.ADMIN_CERT_PROXY_KEY and not Path(config.ADMIN_CERTS_FILE or "/nonexistent").is_file():
        log.warning("ADMIN_CERT_PROXY_KEY is set but ADMIN_CERTS_FILE can't be read: no certificate will be accepted")
    _db = dbmod.SessionLocal()
    try:
        shows.ensure(_db)
        if accounts.bootstrap(_db):
            log.warning("Created initial administrator %r from ADMIN_PASSWORD; add users in /admin/users",
                        config.ADMIN_USERNAME)
        elif not _db.query(dbmod.User).count():
            log.warning("No users exist and ADMIN_PASSWORD is not set: nobody can log in. "
                        "Create one: python -m app.users_cli create <name> --role administrator")
    finally:
        _db.close()
    if not config.ADMIN_ALLOWED_NETS and not config.ADMIN_CERT_PROXY_KEY:
        log.warning("ADMIN_ALLOWED_NETS is empty: administrators can only log in from this machine (loopback)")
    pruning = asyncio.create_task(_hourly_prune())
    yield
    pruning.cancel()
    if worker:
        worker["stop"] = True
        for k in ("proc", "obs"):
            if worker[k] and worker[k].poll() is None:
                worker[k].terminate()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=config.SECRET_KEY or secrets.token_hex(32),
    same_site="lax",
    https_only=config.BASE_URL.startswith("https://"),
    max_age=60 * 60 * 12,
)

class RateLimiter:
    """Small in-memory sliding-window limiter (single process)."""
    def __init__(self, limit: int, window: int):
        self.limit, self.window, self.hits = limit, window, defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            raise HTTPException(429, "Too many attempts. Please wait and try again.")
        q.append(now)
        if len(self.hits) > 10000:  # bound memory
            for k in [k for k, v in self.hits.items() if not v]:
                del self.hits[k]


login_limiter = RateLimiter(5, 15 * 60)
submit_limiter = RateLimiter(6, 10 * 60)
burst_limiter = RateLimiter(1, 5)          # one submission per SUBMIT_MIN_INTERVAL_S per visitor (window set per call)


def throttle_submission(request: Request) -> str | None:
    """Per-visitor limits on submissions and edits. Too soon after the last one returns a message to
    show on the page; the longer 6-per-10-minutes limit still raises HTTP 429. Checked burst-first so a
    refused request does not use up the longer allowance."""
    ip = client_ip(request)
    if config.SUBMIT_MIN_INTERVAL_S > 0:
        burst_limiter.window = config.SUBMIT_MIN_INTERVAL_S
        try:
            burst_limiter.check(ip)
        except HTTPException:
            log.info("submission refused: too_soon (under %s s since the last one)", config.SUBMIT_MIN_INTERVAL_S)
            return (f"Please wait {config.SUBMIT_MIN_INTERVAL_S} seconds between submissions, "
                    "then try again. Your entries are kept below.")
    try:
        submit_limiter.check(ip)
    except HTTPException:
        log.info("submission refused: rate_limit (6 per 10 minutes from one address)")
        return ("Several submissions have come from your connection in the last ten minutes, so please wait a few "
                "minutes and try again. (Shared connections, such as a school, workplace or phone network, can reach "
                "this limit together.) Your entries are kept below.")
    return None


def client_ip(request: Request) -> str:
    if config.TRUST_CF_CONNECTING_IP:
        cf = request.headers.get("cf-connecting-ip", "").strip()
        if cf:
            return cf[:64]
    return request.client.host if request.client else "unknown"


def content_security_policy() -> str:
    """The submit form POSTs to us and we redirect to Stripe or PayPal, which browsers treat as a form submission to
    another origin, so form-action must name them (only when they are on, and only those exact hosts)."""
    form_action = " ".join(["'self'", *payments.checkout_sites()])
    return ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
            f"media-src 'self'; connect-src 'self'; form-action {form_action}; "
            "base-uri 'none'; frame-ancestors 'none'")


def _match_route(scope):
    from starlette.routing import Match
    for r in app.router.routes:
        m, child = r.matches(scope)
        if m == Match.FULL:
            return r, child.get("path_params", {})
    return None, {}


def audit_detail(request: Request, text: str) -> None:
    """A short note for the audit trail. Never put a password or secret in it."""
    request.state.audit_detail = " ".join(str(text).split())[:300]


@app.middleware("http")
async def audit_trail(request: Request, call_next):
    """Record every state-changing staff action (and reads of submitter data): who, what, to what, from where, result."""
    if request.method in ("HEAD", "OPTIONS"):
        return await call_next(request)
    route, params = _match_route(request.scope)
    tpl = getattr(route, "path", "")
    if not tpl or tpl in audit.EXEMPT or (request.method == "GET" and tpl not in audit.AUDIT_GETS):
        return await call_next(request)
    target = await run_in_threadpool(audit.target_text, params)       # named before the handler can change or delete it
    resp = await call_next(request)
    user = getattr(request.state, "user", None)
    actor = role = ""
    if user is None and tpl == "/shield/kill" and resp.status_code == 200:
        actor, role = "(kill-video token)", "token"                   # the hotkey / Stream Deck call has no sign-in
    if user is None and not actor and getattr(request.state, "audit_actor", None):
        actor, role = request.state.audit_actor                       # e.g. the Stream Deck, after its token was accepted
    if user is None and not actor:
        return resp                                                   # not a signed-in person: nothing to attribute
    loc = resp.headers.get("location", "")
    refused = resp.status_code >= 400 or "error=" in loc or "msg=" in loc     # redirects that carry a refusal message
    ip = client_ip(request)
    via_cf = any(h in request.headers for h in accounts.CLOUDFLARE_HEADERS)
    await run_in_threadpool(lambda: audit.record(
        user=user, actor=actor, role=role, route=tpl, method=request.method, target=target,
        detail=getattr(request.state, "audit_detail", ""), status=resp.status_code, refused=refused, ip=ip, via_cloudflare=via_cf))
    return resp


def _notice_page(request: Request, title: str, message: str, status: int, link: tuple[str, str] = ("/", "Back to the submit page")):
    """A plain explanation page for a refused request, in place of bare text or JSON. It needs no sign-in or session,
    so the security middleware can use it before anything else has run."""
    return templates.TemplateResponse(request, "notice.html", {"title": title, "message": message, "link": link},
                                      status_code=status)


def _safe(text: str, limit: int = 80) -> str:
    """Client-supplied text made safe for one log line."""
    return repr(text[:limit])


@app.middleware("http")
async def security(request: Request, call_next):
    if not tunnel.is_open() and accounts.from_public(client_ip(request), request.headers):
        # Public access is switched off: the public (accounts.from_public) is turned away (a 503, so Stripe retries
        # its webhook later). This network, OBS and the Stream Deck do not come through Cloudflare and are unaffected.
        resp = _notice_page(request, "Temporarily offline",
                            "The queue is closed to the public for a little while. Please try again in a few minutes. "
                            "Nothing you already sent has been lost.", 503, ("", ""))
        resp.headers["Retry-After"] = "120"
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if config.TRUST_CF_CONNECTING_IP and config.BASE_URL.startswith("https://") \
            and '"scheme":"http"' in request.headers.get("cf-visitor", "").replace(" ", ""):
        # Cloudflare says the visitor used plain http. A form sent from that page would only be refused, so move them
        # to the secure address (GET/HEAD) or explain (anything else, before any form data is read).
        if request.method in ("GET", "HEAD"):
            return RedirectResponse(str(request.url.replace(scheme="https", netloc=urlparse(config.BASE_URL).netloc)),
                                    status_code=308)
        log.info("refused %s %s: sent over plain http", request.method, request.url.path)
        return _notice_page(request, "Please use the secure address",
                            "This page was opened with plain http://, which can't be used to send a form. Please open "
                            "the secure address below and try again.", 400, (config.BASE_URL + "/", "Open the secure page"))
    if (request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path not in ("/stripe/webhook", "/paypal/webhook", "/shield/kill", "/auth/apple/callback")
            and not request.url.path.startswith(("/deck/", "/tunnel/"))):   # bearer-token only: no cookies, so no CSRF
        # CSRF defence in depth (cookies are also SameSite=Lax): require same-origin Origin
        origin = request.headers.get("origin")
        if origin != config.BASE_URL and origin not in config.EXTRA_ORIGINS:
            log.info("refused %s %s: origin %s is not this site", request.method, request.url.path, _safe(origin or "(none)"))
            return _notice_page(request, "We couldn't send that",
                                "Your browser sent this form from an address our site doesn't accept (for example the plain "
                                "http:// version, an old bookmark, or a page that was open in another app). Please open the "
                                "site's own address below and try again.", 403, (config.BASE_URL + "/", "Open the submit page"))
    if request.method == "POST" and (request.url.path == "/submit" or request.url.path.endswith("/edit-link")):
        try:
            if int(request.headers.get("content-length", "0")) > (config.MAX_UPLOAD_MB + 1) * 1024 * 1024:
                log.info("refused submit: upload_too_large (over %s MB)", config.MAX_UPLOAD_MB)
                return _notice_page(request, "That file is too large",
                                    f"Files can be up to {config.MAX_UPLOAD_MB} MB. Please choose a smaller file, or send a link "
                                    "to it instead.", 413)
        except ValueError:
            return _notice_page(request, "We couldn't read that", "Your browser sent a request we couldn't understand. "
                                "Please go back and try again.", 400)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = getattr(request.state, "csp", "") or content_security_policy()   # csp: the Venmo page
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers.setdefault("Referrer-Policy", "same-origin")      # a route may set a stricter one (e.g. link redirects)
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if config.BASE_URL.startswith("https://"):
        resp.headers["Strict-Transport-Security"] = f"max-age={config.HSTS_MAX_AGE}"
    if request.url.path.startswith("/admin"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


FIELD_NAMES = {"name": "your name", "source_type": "whether you are sending a link or a file", "title": "the title",
               "artist": "the artist", "agree": "the agreement box"}


@app.exception_handler(RequestValidationError)
async def incomplete_form(request: Request, exc: RequestValidationError):
    """A browser form that arrived without a required part gets an explanation, not raw JSON. API-style callers
    (the deck and shield routes, or anything sending JSON) keep the normal machine-readable answer."""
    if request.url.path.startswith(("/deck/", "/shield/")) or "json" in request.headers.get("content-type", ""):
        return await request_validation_exception_handler(request, exc)
    missing = sorted({FIELD_NAMES[e["loc"][-1]] for e in exc.errors() if e.get("loc") and e["loc"][-1] in FIELD_NAMES})
    log.info("refused %s %s: form arrived incomplete (%s)", request.method, request.url.path,
             ", ".join(str(e["loc"][-1]) for e in exc.errors() if e.get("loc"))[:120])
    detail = f" (missing: {', '.join(missing)})" if missing else ""
    return _notice_page(request, "The form wasn't complete",
                        f"Your browser didn't send every part of the form{detail}. Please go back, check it and try again. "
                        "If it keeps happening, tell the hosts which phone or browser you are using.", 422)


app.mount("/static/img", branding.Images(directory=BASE / "static" / "img"), name="images")      # before /static
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(branding.custom("favicon.ico") or BASE / "static" / "favicon.ico", media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/theme.css", include_in_schema=False)
def theme_css():
    p = branding.custom("theme.css")
    if not p:
        raise HTTPException(404)
    return FileResponse(p, media_type="text/css", headers={"Cache-Control": "public, max-age=14400"})


# ---------------------------------------------------------------- helpers
def _login_redirect() -> HTTPException:
    return HTTPException(status_code=303, headers={"Location": "/login"})


def current_user(request: Request, db: Session = Depends(get_db)) -> dbmod.User:
    """The logged-in, still-active user, re-read from the database on every request (so disabling an
    account or changing its role takes effect immediately). Administrators are additionally refused
    unless the request comes from the allowed network."""
    uid = request.session.get("uid")
    user = db.get(dbmod.User, uid) if uid else None
    if user is None or not user.active or not hmac.compare_digest(
            str(request.session.get("pws", "")), accounts.session_stamp(user)):
        request.session.clear()                  # also ends sessions that predate a password change or reset
        raise _login_redirect()
    if accounts.local_only(user.role) and not accounts.admin_access_ok(user, client_ip(request), request.headers):
        raise HTTPException(403, "This account can only be used from the local network"
                            + (" or on a device with its certificate" if config.ADMIN_CERT_PROXY_KEY else ""))
    request.state.user = user
    return user


def require_user(user: dbmod.User = Depends(current_user)) -> dbmod.User:
    """Any signed-in account INCLUDING submitters: only for the person's own account pages (password, home)."""
    return user


def require_staff(user: dbmod.User = Depends(current_user)) -> dbmod.User:
    """Any moderator, operator or administrator. A public "submitter" account is NOT staff: use this (never
    require_user) for anything that touches the show."""
    if user.role not in accounts.STAFF_ROLES:
        raise HTTPException(403, "Staff only")
    return user


def optional_user(request: Request, db: Session) -> dbmod.User | None:
    """The signed-in account, or None for a guest. Never redirects or raises (the submit page is public)."""
    uid = request.session.get("uid")
    user = db.get(dbmod.User, uid) if uid else None
    if user is None or not user.active or not hmac.compare_digest(
            str(request.session.get("pws", "")), accounts.session_stamp(user)):
        return None
    if accounts.local_only(user.role) and not accounts.admin_access_ok(user, client_ip(request), request.headers):
        return None
    return user


def require_mod(user: dbmod.User = Depends(current_user)) -> dbmod.User:
    """Moderating submissions: moderators and administrators."""
    if user.role not in accounts.MOD_ROLES:
        raise HTTPException(403, "Moderators only")
    return user


def require_operator(user: dbmod.User = Depends(current_user)) -> dbmod.User:
    """Running the queue: operators and administrators."""
    if user.role not in accounts.OPERATE_ROLES:
        raise HTTPException(403, "Operators only")
    return user


def require_order(user: dbmod.User = Depends(current_user)) -> dbmod.User:
    """The free queue's order (first-come or random, and reshuffling): anyone who moderates or runs the queue."""
    if user.role not in accounts.MOD_ROLES + accounts.OPERATE_ROLES:
        raise HTTPException(403, "Moderators and operators only")
    return user


def _order_home(user: dbmod.User) -> RedirectResponse:
    """Back to the console the person actually uses (operator-only accounts can't open the moderator console)."""
    return RedirectResponse("/operator#controls" if user.role == "operator" else "/admin#order", status_code=303)


def require_admin(user: dbmod.User = Depends(current_user)) -> dbmod.User:
    if user.role != "administrator":
        raise HTTPException(403, "Administrator only")
    return user


def get_sub(db: Session, sub_id: int) -> Submission:
    sub = db.get(Submission, sub_id)
    if not sub:
        raise HTTPException(404, "No such submission")
    return sub


def clean_url(raw: str) -> str:
    raw = raw.strip()
    p = urlparse(raw)
    if p.scheme not in ("http", "https") or not p.netloc or len(raw) > 2000:
        raise ValueError("Please enter a valid http(s) link.")
    return raw


def _looks_like_audio(path: Path, ext: str) -> bool:
    with open(path, "rb") as fh:
        head = fh.read(16)
    if ext in (".mp4", ".mov", ".m4v"):
        return head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")
    if ext in (".mkv", ".webm"):
        return head[:4] == b"\x1a\x45\xdf\xa3"
    if ext == ".mp3":
        return head[:3] == b"ID3" or (head[0:1] == b"\xff" and head[1] & 0xE0 == 0xE0)
    if ext == ".wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext == ".flac":
        return head[:4] == b"fLaC"
    if ext in (".ogg", ".oga", ".opus"):
        return head[:4] == b"OggS"
    if ext in (".m4a",):
        return head[4:8] == b"ftyp"
    if ext == ".aac":
        return (head[0:1] == b"\xff" and head[1] & 0xF0 == 0xF0) or head[:3] == b"ID3"
    return False


async def save_upload(upload: UploadFile, db: Session) -> tuple[str, str, bool]:
    """(stored name, original name, already found free of malware). ValueError = refused, and nothing is kept."""
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in config.ALLOWED_AUDIO_EXT | config.ALLOWED_VIDEO_EXT:
        raise ValueError(
            "Unsupported file type. Allowed: "
            + ", ".join(sorted(config.ALLOWED_AUDIO_EXT | config.ALLOWED_VIDEO_EXT))
        )
    stored = f"{secrets.token_hex(16)}{ext}"
    dest = config.UPLOAD_DIR / stored
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as f:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise ValueError(f"File is larger than {config.MAX_UPLOAD_MB} MB.")
                f.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    if size == 0 or not _looks_like_audio(dest, ext):
        dest.unlink(missing_ok=True)
        raise ValueError("That file does not look like valid audio.")
    try:
        clean = await run_in_threadpool(malware.check_upload, db, dest)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return stored, (upload.filename or stored)[:255], clean


def mark_paid(db: Session, sub: Submission, payment_intent: str = "", paypal_capture: str = "") -> None:
    if sub.payment_status == "pending":
        sub.payment_status = "paid"
        if paypal_capture:
            sub.paypal_capture_id = paypal_capture
        if payment_intent:
            sub.stripe_payment_intent = payment_intent
        db.commit()


# ---------------------------------------------------------------- public
def source_fields(source_type: str, url: str, stored: str, original: str, sub: Submission | None):
    """Normalise the link-or-file choice; raises ValueError with a user-facing message."""
    if source_type == "link":
        return clean_url(url), "", ""
    if source_type == "file":
        if stored:
            return "", stored, original
        if sub is not None and sub.source_type == "file" and sub.file_name:
            return "", sub.file_name, sub.original_filename   # keep the existing upload
        raise ValueError("Please choose an audio file.")
    raise ValueError("Please choose link or file.")


def check_terms(agree: str, posted_version: str, db: Session) -> str:
    """Return the terms version the person agreed to. The form carries the version it showed; if an administrator
    changed the terms since, refuse so the person re-reads them and ticks the box again."""
    cur = terms_mod.current(db)
    if posted_version and posted_version != cur.version:
        raise ValueError("The terms were just updated. Please read them again and tick the box to agree.")
    if agree != "yes":
        raise ValueError("Please confirm you have permission to share this music and agree to the terms.")
    return cur.version


def _terms_ctx(db: Session) -> dict:
    t = terms_mod.current(db)
    return {"terms": t, "terms_checkbox": terms_mod.render_inline(t.checkbox, config.SHOW_NAME)}


def _edit_page(request, db, sub, error=None, status=200):
    return templates.TemplateResponse(request, "edit.html", {"sub": sub, "error": error, **_terms_ctx(db)},
                                      status_code=status)


def remove_file(name: str) -> None:
    if name:
        (config.UPLOAD_DIR / name).unlink(missing_ok=True)


def check_free_allowance(db: Session, acct, youtube_key: str) -> None:
    """Refuse a free song from someone who has used up their free songs for this show (ValueError with the reason)."""
    if queues.free_songs_left(db, acct.id if acct else 0, youtube_key) != 0:
        return
    cap = queues.user_free_limit(db)
    if acct:
        why = f"You've used all {cap} of your free songs for this show." if cap > 1 else "You've used your free song for this show."
    else:
        why = "That YouTube username has already been used for a free song in this show, and guests get one."
        if cap > queues.GUEST_FREE_MAX and config.ALLOW_REGISTRATION:
            why += f" With an account you can send up to {cap}."
    raise ValueError(why + (" Skip and Priority Skip are still open." if "skip" in queues.available_tiers(db)
                            else " Please try again at the next show."))


def _submit_page(request, db, error=None, form=None, status=200):
    acct, saved = optional_user(request, db), None
    if not form:
        form = saved = _saved(request, db)
    if not form and acct:                 # signed in: start from what we already know about them
        last = db.scalars(select(Submission).where(Submission.user_id == acct.id).order_by(Submission.id.desc())).first()
        form = {"name": (last.submitter_name if last else acct.username), "email": acct.email,
                "youtube_username": last.youtube_username if last else ""}
    resp = templates.TemplateResponse(
        request, "submit.html",
        {"saved": saved, "ask_signup": config.GUEST_SIGNUP_PROMPT, "error": error, "form": form or {}, "show": queues.show_state(db), "tiers": queues.available_tiers(db),
         "pay_methods": payments.methods(),
         "free_left": queues.free_songs_left(db, acct.id if acct else 0),
         "acct": acct, "can_register": config.ALLOW_REGISTRATION, "email_on": notify.enabled(), **_terms_ctx(db)},
        status_code=status)
    if form:
        resp.headers["Cache-Control"] = "no-store"        # filled in with somebody's details
    return resp


@app.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    return _submit_page(request, db)


@app.get("/terms")
def terms(request: Request, db: Session = Depends(get_db)):
    t = terms_mod.current(db)
    return templates.TemplateResponse(request, "terms.html", {"t": t, "body": terms_mod.render_page(t.page, config.SHOW_NAME)})


PRIVACY_UPDATED = "December 25, 2026"          # change this whenever privacy.html changes


@app.get("/privacy")
def privacy(request: Request):
    """What the site collects and how to have it deleted (Google and Facebook ask for this page; #delete is the
    data deletion instructions). Keep it in step with what the app really does."""
    return templates.TemplateResponse(request, "privacy.html", {
        "updated": PRIVACY_UPDATED, "pay_methods": payments.methods(), "paypal_only": config.PAYMENT_MODE == "paypal", "contact_email": config.PRIVACY_CONTACT or notify.from_address(),
        "login_months": accounts.LOG_KEEP_DAYS // 30, "audit_months": audit.KEEP_DAYS // 30})


REFUSAL_CODES = (("malware", "malware"), ("free song", "free_person_limit"), ("closed right now", "closed"), ("queue option", "bad_tier"), ("how to pay", "pay_method"), ("not available yet", "tier_unavailable"),
                 ("free queue is full", "free_full"), ("queue is full right now", "queue_full"),
                 ("free submissions are paused", "free_paused"), ("email address is required", "email_required"),
                 ("enter your name", "name_missing"), ("youtube", "youtube_name"), ("already have", "person_limit"),
                 ("terms", "terms"), ("permission to share", "terms"), ("larger than", "upload_too_large"),
                 ("valid audio", "upload_not_audio"), ("choose an audio file", "upload_missing"),
                 ("link", "link_invalid"), ("http", "link_invalid"))


def _refusal_code(message: str) -> str:
    """A short reason for the log. Only the code is logged: never what the person typed."""
    low = message.lower()
    return next((code for needle, code in REFUSAL_CODES if needle in low), "other")


@app.post("/submit")
async def submit(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(...),
    email: str = Form(""),
    youtube_username: str = Form(""),
    title: str = Form(""),
    artist: str = Form(""),
    note: str = Form(""),
    source_type: str = Form(...),
    url: str = Form(""),
    tier: str = Form("free"),
    pay_with: str = Form(""),
    agree: str = Form(""),
    terms_version: str = Form(""),
    audio: UploadFile | None = File(None),
):
    form = dict(name=name, email=email, youtube_username=youtube_username, title=title, artist=artist, note=note,
                source_type=source_type, url=url, tier=tier, pay_with=pay_with)
    acct = optional_user(request, db)
    draft = current_draft(request, db)         # they are changing a saved song: its file counts unless they chose another
    if draft and draft.file_name:
        form["saved_file"] = draft.original_filename
    too_soon = throttle_submission(request)
    if too_soon:
        resp = _submit_page(request, db, too_soon, form, 429)
        resp.headers["Retry-After"] = str(config.SUBMIT_MIN_INTERVAL_S)
        return resp
    uploaded, stored, original, clean = "", "", "", False
    try:
        yt, method = check_submission(db, acct, form)
        agreed = check_terms(agree, terms_version, db)
        if source_type == "file" and audio is not None and audio.filename:
            stored, original, clean = await save_upload(audio, db)
            uploaded = stored
        elif source_type == "file" and draft and draft.file_name:
            stored, original, clean = draft.file_name, draft.original_filename, draft.malware_checked == draft.file_name
        form["url"], stored, original = source_fields(source_type, url, stored, original, None)
        if tier == "free" and uploaded:          # again: another song of theirs may have arrived during this upload
            check_free_allowance(db, acct, youtube.key(yt))
    except ValueError as e:
        remove_file(uploaded)
        _log_refusal(e, form)
        return _submit_page(request, db, str(e), form, 400)

    if acct is None and config.GUEST_SIGNUP_PROMPT and config.ALLOW_REGISTRATION:
        token = drafts.save(db, form, stored, original, clean, agreed)
        if draft:
            drafts.discard(db, draft, keep_file=stored)
        request.session["draft"] = token
        log.info("guest submission saved until they log in, sign up or send it as a guest")
        return RedirectResponse("/register", status_code=303)
    try:
        return await create_submission(request, db, acct, form, yt, method, stored, original, clean, agreed, draft)
    except CheckoutFailed as e:
        remove_file(uploaded)
        return _submit_page(request, db, str(e), form, 502)


def current_draft(request: Request, db: Session) -> dbmod.Draft | None:
    return drafts.load(db, request.session.get("draft"))


def _saved(request: Request, db: Session) -> dict | None:
    """What the login and sign-up pages show about a guest's saved song."""
    d = current_draft(request, db)
    return drafts.form(d) if d else None


def _after_login(request: Request, db: Session, otherwise: str) -> str:
    return "/finish" if current_draft(request, db) else otherwise


finish_limiter = RateLimiter(20, 10 * 60)


@app.get("/finish")
def finish_page(request: Request, db: Session = Depends(get_db)):
    """After logging in or signing up: the saved song, ready to send."""
    draft, acct = current_draft(request, db), optional_user(request, db)
    if draft is None:
        return RedirectResponse("/home" if acct else "/", status_code=303)
    if acct is None:
        return RedirectResponse("/register" if config.ALLOW_REGISTRATION else "/login", status_code=303)
    f = drafts.form(draft)
    resp = templates.TemplateResponse(request, "finish.html", {
        "saved": f, "acct": acct, "tiers": queues.tiers(db), "price": queues.tiers(db)[f["tier"]]["price"],
        "pay_label": payments.METHOD_LABELS.get(f["pay_with"], "")})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/finish")
async def finish(request: Request, action: str = Form(...), db: Session = Depends(get_db)):
    """Send (or drop) the saved song, for whoever is signed in now, or as a guest. Everything is checked again, because
    the queue, the limits or the terms may have changed since."""
    finish_limiter.check(client_ip(request))
    draft, acct = current_draft(request, db), optional_user(request, db)
    if draft is None:                                 # sent already (a second click), or too old
        request.session.pop("draft", None)
        return RedirectResponse("/my" if acct else "/", status_code=303)
    if action == "discard":
        drafts.discard(db, draft)
        request.session.pop("draft", None)
        return RedirectResponse("/", status_code=303)
    if action != "send":
        raise HTTPException(400, "Unknown action")
    f = drafts.form(draft)
    try:
        yt, method = check_submission(db, acct, f)
        agreed = check_terms("yes", draft.terms_version, db)
        source_fields(f["source_type"], f["url"], draft.file_name, draft.original_filename, None)
        return await create_submission(request, db, acct, f, yt, method, draft.file_name, draft.original_filename,
                                       bool(draft.file_name) and draft.malware_checked == draft.file_name, agreed, draft)
    except ValueError as e:                           # the form again, filled in, with the reason
        _log_refusal(e, f)
        return _submit_page(request, db, str(e), f, 400)
    except CheckoutFailed as e:
        return _submit_page(request, db, str(e), f, 502)


class CheckoutFailed(Exception):
    """The payment page couldn't be opened. Nothing was stored; the message is for the visitor."""


def _log_refusal(e: ValueError, form: dict) -> None:
    log.info("submission refused: %s (tier=%s, source=%s)", _refusal_code(str(e)),
             form["tier"] if form["tier"] in config.TIERS else "?",
             form["source_type"] if form["source_type"] in ("link", "file") else "?")


def check_submission(db: Session, acct, f: dict) -> tuple[str, str]:
    """Everything but the music and the terms: (YouTube username, payment method), or ValueError with the reason."""
    show, tier = queues.show_state(db), f["tier"]
    if show["state"] != "open":
        raise ValueError("Submissions are closed right now.")
    if tier not in config.TIERS:           # (labels only: prices come from queues.tiers)
        raise ValueError("Please choose a queue option.")
    if tier not in queues.available_tiers(db):
        raise ValueError("Skip and Priority Skip are not available yet. Please choose the free queue.")
    if show["total_full"]:
        raise ValueError("The queue is full right now, so no new songs are being accepted. "
                         "Please try again after a few songs have played.")
    if tier == "free" and show["paid_only"]:
        if show["free_full"] and not show["paid_only_manual"]:
            raise ValueError("The free queue is full right now. Skip and Priority Skip are still open, "
                             "or try again after a few songs have played.")
        raise ValueError("Free submissions are paused right now. Paid options are still open.")
    if tier != "free" and not f["email"].strip():
        raise ValueError("An email address is required for paid options (for your receipt).")
    method = payments.check_method(f["pay_with"]) if tier != "free" else ""
    if not f["name"].strip():
        raise ValueError("Please enter your name.")
    yt = youtube.clean(f["youtube_username"])
    cap = queues.user_limit(db)
    if cap and queues.user_count(db, youtube.key(yt), acct.id if acct else 0) >= cap:
        raise ValueError(f"You already have {cap} song{'s' if cap != 1 else ''} in tonight's show, which is the most "
                         f"one person can have. Please try again at the next show, or ask the hosts "
                         f"if you need to change something.")
    if tier == "free":
        check_free_allowance(db, acct, youtube.key(yt))
    return yt, method


async def create_submission(request: Request, db: Session, acct, f: dict, yt: str, method: str, stored: str, original: str,
                            clean: bool, agreed: str, draft: dbmod.Draft | None) -> RedirectResponse:
    """Store a checked song and send the person to its page, or to pay. Uses up the saved draft it came from, if any."""
    price = queues.tiers(db)[f["tier"]]["price"]
    sub = Submission(
        submitter_name=f["name"].strip()[:120],
        submitter_email=f["email"].strip()[:254],
        user_id=acct.id if acct else 0,
        youtube_username=yt,
        youtube_key=youtube.key(yt),
        first_time=0 if youtube.seen_before(db, yt) else 1,
        title=f["title"].strip()[:200],
        artist=f["artist"].strip()[:200],
        note=f["note"].strip()[:2000],
        source_type=f["source_type"],
        url=f["url"],
        file_name=stored,
        original_filename=original,
        malware_checked=stored if clean else "",
        fetch_status=linkfetch.initial_status(f["url"])[0] if f["source_type"] == "link" else "",
        tier=f["tier"],
        price_cents=price,
        payment_status="pending" if price else "none",
        payment_method=method if price else "",
        terms_accepted_at=utcnow(),
        terms_version=agreed,
        show_id=shows.current_id(db),
    )
    if draft and not drafts.claim(db, draft):        # sent a moment ago by a second click
        db.rollback()
        return RedirectResponse("/my" if acct else "/", status_code=303)
    db.add(sub)
    db.flush()
    redirect = f"/s/{sub.edit_token}"
    if price:
        try:
            redirect = await run_in_threadpool(payments.start_checkout, sub)
        except Exception:
            log.exception("Could not start checkout")
            db.rollback()
            raise CheckoutFailed(
                f"{payments.METHOD_LABELS[method]} payment is unavailable right now. Please try again, or choose another way to pay."
                if len(payments.methods()) > 1 else
                "Payment is unavailable right now. Please try again, or pick the free option.")
    old_file = draft.file_name if draft else ""
    db.commit()
    if old_file and old_file != stored:
        remove_file(old_file)                          # they swapped the saved file for another, or for a link
    request.session.pop("draft", None)
    shield_jobs.enqueue(db, sub)      # screening starts immediately, before moderation
    return RedirectResponse(redirect, status_code=303)


EDITABLE = ("pending", "needs_edit", "approved")


def can_edit(db: Session, sub: Submission) -> bool:
    return (sub.status in EDITABLE and queues.show_state(db)["state"] != "ended"
            and sub.show_id == shows.current_id(db))


def get_by_token(db: Session, token: str) -> Submission:
    from sqlalchemy import select
    sub = db.scalars(select(Submission).where(Submission.edit_token == token)).first()
    if not sub or len(token) < 20:
        raise HTTPException(404)
    return sub


def _sub_marker(db: Session, sub: Submission) -> str:
    """A digest of everything the submitter's status page shows, so the page can tell when it has gone stale."""
    import hashlib
    basis = repr((sub.status, sub.payment_status, sub.tier, sub.price_cents, sub.moderator_note, sub.title, sub.artist,
                  str(sub.updated_at), sub.show_id == shows.current_id(db), can_edit(db, sub)))
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


@app.get("/s/{token}")
def my_submission(token: str, request: Request, db: Session = Depends(get_db)):
    sub = get_by_token(db, token)
    resp = templates.TemplateResponse(
        request, "submitted.html",
        {"sub": sub, "can_edit": can_edit(db, sub), "mark": _sub_marker(db, sub),
         "live": sub.status != "played",                            # a refused song can still be reinstated
         "venmo_due": _can_pay_venmo(sub),
         "old_show": sub.show_id != shows.current_id(db)})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/s/{token}/pulse")
def my_submission_pulse(token: str, db: Session = Depends(get_db)):
    """Lets the status page refresh itself when a moderator, the queue or a payment changes the submission.
    Returns only a digest (no names, titles or notes); the private link is what grants access, as for the page."""
    sub = get_by_token(db, token)
    return JSONResponse({"v": _sub_marker(db, sub)}, headers={"Cache-Control": "no-store"})


@app.get("/s/{token}/edit")
def edit_page(token: str, request: Request, db: Session = Depends(get_db)):
    sub = get_by_token(db, token)
    if not can_edit(db, sub):
        raise HTTPException(409, "This submission can no longer be edited.")
    return _edit_page(request, db, sub)


@app.post("/s/{token}/edit")
async def edit_submit(
    token: str, request: Request, db: Session = Depends(get_db),
    title: str = Form(""), artist: str = Form(""), note: str = Form(""),
    source_type: str = Form(...), url: str = Form(""), agree: str = Form(""), terms_version: str = Form(""),
    audio: UploadFile | None = File(None),
):
    too_soon = throttle_submission(request)
    sub = get_by_token(db, token)
    if too_soon and sub is not None:
        resp = _edit_page(request, db, sub, too_soon, 429)
        resp.headers["Retry-After"] = str(config.SUBMIT_MIN_INTERVAL_S)
        return resp
    if too_soon:
        raise HTTPException(429, too_soon, headers={"Retry-After": str(config.SUBMIT_MIN_INTERVAL_S)})
    if not can_edit(db, sub):
        raise HTTPException(409, "This submission can no longer be edited.")
    stored, original, clean = "", "", False
    old_file = sub.file_name
    try:
        agreed = check_terms(agree, terms_version, db)
        if source_type == "file" and audio is not None and audio.filename:
            stored, original, clean = await save_upload(audio, db)
        url, f_name, f_orig = source_fields(source_type, url, stored, original, sub)
    except ValueError as e:
        return _edit_page(request, db, sub, str(e), 400)
    sub.title, sub.artist, sub.note = title.strip()[:200], artist.strip()[:200], note.strip()[:2000]
    sub.source_type, sub.url, sub.file_name, sub.original_filename = source_type, url, f_name, f_orig
    if source_type == "link":
        sub.fetch_status, sub.fetch_note = linkfetch.initial_status(url)       # a (new) link gets checked afresh
    elif stored:
        sub.fetch_status, sub.fetch_note = "", ""                              # a new upload replaces any fetched file
    if f_name != old_file:
        malware.reset(sub, stored if clean else "")
    # Any edit goes back through moderation (and out of the queue if it was approved)
    sub.status, sub.approved_at, sub.moderator_note, sub.retitled_from = "pending", None, "", ""
    queues.unpromote(sub)
    sub.warning, sub.warning_note = 0, ""
    sub.edit_count += 1
    sub.updated_at = utcnow()
    sub.terms_accepted_at, sub.terms_version = utcnow(), agreed
    db.commit()
    if f_name and f_name != old_file:
        shield_jobs.enqueue(db, sub)  # new media => new screening (old result no longer applies)
    if old_file and old_file != f_name:
        remove_file(old_file)
    return RedirectResponse(f"/s/{sub.edit_token}?edited=1", status_code=303)


@app.get("/queue")
def public_queue(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "queue.html",
        {"now": queues.now_playing(db), "paid": queues.paid_queue(db),
         "free": queues.free_queue(db), "played": queues.recently_played(db),
         "show": queues.show_state(db), "show_name": shows.current(db).name},
    )


# ---------------------------------------------------------------- OBS overlay
def _public(s: Submission) -> dict:
    return {"id": s.id, "title": s.title or "Untitled", "artist": s.artist,
            "by": s.submitter_name, "tier": s.tier, "tier_label": s.tier_label, "warning": bool(s.warning)}


POPUP_WINDOW_S = 20


# Test alerts: held in memory only (never stored, never in the queue or exports) so the operator can
# check the alert overlay in OBS. Each lives for TEST_ALERT_S seconds, long enough for any poll to see it.
TEST_ALERT_S = 20
_test_alerts: list[dict] = []
_test_alert_seq = [0]


def _live_test_alerts() -> list[dict]:
    now = time.time()
    _test_alerts[:] = [a for a in _test_alerts if a["expires"] > now]
    return [{k: v for k, v in a.items() if k != "expires"} for a in _test_alerts]


@app.post("/operator/test-alert")
def operator_test_alert(tier: str = Form("skip"), me=Depends(require_operator)):
    """Send a fake Skip / Priority Skip popup to the alert overlay. Touches no submission."""
    if tier not in ("skip", "super"):
        raise HTTPException(400, "Unknown tier")
    _test_alert_seq[0] += 1
    _test_alerts.append({"id": -_test_alert_seq[0], "tier": tier, "by": "Test", "title": "This is a test alert",
                         "artist": "not a real submission", "age": 0, "expires": time.time() + TEST_ALERT_S})
    return RedirectResponse("/operator#controls", status_code=303)


@app.get("/overlay/data")
def overlay_data(db: Session = Depends(get_db)):
    """Public feed for the OBS overlay. Approved submissions only; no emails or links."""
    order = queues.upcoming(db)
    now = queues.now_playing(db)
    t = utcnow()
    # Paid songs approved moments ago -> the overlay announces them with a popup
    recent = [dict(_public(s), age=(t - s.approved_at).total_seconds())
              for s in order + ([now] if now else [])
              if s.tier != "free" and not s.promoted_by and s.approved_at and (t - s.approved_at).total_seconds() < POPUP_WINDOW_S]
    return JSONResponse(
        {"now": _public(now) if now else None,
         "next": [_public(x) for x in order[:10]],
         "paid_count": len(queues.paid_queue(db)), "free_count": len(queues.free_queue(db)),
         "show": queues.show_state(db), "popups": recent + _live_test_alerts()},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/overlay")
def overlay(request: Request):
    return templates.TemplateResponse(request, "overlay.html", {"default_view": "all"})


@app.get("/queueoverlay")
def queue_overlay(request: Request):
    """Short address for the queue-only overlay (same as /overlay?view=queue; the same options apply)."""
    return templates.TemplateResponse(request, "overlay.html", {"default_view": "queue"})


@app.get("/nowoverlay")
def now_overlay(request: Request):
    """Now-playing card only (with the flashing-lights warning and status chip); same as /overlay?view=now."""
    return templates.TemplateResponse(request, "overlay.html", {"default_view": "now"})


@app.get("/alertoverlay")
def alert_overlay(request: Request):
    """Skip / Priority Skip popup only; same as /overlay?view=alerts."""
    return templates.TemplateResponse(request, "overlay.html", {"default_view": "alerts"})


# ---------------------------------------------------------------- payments
def _mock_pay_guard(request: Request) -> None:
    """Fake payments are never available to the public internet, whatever the configuration."""
    if any(h in request.headers for h in accounts.CLOUDFLARE_HEADERS):
        raise HTTPException(404)


@app.get("/mock-pay/{sub_id}")
def mock_pay_page(sub_id: int, request: Request, db: Session = Depends(get_db)):
    _mock_pay_guard(request)
    if config.PAYMENT_MODE != "mock":
        raise HTTPException(404)
    return templates.TemplateResponse(
        request, "mock_pay.html", {"sub": get_sub(db, sub_id)}
    )


@app.post("/mock-pay/{sub_id}")
def mock_pay(sub_id: int, request: Request, db: Session = Depends(get_db)):
    _mock_pay_guard(request)
    if config.PAYMENT_MODE != "mock":
        raise HTTPException(404)
    sub = get_sub(db, sub_id)
    mark_paid(db, sub, "mock_pi")
    return RedirectResponse(f"/s/{sub.edit_token}?paid=1", status_code=303)


@app.post("/stripe/webhook")
async def stripe_webhook(request: Request, db: Session = Depends(get_db)):
    if not payments.stripe_webhook_on():
        raise HTTPException(404)
    payload = await request.body()
    try:
        event = payments.parse_webhook(payload, request.headers.get("stripe-signature", ""))
    except Exception:
        raise HTTPException(400, "Bad signature")
    if event["type"] in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        obj = event["data"]["object"]
        if obj.get("payment_status") == "paid":
            try:
                sub = db.get(Submission, int(obj["metadata"]["submission_id"]))
            except (KeyError, TypeError, ValueError):
                return {"ok": True}  # not one of ours
            if (sub and sub.stripe_session_id == obj["id"]
                    and obj.get("amount_total") == sub.price_cents
                    and obj.get("currency") == config.CURRENCY):
                mark_paid(db, sub, obj.get("payment_intent") or "")
            elif sub and sub.stripe_session_id == obj["id"] and sub.payment_status == "none":
                log.warning("submission %s was paid after it was approved as free: refund it in the Stripe dashboard", sub.id)
    return {"ok": True}


def _settle_paypal(db: Session, sub: Submission) -> str:
    """Finish an approved PayPal payment. Returns paid | declined | waiting; raises PayPalError if PayPal is unreachable."""
    if sub.payment_status != "pending":
        return "paid"
    result, capture = paypal.settle(sub)
    if result == "paid":
        db.refresh(sub)                       # the webhook may have got here at the same moment
        mark_paid(db, sub, paypal_capture=capture)
    return result


@app.get("/s/{token}/paypal")
def paypal_return(token: str, db: Session = Depends(get_db)):
    """PayPal sends the submitter back here after they approve. The order looked up is the one stored on the
    submission, never the one named in the address."""
    sub = get_by_token(db, token)
    if sub.payment_method in payments.VIA_PAYPAL and sub.payment_status == "pending":
        try:
            if _settle_paypal(db, sub) == "declined":     # their card or bank said no: PayPal lets them pick another
                if sub.payment_method == "venmo":
                    return RedirectResponse(f"/s/{sub.edit_token}/venmo?declined=1", status_code=303)
                return RedirectResponse(paypal.approval_url(sub.paypal_order_id), status_code=303)
        except paypal.PayPalError as e:                   # the webhook tries again
            log.warning("PayPal payment for submission #%s not finished yet: %s", sub.id, e)
    return RedirectResponse(f"/s/{sub.edit_token}?paid=1", status_code=303)


def _can_pay_venmo(sub: Submission) -> bool:
    return (sub.payment_method == "venmo" and sub.payment_status == "pending" and bool(sub.paypal_order_id)
            and sub.status not in ("rejected", "removed") and not sub.erased_at and paypal.venmo_enabled())


@app.get("/s/{token}/venmo")
def venmo_page(token: str, request: Request, declined: str = "", db: Session = Depends(get_db)):
    """The only page that loads a script from elsewhere (PayPal's Venmo button), so it alone gets a wider policy."""
    sub = get_by_token(db, token)
    if not _can_pay_venmo(sub):
        return RedirectResponse(f"/s/{sub.edit_token}", status_code=303)
    nonce = secrets.token_urlsafe(18)
    request.state.csp = paypal.venmo_policy(nonce)
    resp = templates.TemplateResponse(request, "venmo.html", {
        "sub": sub, "nonce": nonce, "sdk_url": paypal.venmo_script(), "sandbox": paypal.sandbox(), "declined": declined == "1"})
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "strict-origin"       # PayPal's script sees our address, never the private link
    return resp


@app.post("/s/{token}/venmo/switch")
def venmo_switch(token: str, db: Session = Depends(get_db)):
    """Pay for the same song with PayPal instead, for browsers where Venmo doesn't work. The Venmo order is forgotten;
    only the order stored on the song is ever charged, so it can't be paid twice."""
    sub = get_by_token(db, token)
    back = RedirectResponse(f"/s/{sub.edit_token}", status_code=303)
    if not _can_pay_venmo(sub):
        return back
    try:
        if _settle_paypal(db, sub) == "paid":               # they had already approved it in Venmo
            return back
        sub.payment_method = "paypal"
        url = paypal.create_order(sub)
        db.commit()
    except paypal.PayPalError as e:
        db.rollback()
        log.warning("PayPal payment for submission #%s could not start: %s", sub.id, e)
        return RedirectResponse(f"/s/{sub.edit_token}/venmo", status_code=303)
    return RedirectResponse(url, status_code=303)


@app.post("/paypal/webhook")
async def paypal_webhook(request: Request, db: Session = Depends(get_db)):
    """Only a prompt to go and look (see paypal.py), so there is no signature to check: PayPal's API is what is believed."""
    if not paypal.enabled():
        raise HTTPException(404)
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > 256 * 1024:
            raise HTTPException(413)
    try:
        event = json.loads(body)
    except ValueError:
        raise HTTPException(400, "Bad request")
    order_id = paypal.webhook_order_id(event) if isinstance(event, dict) else ""
    sub = db.scalars(select(Submission).where(Submission.paypal_order_id == order_id)).first() if order_id else None
    if sub is not None and sub.payment_status == "pending":
        try:
            await run_in_threadpool(_settle_paypal, db, sub)
        except paypal.PayPalError as e:
            log.warning("PayPal payment for submission #%s not finished yet: %s", sub.id, e)
            raise HTTPException(503, "Try again later")   # PayPal sends it again
    return {"ok": True}




# ---------------------------------------------------------------- admin
user_login_limiter = RateLimiter(5, 15 * 60)
LOGIN_ERROR = "Invalid username or password, or that account can't sign in from this network."


@app.get("/login")
def login_page(request: Request, social_note: str = "", db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "login.html", {"error": SOCIAL_NOTES.get(social_note), "social": social.providers(),
                                                            "saved": _saved(request, db), "tiers": queues.tiers(db)})


@app.get("/admin/login")
def login_page_legacy():
    return RedirectResponse("/login", status_code=303)


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    ip = client_ip(request)
    via_cf = any(h in request.headers for h in accounts.CLOUDFLARE_HEADERS)
    ua = request.headers.get("user-agent", "")

    def note(outcome: str, reason: str, account=None) -> None:
        accounts.record_login(db, username=accounts.normalize(username), outcome=outcome, reason=reason, ip=ip,
                              via_cloudflare=via_cf, account=account, user_agent=ua)
    try:
        login_limiter.check(ip)                   # per visitor address
        user_login_limiter.check(accounts.normalize(username)[:40])   # per account, against distributed guessing
    except HTTPException:
        note("failure", "rate_limited")
        raise
    user, reason, account = accounts.check_login(db, username, password)
    if user is not None and accounts.local_only(user.role) and not accounts.admin_access_ok(user, ip, request.headers):
        log.warning("%s login for %r refused from %s (not in ADMIN_ALLOWED_NETS / via Cloudflare / no certificate)", user.role,
                    user.username, ip)
        user, reason = None, "network_refused"    # same response as a wrong password: reveals nothing to the visitor
    if user is None:
        note("failure", reason, account)
        return templates.TemplateResponse(request, "login.html", {"error": LOGIN_ERROR, "social": social.providers(),
                                                                "saved": _saved(request, db), "tiers": queues.tiers(db)}, status_code=401)
    _start_session(request, user)
    user.last_login_at = utcnow()
    db.commit()
    note("success", "ok", user)
    return RedirectResponse(_after_login(request, db, "/home"), status_code=303)


def _start_session(request: Request, user: dbmod.User) -> None:
    draft = request.session.get("draft")
    request.session.clear()                       # fresh session on privilege change
    if draft:
        request.session["draft"] = draft          # the song they were sending when we asked them to log in
    request.session["uid"] = user.id
    request.session["pws"] = accounts.session_stamp(user)
    request.session["role"] = user.role           # cosmetic only (which header buttons to draw); never used to authorize


password_limiter = RateLimiter(5, 15 * 60)          # per account: a stolen session cannot be used to guess the password


def _password_page(request: Request, user, error: str = "", msg: str = "", status: int = 200):
    return templates.TemplateResponse(request, "password.html", {
        "me": user, "is_admin": user.role == "administrator", "can_operate": user.role in accounts.OPERATE_ROLES,
        "error": error, "msg": msg, "min_pw": accounts.MIN_PASSWORD, "has_pw": accounts.has_password(user)}, status_code=status)


@app.get("/account/password")
def password_page(request: Request, changed: str = "", user=Depends(require_user)):
    resp = _password_page(request, user, msg="Your password was changed." if changed == "1" else "")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/account/password")
def change_password(request: Request, current_password: str = Form(""), new_password: str = Form(""),
                    confirm_password: str = Form(""), db: Session = Depends(get_db), user=Depends(require_user)):
    """Any signed-in account changes its own password. The current password is required; the new one must meet the
    same rule as everywhere else. This session stays signed in; every other session of the account is ended."""
    password_limiter.check(str(user.id))
    if accounts.has_password(user) and not accounts.verify_password(current_password, user.password_hash):
        log.warning("%s gave the wrong current password when changing it", user.username)
        return _password_page(request, user, "Your current password is not right.", status=400)
    try:
        accounts.check_password(new_password)
        if new_password == current_password:
            raise ValueError("Please choose a password different from your current one.")
        if accounts.normalize(new_password) == user.username:
            raise ValueError("Your password can't be the same as your username.")
        if new_password != confirm_password:
            raise ValueError("The two new passwords don't match.")
    except ValueError as e:
        return _password_page(request, user, str(e), status=400)
    user.password_hash = accounts.hash_password(new_password)
    db.commit()
    request.session["pws"] = accounts.session_stamp(user)
    log.warning("%s changed their password (other sessions signed out)", user.username)
    return RedirectResponse("/account/password?changed=1", status_code=303)


@app.get("/home")
def home(user=Depends(require_user)):
    """Send each account to its own page: submitters to My songs, operators to the operator console, everyone else
    to moderation."""
    return RedirectResponse({"submitter": "/my", "operator": "/operator"}.get(user.role, "/admin"), status_code=303)


# ------------------------------------------------------------------ self-service accounts (submitters)
register_ip_limiter = RateLimiter(10, 60 * 60)      # sign-up attempts per visitor address
register_all_limiter = RateLimiter(200, 60 * 60)    # and overall, so a flood can't burn the server's CPU on password hashing
verify_limiter = RateLimiter(30, 10 * 60)
email_limiter = RateLimiter(3, 60 * 60)             # per account: confirmation emails (stops using us to mail someone)

MY_NOTES = {"retitled": "The title and artist were saved.",
            "retitled_review": "Saved. A moderator needs to OK the new wording, and then your song returns to its place in the queue.",
            "retitle_same": "Nothing was changed.",
            "retitle_late": "That song's title and artist can't be changed now.",
            "links": "Your links were saved.", "bademail": "That doesn't look like a valid email address.", "welcome": "Your account is ready. Songs you submit while signed in appear here, and you can edit them.",
            "connected": "Connected. You can now sign in that way too.", "disconnected": "Disconnected.",
            "sent": "We sent a confirmation link to your email address.",
            "saved": "Your email address was changed. We sent a confirmation link to the new address.",
            "toosoon": "A confirmation email was sent recently. Please check your inbox (and spam), or try again later.",
            "noemail": "Email isn't set up on this server, so no confirmation can be sent."}


def _register_page(request: Request, db: Session, error: str = "", form: dict | None = None, status: int = 200):
    saved = _saved(request, db)
    return templates.TemplateResponse(request, "register.html", {
        "saved": saved, "tiers": queues.tiers(db), "error": error, "form": form or ({"email": saved["email"]} if saved else {}), "min_pw": accounts.MIN_PASSWORD, "open": config.ALLOW_REGISTRATION,
        "email_on": notify.enabled(), "social": social.providers()}, status_code=status)


def _send_verification(background: BackgroundTasks, db: Session, user: dbmod.User) -> None:
    token = accounts.new_email_token(db, user)
    background.add_task(notify.send_verification, user.email, config.SHOW_NAME, user.username,
                        f"{config.BASE_URL}/verify/{token}")


@app.get("/register")
def register_page(request: Request, db: Session = Depends(get_db)):
    if optional_user(request, db):
        return RedirectResponse(_after_login(request, db, "/home"), status_code=303)
    return _register_page(request, db)


@app.post("/register")
def register(request: Request, background: BackgroundTasks, username: str = Form(""), email: str = Form(""),
             password: str = Form(""), confirm_password: str = Form(""), website: str = Form(""),
             db: Session = Depends(get_db)):
    """Anyone can create a submitter account (no administrator needed). The role is fixed here, never read from the
    form. Rate limited, with a hidden field that only bots fill in."""
    if not config.ALLOW_REGISTRATION:
        return _register_page(request, db, status=403)
    ip = client_ip(request)
    register_ip_limiter.check(ip)
    register_all_limiter.check("all")
    if website.strip():                                   # honeypot: pretend it worked, create nothing
        return RedirectResponse("/", status_code=303)
    form = {"username": username[:40], "email": email[:254]}
    try:
        if password != confirm_password:
            raise ValueError("The two passwords don't match.")
        user = accounts.register(db, username, password, email)
    except ValueError as e:
        return _register_page(request, db, str(e), form, 400)
    log.info("new submitter account %r registered", user.username)       # no address: the login log holds those
    accounts.record_login(db, username=user.username, outcome="success", reason="registered", ip=ip,
                          via_cloudflare=any(h in request.headers for h in accounts.CLOUDFLARE_HEADERS), account=user,
                          user_agent=request.headers.get("user-agent", ""))
    _start_session(request, user)
    user.last_login_at = utcnow()
    db.commit()
    if notify.enabled():
        _send_verification(background, db, user)
    return RedirectResponse(_after_login(request, db, "/my?note=welcome"), status_code=303)


# ------------------------------------------------------------------ Google / Apple / Facebook (submitters; see social.py)
social_limiter = RateLimiter(20, 10 * 60)           # per visitor address
SOCIAL_NOTES = {
    "cancelled": "Sign-in was cancelled. Nothing was changed.",
    "expired": "That sign-in took too long or was started in another browser. Please try again.",
    "failed": "That sign-in didn't work. Please try again, or use a username and password.",
    "unreachable": "We couldn't reach that sign-in service. Please try again in a moment.",
    "staff": "Staff accounts sign in with a username and password.",
    "disabled": "That account can't sign in. Please contact the hosts.",
    "closed": "Sign-up is closed right now. You can still submit a song without an account.",
    "taken": "That sign-in already belongs to a different account here.",
    "second": "Your account already has a different sign-in from that service. Disconnect it first.",
    "last": "That is your only way to sign in. Set a password first, then disconnect it."}


@app.get("/auth/{provider}")
def social_start(provider: str, request: Request, connect: str = "", db: Session = Depends(get_db)):
    if not social.enabled(provider):
        raise HTTPException(404)
    social_limiter.check(client_ip(request))
    if f"{request.url.scheme}://{request.headers.get('host', '')}" in config.EXTRA_ORIGINS:
        # The provider returns people to BASE_URL, where a cookie set on this other address would not be sent
        return RedirectResponse(config.BASE_URL + "/login", status_code=303)
    user = optional_user(request, db)
    if user is not None and (connect != "1" or user.role != "submitter"):
        return RedirectResponse("/home", status_code=303)
    url, cookie = social.begin(provider, user)
    resp = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    # Apple answers with a cross-site POST, and browsers only send a SameSite=None cookie with one of those
    secure = config.BASE_URL.startswith("https://")
    resp.set_cookie(social.COOKIE, cookie, max_age=social.STATE_MAX_AGE, path="/auth", httponly=True, secure=secure,
                    samesite="none" if provider == "apple" and secure else "lax")
    return resp


def _social_finish(provider: str, request: Request, background: BackgroundTasks, db: Session, code: str, state: str,
                   error: str, apple_user: str = "") -> RedirectResponse:
    if not social.enabled(provider):
        raise HTTPException(404)
    ip = client_ip(request)
    social_limiter.check(ip)
    account, linking = None, False

    def note(outcome: str, reason: str) -> None:
        accounts.record_login(db, username=account.username if account else "", outcome=outcome, reason=reason, ip=ip,
                              via_cloudflare=any(h in request.headers for h in accounts.CLOUDFLARE_HEADERS),
                              account=account, user_agent=request.headers.get("user-agent", ""))
    try:
        st = social.check_state(provider, request.cookies.get(social.COOKIE, ""), state)
        linking = "uid" in st
        if error or not code:
            raise social.SocialError("cancelled" if "denied" in error or "cancel" in error else "failed", "provider reported an error")
        prof = social.fetch_profile(provider, code, st, apple_user)
        if linking:
            account = db.get(dbmod.User, st["uid"])
            if account is None or not account.active or account.role != "submitter" or not hmac.compare_digest(
                    st["pws"], accounts.session_stamp(account)):
                raise social.SocialError("expired", "the account changed meanwhile")
            social.attach(db, account, prof)
            log.info("%s connected a %s sign-in", account.username, provider)
            to = "/my?note=connected"
        else:
            account, to = social.find(db, prof), "/home"
            if account is None:
                account = social.match_by_email(db, prof)
                if account is not None:
                    social.attach(db, account, prof)
                    log.info("%s sign-in attached to %s (same confirmed address)", provider, account.username)
            if account is None:
                if not config.ALLOW_REGISTRATION:
                    raise social.SocialError("closed")
                register_ip_limiter.check(ip)
                register_all_limiter.check("all")
                account, to = social.create(db, prof), "/my?note=welcome"
                log.info("new submitter account %r registered with %s", account.username, provider)
                if account.email and not account.email_verified and notify.enabled():
                    _send_verification(background, db, account)
            if account.role != "submitter":
                raise social.SocialError("staff")
            if not account.active:
                raise social.SocialError("disabled")
            _start_session(request, account)
            account.last_login_at = utcnow()
            db.commit()
            note("success", f"social_{provider}")
            to = _after_login(request, db, to)
        resp = RedirectResponse(to, status_code=303)
    except social.SocialError as e:
        db.rollback()
        log.info("%s sign-in refused: %s (%s)", provider, e.code, e)
        if e.code in ("staff", "disabled"):
            note("failure", "social_staff" if e.code == "staff" else "social_disabled")
        resp = RedirectResponse(f"/my?note={e.code}" if linking else f"/login?social_note={e.code}", status_code=303)
    resp.delete_cookie(social.COOKIE, path="/auth")
    resp.headers["Cache-Control"], resp.headers["Referrer-Policy"] = "no-store", "no-referrer"
    return resp


@app.get("/auth/{provider}/callback")
def social_callback(provider: str, request: Request, background: BackgroundTasks, code: str = "", state: str = "",
                    error: str = "", db: Session = Depends(get_db)):
    return _social_finish(provider, request, background, db, code, state, error)


@app.post("/auth/apple/callback")
def apple_callback(request: Request, background: BackgroundTasks, code: str = Form(""), state: str = Form(""),
                   error: str = Form(""), user: str = Form(""), db: Session = Depends(get_db)):
    """Apple's cross-site form POST. The signed one-time cookie checked in _social_finish takes the place of the Origin check."""
    return _social_finish("apple", request, background, db, code, state, error, user[:2000])


@app.post("/my/social/{provider}/disconnect")
def social_disconnect(provider: str, request: Request, db: Session = Depends(get_db), user=Depends(require_user)):
    if provider not in social.LABELS:
        raise HTTPException(404)
    audit_detail(request, social.LABELS[provider])
    try:
        social.disconnect(db, user, provider)
    except social.SocialError as e:
        return RedirectResponse(f"/my?note={e.code}", status_code=303)
    return RedirectResponse("/my?note=disconnected", status_code=303)


@app.get("/verify/{token}")
def verify_email_link(token: str, request: Request, db: Session = Depends(get_db)):
    """The link in the confirmation email. One use; the token is only ever stored as a hash."""
    verify_limiter.check(client_ip(request))
    user = accounts.verify_email(db, token)
    resp = templates.TemplateResponse(request, "verified.html", {"ok": user is not None},
                                      status_code=200 if user else 400)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@app.get("/my")
def my_songs(request: Request, db: Session = Depends(get_db), user=Depends(require_user), note: str = ""):
    """The signed-in person's own songs, with a link to edit each one that can still be edited."""
    return _my_page(request, db, user, note)


def _my_page(request: Request, db: Session, user, note: str = "", links: dict | None = None, link_errors: dict | None = None):
    rows = list(db.scalars(select(Submission).where(Submission.user_id == user.id).order_by(Submission.id.desc()).limit(200)))
    resp = templates.TemplateResponse(request, "my.html", {
        "me": user, "items": [(s, can_edit(db, s), can_retitle(db, s)) for s in rows], "note": MY_NOTES.get(note) or SOCIAL_NOTES.get(note, ""),
        "social": [(p, name, p in social.connected(db, user)) for p, name in social.LABELS.items()
                   if social.enabled(p) or p in social.connected(db, user)] if user.role == "submitter" else [],
        "email_on": notify.enabled(), "is_admin": user.role == "administrator",
        "sites": profile_links.SITES, "others": profile_links.OTHERS, "link_errors": link_errors or {},
        "links": profile_links.load(user) if links is None else links,
        "can_operate": user.role in accounts.OPERATE_ROLES}, status_code=400 if link_errors else 200)
    resp.headers["Cache-Control"] = "no-store"
    return resp


RETITLE = ("pending", "approved", "held")           # sent back: "Fix and resubmit" covers it; on air, played or refused: too late
retitle_limiter = RateLimiter(20, 10 * 60)          # per account


def can_retitle(db: Session, sub: Submission) -> bool:
    if sub.status == "held":
        return not sub.erased_at
    return sub.status in RETITLE and can_edit(db, sub)


@app.post("/my/songs/{sub_id}/title")
def my_retitle(sub_id: int, request: Request, title: str = Form(""), artist: str = Form(""),
               db: Session = Depends(get_db), user=Depends(require_user)):
    """A signed-in submitter corrects only the title and artist of their own song. The music, payment, screening and any
    flashing-lights warning stay. The words appear on stream, so an approved song needs a moderator's OK again, but it
    keeps its place in the queue, and the moderator is told that nothing else changed."""
    sub = db.get(Submission, sub_id)
    if sub is None or not sub.user_id or sub.user_id != user.id:
        raise HTTPException(404)                             # the same answer whether it exists or is someone else's
    retitle_limiter.check(str(user.id))
    title, artist = " ".join(title.split())[:200], " ".join(artist.split())[:200]
    if not can_retitle(db, sub):
        return RedirectResponse("/my?note=retitle_late", status_code=303)
    if (title, artist) == (sub.title, sub.artist):
        return RedirectResponse("/my?note=retitle_same", status_code=303)
    old = f"{sub.title or 'Untitled'} / {sub.artist or 'no artist'}"
    audit_detail(request, f"title/artist was {old[:130]} now {title[:60]} / {artist[:60]}")
    approved = (sub.held_status or "approved" if sub.status == "held" else sub.status) == "approved"
    if approved:
        at = sub.approved_at
        queues.back_to_moderation_keeping_place(sub)
        sub.approved_at, sub.retitled_from = at, old         # approving it again is not a new arrival (no second alert)
    sub.title, sub.artist = title, artist
    sub.edit_count += 1
    sub.updated_at = utcnow()
    db.commit()
    return RedirectResponse("/my?note=" + ("retitled_review" if approved else "retitled"), status_code=303)


links_limiter = RateLimiter(20, 60 * 60)            # per account: "other" links are looked up on an outside service


@app.post("/my/links")
def my_links(request: Request, db: Session = Depends(get_db), user=Depends(require_user), facebook: str = Form(""),
             suno: str = Form(""), x: str = Form(""), bandlab: str = Form(""), bandcamp: str = Form(""), soundcloud: str = Form(""),
             instagram: str = Form(""), other1: str = Form(""), other1_label: str = Form(""), other2: str = Form(""),
             other2_label: str = Form("")):
    """Save the profile links, all or none: with a mistake in one, the form comes back as typed with the reason beside it."""
    form = dict(facebook=facebook, suno=suno, x=x, bandlab=bandlab, bandcamp=bandcamp, soundcloud=soundcloud, instagram=instagram,
                other1=other1, other1_label=other1_label, other2=other2, other2_label=other2_label)
    links_limiter.check(str(user.id))
    values, errors = profile_links.check_form(form, profile_links.load(user))
    if errors:
        return _my_page(request, db, user, links=form, link_errors=errors)
    user.links_json = profile_links.dump(values)
    db.commit()
    return RedirectResponse("/my?note=links", status_code=303)


@app.post("/my/email")
def my_change_email(request: Request, background: BackgroundTasks, email: str = Form(""),
                    db: Session = Depends(get_db), user=Depends(require_user)):
    email = email.strip()
    if not notify.valid_address(email):
        return RedirectResponse("/my?note=bademail", status_code=303)
    user.email, user.email_verified, user.email_token_hash, user.email_token_at = email, 0, "", None
    db.commit()
    if not notify.enabled():
        return RedirectResponse("/my?note=noemail", status_code=303)
    email_limiter.check(str(user.id))
    _send_verification(background, db, user)
    return RedirectResponse("/my?note=saved", status_code=303)


@app.post("/my/verify-email")
def my_resend_verification(background: BackgroundTasks, db: Session = Depends(get_db), user=Depends(require_user)):
    if user.email_verified or not user.email:
        return RedirectResponse("/my", status_code=303)
    if not notify.enabled():
        return RedirectResponse("/my?note=noemail", status_code=303)
    from datetime import timedelta
    if user.email_token_at and utcnow() - user.email_token_at < timedelta(minutes=5):
        return RedirectResponse("/my?note=toosoon", status_code=303)
    email_limiter.check(str(user.id))
    _send_verification(background, db, user)
    return RedirectResponse("/my?note=sent", status_code=303)


@app.post("/logout")
@app.post("/admin/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    uid = request.session.get("uid")
    if uid:
        request.state.user = db.get(dbmod.User, uid)          # for the audit trail
    request.session.clear()
    return RedirectResponse("/", status_code=303)


# ---- user management (administrators only)
test_email_limiter = RateLimiter(5, 60 * 60)                      # a few test sends an hour: this must not become a mail cannon


@app.post("/admin/users/test-email")
def send_test_email(request: Request, to: str = Form(""), me=Depends(require_admin)):
    """Administrators only: send one fixed test message to the address typed, and report how it went."""
    test_email_limiter.check(f"{me.id}")
    ok, text = notify.send_test(to, config.SHOW_NAME, me.username)
    audit_detail(request, "test email accepted by the mail server" if ok else f"test email failed: {text[:120]}")
    return RedirectResponse(f"/admin/users?{'msg' if ok else 'error'}={quote(text)}#email", status_code=303)


@app.get("/admin/users")
def users_page(request: Request, db: Session = Depends(get_db), me=Depends(require_admin), error: str = "", msg: str = ""):
    from sqlalchemy import func
    U = dbmod.User
    staff = list(db.scalars(select(U).where(U.role != "submitter").order_by(U.id)))
    subs = list(db.scalars(select(U).where(U.role == "submitter").order_by(U.id.desc()).limit(100)))
    count = db.scalar(select(func.count()).select_from(U).where(U.role == "submitter")) or 0
    mail = {"on": notify.enabled(), "host": config.SMTP_HOST, "port": config.SMTP_PORT, "security": config.SMTP_SECURITY,
            "from": notify.from_address(), "user": bool(config.SMTP_USER)}
    return templates.TemplateResponse(request, "users.html", {"staff": staff, "submitters": subs, "submitter_count": count,
                                                              "social": {u.id: [social.LABELS[p] for p in social.connected(db, u)] for u in staff + subs},
                                                              "links": {u.id: profile_links.shown(u) for u in staff + subs},
                                                              "me": me, "error": error[:300], "msg": msg[:300], "mail": mail,
                                                              "min_pw": accounts.MIN_PASSWORD})


AUDIT_PAGE = 100


@app.get("/admin/audit")
def audit_page(request: Request, user: str = "", action: str = "", outcome: str = "", q: str = "", page: int = 1,
               db: Session = Depends(get_db), me=Depends(require_admin)):
    """Which user did what (administrators only, local network only). Read-only."""
    from datetime import timedelta
    from sqlalchemy import func, select
    A = dbmod.AuditEntry
    base = select(A)
    if user:
        base = base.where(A.username == user[:40])
    if action in audit.LABELS:
        base = base.where(A.action == action)
    if outcome in ("done", "refused"):
        base = base.where(A.outcome == outcome)
    q = q.strip()[:60]
    if q:
        like = f"%{q.lower().replace('%', '').replace('_', '')}%"
        base = base.where(func.lower(A.target).like(like) | func.lower(A.detail).like(like) | A.ip.like(like))
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    pages = max(1, -(-total // AUDIT_PAGE))
    page = min(max(1, page), pages)
    rows = list(db.scalars(base.order_by(A.id.desc()).offset((page - 1) * AUDIT_PAGE).limit(AUDIT_PAGE)))
    names = [r for (r,) in db.execute(select(A.username).distinct().order_by(A.username)) if r]
    day = db.scalar(select(func.count()).select_from(A).where(A.at >= dbmod.utcnow() - timedelta(hours=24))) or 0
    resp = templates.TemplateResponse(request, "audit.html", {
        "me": me, "is_admin": True, "rows": rows, "labels": audit.LABELS, "names": names, "user": user, "action": action,
        "outcome": outcome, "q": q, "page": page, "pages": pages, "total": total, "day": day, "keep_days": audit.KEEP_DAYS})
    resp.headers["Cache-Control"] = "no-store"
    return resp


REASONS = {"ok": "Signed in", "unknown_user": "No such account", "bad_password": "Wrong password",
           "disabled": "Account disabled (right password)", "network_refused": "Refused: a local-network-only account signed in from outside",
           "rate_limited": "Blocked: too many attempts", "registered": "Created an account",
           "social_google": "Signed in with Google", "social_apple": "Signed in with Apple",
           "social_facebook": "Signed in with Facebook", "social_disabled": "Account disabled (Google/Apple/Facebook)",
           "social_staff": "Refused: staff accounts must use their password"}
LOG_PAGE = 100


@app.get("/admin/logins")
def login_log(request: Request, show: str = "all", q: str = "", page: int = 1, db: Session = Depends(get_db),
              me=Depends(require_admin)):
    """Who tried to sign in, from where, and what happened (administrators only, local network only)."""
    from datetime import timedelta
    from sqlalchemy import func, select
    L = dbmod.LoginAttempt
    base = select(L)
    if show == "failed":
        base = base.where(L.outcome == "failure")
    elif show == "success":
        base = base.where(L.outcome == "success")
    q = q.strip()[:60]
    if q:
        like = f"%{q.lower().replace('%', '').replace('_', '')}%"
        base = base.where(func.lower(L.username).like(like) | L.ip.like(like))
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    pages = max(1, -(-total // LOG_PAGE))
    page = min(max(1, page), pages)
    rows = list(db.scalars(base.order_by(L.id.desc()).offset((page - 1) * LOG_PAGE).limit(LOG_PAGE)))
    since = dbmod.utcnow() - timedelta(hours=24)
    day = dict(db.execute(select(L.outcome, func.count()).where(L.at >= since).group_by(L.outcome)).all())
    resp = templates.TemplateResponse(request, "logins.html", {
        "me": me, "is_admin": True, "rows": rows, "show": show if show in ("failed", "success") else "all", "q": q,
        "page": page, "pages": pages, "total": total, "reasons": REASONS,
        "ok24": day.get("success", 0), "fail24": day.get("failure", 0), "keep_days": accounts.LOG_KEEP_DAYS})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _users_back(err: str = "") -> RedirectResponse:
    from urllib.parse import quote
    return RedirectResponse("/admin/users" + (f"?error={quote(err)}" if err else ""), status_code=303)


@app.post("/admin/users/create")
def users_create(request: Request, username: str = Form(...), password: str = Form(...), role: str = Form(...),
                 db: Session = Depends(get_db), me=Depends(require_admin)):
    audit_detail(request, f"new user {accounts.normalize(username)[:40]!r} as {role[:20]}")      # never the password
    try:
        accounts.create_user(db, username, password, role)
    except ValueError as e:
        return _users_back(str(e))
    return _users_back()


@app.post("/admin/users/{uid}/update")
def users_update(request: Request, background: BackgroundTasks, uid: int, action: str = Form(...), value: str = Form(""),
                 db: Session = Depends(get_db), me=Depends(require_admin)):
    # what changed, never the new password itself (and no email addresses either)
    audit_detail(request, {"password": "password reset", "role": f"role -> {value[:20]}", "rename": f"renamed to {value[:40]!r}",
                           "disable": "disabled", "enable": "enabled", "email": "email changed" if value.strip() else "email cleared",
                           "email_confirm": "email marked confirmed", "email_send": "confirmation link sent",
                           "links_clear": "profile links removed"}.get(action, action[:20]))
    u = db.get(dbmod.User, uid)
    if u is None:
        raise HTTPException(404)
    was_admin = u.role == "administrator" and u.active
    try:
        if action == "password":
            u.password_hash = accounts.hash_password(accounts.check_password(value))
        elif action == "role":
            if value not in accounts.ROLES:
                raise ValueError("Unknown role.")
            u.role = value
        elif action == "rename":
            accounts.rename_user(db, u, value)
        elif action == "disable":
            u.active = 0
        elif action == "enable":
            u.active = 1
        elif action == "email":
            addr = value.strip()
            if addr and not notify.valid_address(addr):
                raise ValueError("That doesn't look like a valid email address.")
            # a changed address must be confirmed again; a cleared one means no notices go out
            u.email, u.email_verified, u.email_token_hash, u.email_token_at = addr, 0, "", None
        elif action == "email_confirm":
            if not u.email:
                raise ValueError("There is no email address to confirm.")
            u.email_verified = 1                                     # the administrator vouches for it (audited)
            u.email_token_hash, u.email_token_at = "", None
        elif action == "links_clear":
            u.links_json = ""
        elif action == "email_send":
            if not u.email or u.email_verified:
                raise ValueError("There is no unconfirmed email address to send a link to.")
            if not notify.enabled():
                raise ValueError("Email isn't set up, so no link can be sent.")
            email_limiter.check(str(u.id))
            _send_verification(background, db, u)
        else:
            raise HTTPException(400, "Unknown action")
        if was_admin and not (u.role == "administrator" and u.active) and accounts.active_admins(db) <= 1:
            db.rollback()
            raise ValueError("There must be at least one active administrator.")
        if u.id == me.id and not u.active:
            db.rollback()
            raise ValueError("You cannot disable your own account.")
    except ValueError as e:
        db.rollback()
        return _users_back(str(e))
    db.commit()
    return _users_back()


@app.post("/admin/users/{uid}/delete")
def users_delete(uid: int, db: Session = Depends(get_db), me=Depends(require_admin)):
    u = db.get(dbmod.User, uid)
    if u is None:
        raise HTTPException(404)
    try:
        accounts.check_can_delete(db, u, me)
    except ValueError as e:
        return _users_back(str(e))
    log.warning("user %r (%s) deleted by %r", u.username, u.role, me.username)
    erase.release_songs(db, u.id)                   # same reason as the next line: account numbers get used again
    social.forget(db, u.id)                         # or a later account that got the same id would inherit the sign-in
    db.delete(u)
    db.commit()
    return _users_back()


def _erase_page(request: Request, *, q: str = "", user=None, songs=(), searched: bool = False, error: str = "", msg: str = "",
                status: int = 200):
    return templates.TemplateResponse(request, "erase.html", {"q": q, "user": user, "songs": songs, "searched": searched,
                                                              "error": error, "msg": msg}, status_code=status,
                                      headers={"Cache-Control": "no-store"})


@app.get("/admin/erase")
def erase_page(request: Request, uid: int = 0, done: int = -1, db: Session = Depends(get_db), me=Depends(require_admin)):
    user = db.get(dbmod.User, uid) if uid else None
    if user is not None and user.role != "submitter":
        return _erase_page(request, error="Staff accounts can't be erased here. Set the role to submitter first.")
    msg = f"Done. The account (if there was one) and {done} song{'' if done == 1 else 's'} were erased." if done >= 0 else ""
    return _erase_page(request, user=user, songs=erase.find_songs(db, user) if user else [], searched=user is not None, msg=msg)


@app.post("/admin/erase/find")
def erase_find(request: Request, q: str = Form(...), db: Session = Depends(get_db), me=Depends(require_admin)):
    """A POST so that the name or address looked for never ends up in the access log."""
    q = q.strip()[:254]
    user = erase.find_account(db, q)
    return _erase_page(request, q=q, user=user, songs=erase.find_songs(db, user, q), searched=True)


@app.post("/admin/erase")
def erase_person(request: Request, uid: int = Form(0), username: str = Form(""), sub: list[int] = Form([]), confirm: str = Form(""),
                 db: Session = Depends(get_db), me=Depends(require_admin)):
    ids = sorted(set(sub))[:1000]
    audit_detail(request, f"account #{uid or '-'}, {len(ids)} song(s): {', '.join(f'#{i}' for i in ids)}")    # numbers only
    user = db.get(dbmod.User, uid) if uid else None
    songs = [s for s in (db.get(Submission, i) for i in ids) if s is not None and not s.erased_at]

    def again(why: str, status: int = 400):
        return _erase_page(request, user=user, songs=erase.find_songs(db, user) if user else [], searched=user is not None,
                           error=why, status=status)
    if uid and (user is None or user.username != username):
        user = None
        return again("That account changed or was already deleted. Please look it up again. Nothing was changed.", 409)
    if not erase.valid_confirmation(confirm):
        return again("Type ERASE to confirm. Nothing was changed.")
    if user is None and not songs:
        return again("Tick at least one song. Nothing was changed.")
    try:
        n = erase.erase(db, user, songs)
    except ValueError as e:
        db.rollback()
        return again(str(e), 409)
    log.warning("personal data erased on request by %s: account #%s, %d song(s)", me.username, uid or "-", n)
    return RedirectResponse(f"/admin/erase?done={n}", status_code=303)


@app.get("/admin/pulse")
def admin_pulse(db: Session = Depends(get_db), me=Depends(require_mod)):
    """For the moderator page's self-refresh: a digest that changes whenever tonight's queue changes. No song details."""
    return JSONResponse({"v": queues.fingerprint(db)}, headers={"Cache-Control": "no-store"})


@app.get("/admin", dependencies=[Depends(require_mod)])
def admin_home(request: Request, db: Session = Depends(get_db), me=Depends(require_mod), ok: str = "", error: str = ""):
    ctx = {"pulse": queues.fingerprint(db), "ok": ok[:200], "error": error[:200], "me": me, "is_admin": me.role == "administrator", "can_operate": me.role in accounts.OPERATE_ROLES,
           "cur_show": shows.current(db), "pub": tunnel.view(db), "pending": queues.moderation_queue(db), "awaiting": queues.awaiting_edit(db),
           "paid": queues.paid_queue(db), "free": queues.free_queue(db),
           "now": queues.now_playing(db), "upnext": (queues.upcoming(db) or [None])[0],
           "played": queues.recently_played(db), "show": queues.show_state(db),
           "refused": queues.refused_and_removed(db, refunds_elsewhere=me.role == "administrator"),
           "held": queues.held_here(db), "held_total": shows.held_count(db),
           "shuffle_ago": _shuffle_ago(db)}
    subs = (ctx["pending"] + ctx["awaiting"] + ctx["paid"] + ctx["free"] + ctx["played"]
            + [x for x in (ctx["now"],) if x] + ctx["refused"] + ctx["held"])
    ctx["shield"] = shield_rows(db, subs)
    ctx["prot"] = shield_auth.protection_status(db)
    owners = {x.user_id for x in subs if x.user_id}
    ctx["profile"] = {u.id: profile_links.shown(u) for u in db.scalars(select(dbmod.User).where(dbmod.User.id.in_(owners)))}
    return templates.TemplateResponse(request, "admin.html", ctx)


def back() -> RedirectResponse:
    return RedirectResponse("/admin", status_code=303)


def _now_audio(db: Session, now) -> bool:
    """Can the song on air be played as audio in this browser? Same ChaosShield decision the OBS player uses
    (the original video is never offered, only its audio track or an audio file)."""
    return bool(now is not None and shield_auth.decide(db, now, "broadcast").audio)


@app.get("/operator/{sub_id}/audio", dependencies=[Depends(require_operator)])
def operator_audio(sub_id: int, db: Session = Depends(get_db)):
    """AUDIO ONLY, and only for the song that is on air: lets the operator console play it in the browser.
    Operators get no other uploads, and never the video: this is ChaosShield's 'broadcast' decision, re-checked
    on every request (including range requests), exactly as for the OBS player."""
    sub = get_sub(db, sub_id)
    if sub.status != "playing":
        raise HTTPException(409, "Only the song on air can be played here")
    d = shield_auth.decide(db, sub, "broadcast")
    if not d.audio or d.audio_path is None:
        raise HTTPException(403, d.reason or "No authorized audio for this song")
    return FileResponse(d.audio_path, media_type=_media_type(d.audio_path), headers={"Cache-Control": "no-store"})


@app.get("/operator")
def operator_console(request: Request, db: Session = Depends(get_db), me=Depends(require_operator), error: str = "",
                     msg: str = "", ok: str = ""):
    """Run the show: now playing, next track, queue controls and the safety stop. No links or moderator notes."""
    queues.ensure_playing(db)                    # also picks up songs whose screening finished since the last look
    paid, free = queues.paid_queue(db), queues.free_queue(db)
    now = queues.now_playing(db)
    upnext = (queues.upcoming(db) or [None])[0]
    pending = queues.moderation_queue(db)
    prev = queues.previous_song(db)
    rows = shield_rows(db, paid + free + ([now] if now else []))
    return templates.TemplateResponse(request, "operator.html", {
        "me": me, "is_admin": me.role == "administrator", "cur_show": shows.current(db),
        "show": queues.show_state(db), "totals": queues.skip_totals(db), "shuffle_ago": _shuffle_ago(db), "error": error[:200],
        "ok": ok[:200],
        "now": now, "upnext": upnext, "prev": prev, "paid": paid, "free": free, "msg": msg[:200],
        "held": queues.held_here(db), "held_total": shows.held_count(db), "autostart_hold": queues.autostart_held(db),
        "refused": queues.refused_and_removed(db), "played": queues.recently_played(db),
        "link_playback": queues.link_playback_allowed(db), "now_audio": _now_audio(db, now),
        "pending_count": len(pending), "shield": rows, "prot": shield_auth.protection_status(db),
        "enforce": config.SHIELD_ENFORCE, "labels": SHIELD_LABELS})


@app.get("/operator/lite")
def operator_lite(request: Request, msg: str = "", info: str = "1", db: Session = Depends(get_db),
                  me=Depends(require_operator)):
    """Previous / Play / Next only, for a browser window that is shown on stream. It carries nothing sensitive:
    no names, emails, notes, usernames or song links (Play goes through a redirect, the address is never in the page),
    no navigation and no account name. The submitter's own social media links are shown as text, on purpose. Same login, role and local-network rules as the operator console."""
    queues.ensure_playing(db)
    now = queues.now_playing(db)
    upnext = (queues.upcoming(db) or [None])[0]
    owner = db.get(dbmod.User, now.user_id) if now and now.user_id else None
    resp = templates.TemplateResponse(request, "operator_lite.html", {
        "guest": owner is None, "links": profile_links.on_stream(owner) if owner else [],
        "now": now, "upnext": upnext, "prev": queues.previous_song(db),
        "link_playback": queues.link_playback_allowed(db), "now_audio": _now_audio(db, now), "msg": msg[:200], "info": info != "0",
        "waiting": queues.autostart_held(db) and now is None and upnext is not None,
        "ended": queues.show_state(db)["state"] == "ended"})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _approve(db: Session, sub: Submission, warn: str, warning_note: str, me, picture: str = "") -> None:
    """picture: the SHA-256 of the video the moderator was asked about. While ChaosShield is off, approving a song approves
    that video's picture too. It counts only if it is still the song's file."""
    if picture and not shield_auth.review_problem(db, sub) and not shield_jobs.is_on(db) \
            and picture == shield_jobs.current_screening(db, sub).media_sha256:
        sub.video_ok_sha, sub.video_ok_by = picture, me.username[:80]
    sub.status = "approved"
    if not (sub.retitled_from and sub.approved_at):          # only its title changed: same place, and no second alert
        sub.approved_at = utcnow()
        sub.shuffle_key = random.random()
    sub.retitled_from = ""
    if warn == "1":
        sub.warning, sub.warning_note = 1, " ".join(warning_note.split())[:200]
    db.commit()
    queues.ensure_playing(db)                    # first song of the show: straight into the now-playing slot


@app.post("/admin/{sub_id}/approve")
def approve(sub_id: int, warn: str = Form(""), warning_note: str = Form(""), picture: str = Form(""), db: Session = Depends(get_db),
            me=Depends(require_mod)):
    """warn=1 approves WITH a flashing-lights warning shown to the operator (and on the public queue/overlay)."""
    sub = get_sub(db, sub_id)
    if sub.status != "pending":
        raise HTTPException(409, "Not awaiting moderation")
    if sub.price_cents and sub.payment_status not in ("paid", "refunded"):    # refunded: reinstated as a free song
        raise HTTPException(409, "Payment has not been received for this submission")
    _approve(db, sub, warn, warning_note, me, picture)
    return back()


@app.post("/admin/{sub_id}/approve-free")
def approve_free(sub_id: int, request: Request, warn: str = Form(""), warning_note: str = Form(""), picture: str = Form(""), db: Session = Depends(get_db),
                 me=Depends(require_mod)):
    """A skip whose payment never arrived (it failed, or they paid some other way): approve it as a free song, which can
    then be moved like any other. Its unfinished checkout is closed, so it can't be charged afterwards."""
    sub = get_sub(db, sub_id)
    if sub.status != "pending" or not sub.price_cents or sub.payment_status != "pending":
        return _console_back("/admin", "That song isn't waiting for a payment any more. Please look at it again.", False)
    checkout = payments.cancel_checkout(sub)
    db.refresh(sub)                                  # the payment may have arrived just now
    if checkout == "paid" or sub.payment_status != "pending" or sub.status != "pending":
        audit_detail(request, "not changed: the payment had arrived")
        return _console_back("/admin", "The payment has just arrived, so this is still a paid skip. Give it a few seconds, then approve it as usual.", False)
    was = f"{sub.tier_label}, {sub.price_cents / 100:.2f} never received"
    sub.tier, sub.price_cents, sub.payment_status = "free", 0, "none"
    _approve(db, sub, warn, warning_note, me, picture)
    audit_detail(request, was + ("; its Stripe checkout could not be closed" if checkout == "unknown" else ""))
    log.info("%s approved submission %s as free (%s)", me.username, sub.id, was)
    note = " Stripe didn't confirm that the old payment page is closed: check there later for a late payment." if checkout == "unknown" else ""
    return _console_back("/admin", f"Approved \u201c{sub.title or 'Untitled'}\u201d as a free song. Use \u201cTo paid\u201d to move it up.{note}", True)


@app.post("/admin/{sub_id}/warning", dependencies=[Depends(require_mod)])
def set_warning(sub_id: int, action: str = Form(...), warning_note: str = Form(""), db: Session = Depends(get_db)):
    """Add, update or clear the flashing-lights warning on a submission that is still in the current show."""
    sub = get_sub(db, sub_id)
    if sub.show_id != shows.current_id(db) or sub.status not in ("pending", "approved", "playing"):
        raise HTTPException(409, "This submission can't be changed")
    if action == "set":
        sub.warning, sub.warning_note = 1, " ".join(warning_note.split())[:200]
    elif action == "clear":
        sub.warning, sub.warning_note = 0, ""
    else:
        raise HTTPException(400, "Unknown action")
    db.commit()
    return back()


@app.post("/admin/{sub_id}/send-back", dependencies=[Depends(require_mod)])
def send_back(sub_id: int, background: BackgroundTasks, reason: str = Form(""), db: Session = Depends(get_db)):
    """Ask a signed-in submitter to fix and resubmit instead of rejecting outright. Only submissions made while signed
    in can be sent back (a guest has no account to reach); the request shows on My songs and the status page, and a
    confirmed email address is also told, if email is set up."""
    sub = get_sub(db, sub_id)
    if sub.status not in ("pending", "approved"):
        raise HTTPException(409, "Cannot send this submission back")
    if not sub.user_id:
        raise HTTPException(409, "A guest submission has no account to send it back to. Reject it with a note, or approve it.")
    if not reason.strip():
        raise HTTPException(400, "Please tell the submitter what to change")
    return _do_send_back(db, sub, reason, background)


ASK_AUDIO_TEXT = ("We can't check links to video sites for flashing images, and that matters for our host. Please send "
                  "an audio file instead (MP3, M4A, WAV, FLAC or OGG): it is the quickest and is always safe to play. "
                  "A video file also works, but it has to pass our screening first. On the edit page choose the file "
                  "option and upload it. Thank you!")
ASK_AUDIO_GUEST_NOTE = "Please submit again with an audio file instead of a link (MP3, M4A, WAV, FLAC or OGG). " \
                       "A video file also works but has to pass our screening first. Thank you!"


@app.post("/admin/{sub_id}/ask-audio", dependencies=[Depends(require_mod)])
def ask_for_audio(sub_id: int, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    """One click for a submitted link: ask for an audio file (or a video file, which is screened) instead. A signed-in
    submitter is sent the request like any send-back (My songs, plus email if they have a confirmed address). A guest
    has no account to reach, so the song is rejected with the same request as its note, visible on their status page."""
    sub = get_sub(db, sub_id)
    if sub.source_type != "link":
        raise HTTPException(409, "Only a link can be swapped for a file")
    if sub.status not in ("pending", "approved", "needs_edit"):
        raise HTTPException(409, "Cannot ask this submission for a file")
    if sub.user_id and sub.status != "needs_edit":
        audit_detail(request, "asked for an audio file (signed-in submitter)")
        return _do_send_back(db, sub, ASK_AUDIO_TEXT, background)
    if sub.user_id:
        raise HTTPException(409, "Already sent back: waiting for the submitter")
    audit_detail(request, "asked for an audio file (guest: rejected with a note)")
    sub.status = "rejected"
    queues.unpromote(sub)
    sub.moderator_note = ASK_AUDIO_GUEST_NOTE
    db.commit()
    return RedirectResponse("/admin?ok=" + quote("Rejected with a request to submit again as an audio file. "
                                                 "(A guest song has no account to send back to; they see the note on their status page.)"),
                            status_code=303)


def _do_send_back(db: Session, sub: Submission, reason: str, background: BackgroundTasks) -> RedirectResponse:
    sub.status, sub.approved_at = "needs_edit", None
    queues.unpromote(sub)
    sub.moderator_note = reason.strip()[:1000]
    db.commit()
    owner = db.get(dbmod.User, sub.user_id) if sub.user_id else None
    if owner and owner.active and owner.email and owner.email_verified and notify.enabled():
        # Only a signed-in submitter's confirmed address is ever emailed; guests see the request on their status page.
        background.add_task(notify.send_back_notice, owner.email, config.SHOW_NAME,
                            sub.title or sub.original_filename or "", sub.moderator_note, f"{config.BASE_URL}/my")
        told = f"{owner.username} is being emailed, and the request is on their My songs page."
    elif not notify.enabled():
        told = "Email isn't set up, so they will only see the request on their My songs page."
    else:
        told = "That account has no confirmed email address, so they will only see the request on their My songs page."
    return RedirectResponse("/admin?ok=" + quote("Sent back. " + told), status_code=303)


@app.post("/admin/{sub_id}/reject", dependencies=[Depends(require_mod)])
def reject(sub_id: int, reason: str = Form(""), db: Session = Depends(get_db)):
    sub = get_sub(db, sub_id)
    if sub.status not in ("pending", "approved", "needs_edit"):
        raise HTTPException(409, "Cannot reject this submission")
    sub.status = "rejected"
    queues.unpromote(sub)
    sub.moderator_note = reason.strip()[:1000]
    db.commit()
    return back()


REMOVABLE = ("pending", "approved", "needs_edit")           # not the song on air (use Next) and not played ones
REMOVED_DEFAULT_NOTE = "Removed from the queue at the submitter's request."


def _staff_back(back_to: str, msg: str = "") -> RedirectResponse:
    dest = back_to if back_to in ("/operator", "/admin") else "/admin"
    return RedirectResponse(dest + (f"?msg={quote(msg)}" if msg and dest == "/operator" else ""), status_code=303)


@app.post("/admin/{sub_id}/remove")
def remove_from_queue(sub_id: int, reason: str = Form(""), back_to: str = Form(""),
                      db: Session = Depends(get_db), me=Depends(require_staff)):
    """Take a song out of the queue so the slot goes to someone else (the submitter asked to be removed, can't be
    there, etc.). The record is kept (status "removed", with the note) and can be put back; this is not a rejection."""
    sub = get_sub(db, sub_id)
    if sub.status not in REMOVABLE or sub.show_id != shows.current_id(db):
        if back_to == "/operator":
            return _staff_back(back_to, "That song can't be removed (it is on air, already played, or not in this show).")
        raise HTTPException(409, "That submission can't be removed")
    sub.status, sub.approved_at = "removed", None
    queues.unpromote(sub)
    sub.moderator_note = " ".join(reason.split())[:1000] or REMOVED_DEFAULT_NOTE
    sub.updated_at = utcnow()
    db.commit()
    log.info("%s removed submission %s from the queue", me.username, sub.id)
    return _staff_back(back_to)


def _parse_position(raw: str) -> tuple[int | None, str]:
    """(position, error): blank = the end of the queue; whole numbers only; absurd values are clamped."""
    raw = (raw or "").strip()
    if raw and not raw.lstrip("-").isdigit():
        return None, "Position must be a whole number (1 = next up), or empty for the end."
    pos = int(raw) if raw else None
    if pos is not None and abs(pos) > 100000:
        pos = 100000
    return pos, ""


def _console_back(back_to: str, text: str, ok: bool) -> RedirectResponse:
    """Back to the console the click came from, with a message (only these two pages, never anywhere else)."""
    dest = back_to if back_to in ("/admin", "/operator") else "/operator"
    return RedirectResponse(f"{dest}?{'ok' if ok else 'error'}={quote(text)}", status_code=303)


@app.post("/operator/{sub_id}/promote")
@app.post("/admin/{sub_id}/promote")
def promote_to_paid_queue(sub_id: int, request: Request, position: str = Form(""), back_to: str = Form(""),
                          db: Session = Depends(get_db), me=Depends(require_staff)):
    """Moderators, operators and administrators: move an approved free song into the paid queue at any position (blank
    = the end). Nothing is charged and no skip alert is shown; the song is marked as moved by whoever did it."""
    pos, bad = _parse_position(position)
    if bad:
        return _console_back(back_to, bad, False)
    sub = get_sub(db, sub_id)
    ok, message = queues.promote_to_paid(db, sub, pos, me.username)
    audit_detail(request, f"position {pos if pos else 'end'}, now {sub.tier}" if ok else message)
    if ok:
        log.info("%s moved submission %s into the paid queue (%s)", me.username, sub.id, message)
    return _console_back(back_to, message, ok)


@app.post("/admin/{sub_id}/position")
def change_position(sub_id: int, request: Request, position: str = Form(""), back_to: str = Form(""),
                    db: Session = Depends(get_db), me=Depends(require_staff)):
    """Change where a queued song sits within its own queue (1 = next up, blank = the end)."""
    pos, bad = _parse_position(position)
    if bad:
        return _console_back(back_to, bad, False)
    sub = get_sub(db, sub_id)
    ok, message = queues.move_in_queue(db, sub, pos)
    audit_detail(request, f"to position {pos if pos else 'end'} of its queue" if ok else message)
    if ok:
        log.info("%s moved submission %s within its queue (%s)", me.username, sub.id, message)
    return _console_back(back_to, message, ok)


@app.post("/admin/{sub_id}/requeue")
def requeue_played(sub_id: int, request: Request, position: str = Form(""), where: str = Form(""), back_to: str = Form(""),
                   db: Session = Depends(get_db), me=Depends(require_staff)):
    """Put a played song (skipped for now, to play later) back in the queue at any place (1 = next up, blank = the end);
    where=paid moves a free song into the paid queue instead."""
    pos, bad = _parse_position(position)
    if bad:
        return _console_back(back_to, bad, False)
    sub = get_sub(db, sub_id)
    ok, message = queues.requeue(db, sub, pos, me.username, to_paid=where == "paid")
    audit_detail(request, f"to position {pos if pos else 'end'}, {sub.tier}" if ok else message)
    if ok:
        log.info("%s put played submission %s back in the queue", me.username, sub.id)
    return _console_back(back_to, message, ok)


REFUSED = ("rejected", "removed")
STAFF_EDITABLE = ("pending", "approved", "needs_edit", "held") + REFUSED


def _staff_can_edit(db: Session, sub: Submission) -> bool:
    """Paid songs refused in an earlier show stay listed for administrators, so those can be corrected too."""
    return (sub.status in STAFF_EDITABLE and not sub.erased_at
            and (sub.show_id == shows.current_id(db) or sub.status == "rejected"))


@app.post("/admin/{sub_id}/edit-link")
async def edit_link(sub_id: int, request: Request, url: str = Form(""), title: str = Form(""), artist: str = Form(""),
                    audio: UploadFile | None = File(None), back_to: str = Form(""),
                    db: Session = Depends(get_db), me=Depends(require_staff)):
    """A moderator, operator or administrator corrects the link or file (and title/artist) of someone's song. The payment
    and tier are untouched. New media has not been looked at by anyone, so the song goes back to moderation, keeping its place in the queue,
    and any flashing-lights warning (which was about the old video) is cleared. A refused or removed song stays refused
    or removed until someone reinstates it. A chosen file wins over whatever is in the link box. The audit trail keeps who
    did it and both the old and the new link. The operator console never shows a song's link, so an empty box sent from
    there means "keep the link"."""
    sub = get_sub(db, sub_id)
    from_operator = back_to == "/operator" or me.role == "operator"

    def done(kind: str, text: str):
        if kind == "error":
            audit_detail(request, text)
        return _console_back("/operator" if from_operator else "/admin", text, kind == "ok")

    locked = "That song can't be edited now (it is on air, played, erased, or not in this show)."
    if not _staff_can_edit(db, sub):
        return done("error", locked)
    stored, original, clean, new = "", "", False, sub.url
    try:
        if audio is not None and audio.filename:
            stored, original, clean = await save_upload(audio, db)
            db.refresh(sub)                                  # a long upload: it may have gone on air meanwhile
            if not _staff_can_edit(db, sub):
                remove_file(stored)
                return done("error", locked)
        elif url.strip() or not (from_operator or (sub.source_type == "file" and sub.file_name)):
            new = clean_url(url)                             # an uploaded song may leave the box empty: title/artist only
    except ValueError as e:
        return done("error", str(e))
    title, artist = title.strip()[:200], artist.strip()[:200]
    relinked = bool(stored) or new != sub.url
    if not relinked and (title, artist) == (sub.title, sub.artist):
        return done("ok", "Nothing was changed.")
    was, old_file = sub.url or sub.original_filename or "nothing", ""
    refused, old_words = sub.status in REFUSED, f"{sub.title[:60]} / {sub.artist[:60]}"
    sub.title, sub.artist = title, artist
    if relinked:
        old_file = sub.file_name                             # the old upload, or a direct link fetched for screening
        if stored:
            sub.source_type, sub.url, sub.file_name, sub.original_filename = "file", "", stored, original
            sub.fetch_status, sub.fetch_note = "", ""
        else:
            sub.source_type, sub.url, sub.file_name, sub.original_filename = "link", new, "", ""
            sub.fetch_status, sub.fetch_note = linkfetch.initial_status(new)
        malware.reset(sub, stored if clean else "")
        sub.warning, sub.warning_note, sub.retitled_from = 0, "", ""
        if sub.status == "needs_edit":
            sub.moderator_note = ""                          # the change that was asked for has been made
        if not refused:
            queues.back_to_moderation_keeping_place(sub)
    sub.admin_edited_by, sub.updated_at = me.username[:80], utcnow()
    db.commit()
    if stored:
        shield_jobs.enqueue(db, sub)                         # new media => new screening
    remove_file(old_file)
    what = "file" if stored else "link"
    audit_detail(request, f"{what} was {was[:130]} now {(original if stored else new)[:130]}" if relinked
                 else f"title/artist was {old_words} now {title[:60]} / {artist[:60]}")
    log.info("%s edited submission %s for the submitter (%s)", me.username, sub.id, what if relinked else "title/artist")
    if not relinked:
        return done("ok", f"Saved the title and artist of #{sub.id}.")
    if refused:
        return done("ok", f"Changed the {what} of #{sub.id}. It is still {'refused' if sub.status == 'rejected' else 'removed'}: "
                          "a moderator can put it back for moderation.")
    return done("ok", f"Changed the {what} of #{sub.id}. It needs approving again, because nobody has checked the new {what} yet"
                      + (", and then returns to its place in the queue." if sub.queue_ts is not None else "."))


HOLDABLE = ("pending", "approved", "needs_edit")


@app.post("/admin/{sub_id}/hold")
def hold_for_next_show(sub_id: int, reason: str = Form(""), back_to: str = Form(""),
                       db: Session = Depends(get_db), me=Depends(require_staff)):
    """Set a song aside for a future show: it leaves tonight's queue now (its slot is freed) and is carried into the
    next show that is started, back in the same state (approved songs stay approved, paid songs stay paid)."""
    sub = get_sub(db, sub_id)
    if sub.status not in HOLDABLE or sub.show_id != shows.current_id(db) or sub.payment_status == "pending":
        if back_to == "/operator":
            return _staff_back(back_to, "That song can't be held (it is on air, already played, unpaid, or not in this show).")
        raise HTTPException(409, "That submission can't be held for a future show")
    sub.held_status, sub.status = sub.status, "held"
    note = " ".join(reason.split())[:1000]
    if note:
        sub.moderator_note = note
    sub.updated_at = utcnow()
    db.commit()
    log.info("%s held submission %s for a future show", me.username, sub.id)
    return _staff_back(back_to)


@app.post("/admin/{sub_id}/move-to-current")
def move_to_current_show(sub_id: int, back_to: str = Form(""), db: Session = Depends(get_db), me=Depends(require_staff)):
    """Bring a song from a past show into the current show (the opposite of holding one for a future show)."""
    from urllib.parse import quote
    sub = get_sub(db, sub_id)
    origin = sub.show_id
    why = shows.move_to_current(db, sub)
    page = back_to if re.fullmatch(r"/admin/shows/\d{1,9}", back_to or "") else "/admin"
    if why:
        return RedirectResponse(f"{page}?error={quote(why)}", status_code=303)
    log.info("%s moved submission %s from show %s into the current show", me.username, sub.id, origin)
    return RedirectResponse(f"{page}?msg={quote('Moved into the current show.')}", status_code=303)


@app.post("/admin/{sub_id}/unhold")
def unhold(sub_id: int, back_to: str = Form(""), db: Session = Depends(get_db), me=Depends(require_staff)):
    """Change of plan: put a held song back where it was in tonight's queue."""
    sub = get_sub(db, sub_id)
    if sub.status != "held" or sub.show_id != shows.current_id(db):
        raise HTTPException(409, "That submission is not held in this show")
    sub.status, sub.held_status, sub.updated_at = (sub.held_status or "approved"), "", utcnow()
    db.commit()
    queues.ensure_playing(db)
    log.info("%s put held submission %s back in the queue", me.username, sub.id)
    return _staff_back(back_to)


@app.post("/admin/{sub_id}/restore")
def restore_removed(sub_id: int, request: Request, back_to: str = Form(""), db: Session = Depends(get_db), me=Depends(require_staff)):
    """Undo a removal or a refusal: the song goes back to moderation (a moderator approves it again). A payment that
    still stands keeps its tier; one that was refunded no longer buys a skip, so the song comes back as a free one. A
    song refused in an earlier show joins the current show."""
    sub = get_sub(db, sub_id)
    was = sub.status
    if was not in REFUSED or sub.erased_at:
        raise HTTPException(409, "That submission was not refused or removed, or was erased")
    if sub.source_type == "file" and not sub.file_name:      # deleted by the malware check
        return _console_back("/admin", f"#{sub.id} has no file any more, so there is nothing to play. Give it a "
                                       "new link or file first.", False)
    if sub.show_id != shows.current_id(db):
        why = shows.move_to_current(db, sub)
        if why:
            return _console_back("/admin", why, False)
    if sub.payment_status == "refunded":
        sub.tier, sub.queue_ts = "free", None
    if sub.source_type == "link" and sub.fetch_status == linkfetch.FETCHING:
        sub.fetch_status, sub.fetch_note = linkfetch.initial_status(sub.url)      # refused mid-check: check it again
    sub.status, sub.approved_at, sub.moderator_note, sub.updated_at = "pending", None, "", utcnow()
    sub.retitled_from = ""
    db.commit()
    audit_detail(request, "was refused" if was == "rejected" else "was removed")
    log.info("%s put submission %s back for moderation (was %s)", me.username, sub.id, was)
    if back_to == "/operator":
        return _staff_back(back_to)
    return _console_back("/admin", f"#{sub.id} is waiting for moderation again"
                         + (", as a free song because its payment was refunded." if sub.payment_status == "refunded" else "."), True)


@app.post("/admin/{sub_id}/delete-permanently")
def delete_permanently(sub_id: int, back_to: str = Form(""), db: Session = Depends(get_db), me=Depends(require_admin)):
    """Erase a removed song for good: the record, its ChaosShield results and its uploaded file. Administrators only,
    only for songs already taken out of the queue, and never while a payment for it is still unrefunded (the record is
    what ties the money to a song). There is no undo."""
    sub = get_sub(db, sub_id)
    if sub.status != "removed":
        raise HTTPException(409, "Only songs that were removed from the queue can be deleted permanently")
    if sub.payment_status == "paid" and sub.price_cents:
        raise HTTPException(409, "This song was paid for. Refund it first (or keep the record).")
    file_name = sub.file_name
    db.query(dbmod.Screening).filter(dbmod.Screening.submission_id == sub.id).delete(synchronize_session=False)
    db.delete(sub)
    db.commit()
    remove_file(file_name)
    log.info("%s permanently deleted removed submission %s", me.username, sub_id)
    return _staff_back(back_to)


OP_PAGES = ("/operator", "/operator/lite")             # pages a transport button may return to (never anywhere else)


@app.post("/admin/next", dependencies=[Depends(require_operator)])
def next_track(back_to: str = Form(""), db: Session = Depends(get_db)):
    queues.start_next(db)
    return _op_back("", back_to)


def _op_back(msg: str = "", to: str = "/operator") -> RedirectResponse:
    to = to if to in OP_PAGES else "/operator"
    return RedirectResponse(to + (f"?msg={quote(msg)}" if msg else ""), status_code=303)


@app.post("/operator/{sub_id}/start")
def operator_start(sub_id: int, db: Session = Depends(get_db), me=Depends(require_operator)):
    """Click a queue entry: put that song on air now (the song on air is marked played)."""
    song, err = queues.start_specific(db, sub_id)
    if song:
        log.info("operator %s started submission %s", me.username, song.id)
    return _op_back(err)


@app.post("/operator/previous")
def operator_previous(back_to: str = Form(""), db: Session = Depends(get_db), me=Depends(require_operator)):
    song, err = queues.go_previous(db)
    if song:
        log.info("operator %s went back to submission %s", me.username, song.id)
    return _op_back(err, back_to)


@app.get("/operator/{sub_id}/open")
def operator_open_link(sub_id: int, request: Request, db: Session = Depends(get_db), me=Depends(require_operator)):
    """Play: open the link of the song that is on air in a new tab (the operator's browser tab is then captured in
    OBS). Only the song on air can be opened, so a link that no moderator has reviewed can never be opened from
    here. The address itself is never written into the operator page."""
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        raise HTTPException(403, "Cross-site request")             # a page on another site cannot open it for you
    sub = db.get(Submission, sub_id)
    if (sub is None or sub.status != "playing" or sub.show_id != shows.current_id(db)
            or sub.source_type != "link" or not queues.link_playback_allowed(db)
            or not (sub.url or "").lower().startswith(("http://", "https://"))):
        return _op_back("That song is not on air, or it is not a link.")
    log.info("operator %s opened the link of submission %s", me.username, sub.id)
    return RedirectResponse(sub.url, status_code=303,
                            headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


def _terms_admin_page(request, db, me, error="", msg="", checkbox=None, page=None, preview=False, status=200):
    cur = terms_mod.current(db)
    cb = cur.checkbox if checkbox is None else checkbox
    pg = cur.page if page is None else page
    ctx = {"me": me, "is_admin": True, "cur": cur, "error": error, "msg": msg, "checkbox": cb, "page": pg,
           "history": terms_mod.history(db), "preview": preview, "render_inline": terms_mod.render_inline,
           "render_page": terms_mod.render_page, "show_name": config.SHOW_NAME,
           "default_cb": terms_mod.DEFAULT_CHECKBOX, "max_cb": terms_mod.MAX_CHECKBOX, "max_page": terms_mod.MAX_PAGE}
    return templates.TemplateResponse(request, "terms_admin.html", ctx, status_code=status)


@app.get("/admin/terms")
def terms_admin(request: Request, msg: str = "", db: Session = Depends(get_db), me=Depends(require_admin)):
    return _terms_admin_page(request, db, me, msg=msg[:200])


@app.post("/admin/terms")
def terms_admin_save(request: Request, action: str = Form("save"), checkbox_text: str = Form(""),
                     page_text: str = Form(""), db: Session = Depends(get_db), me=Depends(require_admin)):
    """save: new revision | preview: show it without saving | reset: back to the built-in wording."""
    audit_detail(request, f"action: {action[:20]}")
    if action == "reset":
        _, note = terms_mod.reset(db, me.username)
        log.warning("administrator %s reset the terms to the default wording", me.username)
        return RedirectResponse("/admin/terms?msg=" + quote(note or "Reset to the default wording."), status_code=303)
    err = terms_mod.validate(checkbox_text, page_text)
    if err:
        return _terms_admin_page(request, db, me, error=err, checkbox=checkbox_text, page=page_text, status=400)
    if action == "preview":
        return _terms_admin_page(request, db, me, checkbox=checkbox_text, page=page_text, preview=True)
    t, note = terms_mod.save(db, checkbox_text, page_text, me.username)
    if t is not None and not note:
        log.warning("administrator %s saved new terms, version %s", me.username, t.version)
        note = f"Saved as version {t.version}."
    return RedirectResponse("/admin/terms?msg=" + quote(note), status_code=303)


@app.post("/admin/shuffle")
def shuffle(db: Session = Depends(get_db), me=Depends(require_order)):
    queues.reshuffle(db)
    set_setting(db, "last_shuffle", utcnow().isoformat())      # so the console can confirm it happened
    return _order_home(me)


@app.post("/admin/order")
def set_order(request: Request, action: str = Form(...), db: Session = Depends(get_db), me=Depends(require_order)):
    """First-come or random order for the free queue. Lives on the moderator console."""
    if action not in ("order_fifo", "order_random"):
        raise HTTPException(400, "Unknown action")
    key, value = SETTING_ACTIONS[action]
    audit_detail(request, f"{action} ({key} = {value})")
    set_setting(db, key, value)
    return _order_home(me)


def _limit_value(raw: str, label: str) -> str:
    raw = (raw or "").strip()
    if raw == "":
        return ""                                  # blank = go back to the .env starting value
    if not raw.isdigit() or int(raw) > 10000:
        raise ValueError(f"{label} must be a whole number from 0 (unlimited) to 10000.")
    return str(int(raw))


@app.post("/admin/public-access")
def set_public_access(request: Request, action: str = Form(""), confirm: str = Form(""),
                      db: Session = Depends(get_db), me=Depends(require_admin)):
    """Shut the public out (needs the confirmation sent by the dialog) or let it back in (one click, no confirmation)."""
    from urllib.parse import quote
    if action == "disable":
        if confirm != "yes":
            audit_detail(request, "shut down refused: not confirmed")
            return RedirectResponse("/admin?error=" + quote("Public access was NOT shut down: it needs the confirmation "
                                                            "dialog."), status_code=303)
        tunnel.set_open(db, False)
        audit_detail(request, "public access off")
        return RedirectResponse("/admin?ok=" + quote("Public access is off. Turn it back on with the red button."),
                                status_code=303)
    if action == "enable":
        tunnel.set_open(db, True)
        audit_detail(request, "public access on")
        return RedirectResponse("/admin?ok=" + quote("Public access is on again."
                                                      + ("" if config.ADMIN_CERT_PROXY_KEY else " The tunnel can take a few seconds to reconnect.")), status_code=303)
    raise HTTPException(400, "Unknown action")


tunnel_bad_token_limiter = RateLimiter(20, 5 * 60)


def tunnel_auth(request: Request) -> None:
    """Bearer token for the host helper, never through Cloudflare. The route is off (404) when no token is set."""
    want = config.TUNNEL_CONTROL_TOKEN
    if not want:
        raise HTTPException(404)
    if any(h in request.headers for h in accounts.CLOUDFLARE_HEADERS):
        raise HTTPException(403, "Not available through Cloudflare")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {want}".encode()):
        tunnel_bad_token_limiter.check(client_ip(request))
        raise HTTPException(401)


@app.get("/tunnel/state", dependencies=[Depends(tunnel_auth)])
def tunnel_state(db: Session = Depends(get_db)):
    """What the host helper reads: should the public be let in?"""
    return JSONResponse({"public_access": tunnel.is_open(db)}, headers={"Cache-Control": "no-store"})


@app.post("/tunnel/ack", dependencies=[Depends(tunnel_auth)])
async def tunnel_ack(request: Request):
    """The host helper reports whether the cloudflared container is running."""
    try:
        running = (await request.json())["running"]
    except Exception:
        raise HTTPException(400, "Expected {\"running\": true|false}")
    if not isinstance(running, bool):
        raise HTTPException(400, "running must be true or false")
    tunnel.record_ack(running)
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


@app.post("/admin/limits")
def set_limits(request: Request, free_max: str = Form(""), max_queue: str = Form(""),
               user_max: str | None = Form(None), user_free_max: str | None = Form(None),
               db: Session = Depends(get_db), me=Depends(require_operator)):
    """Free-queue and total-queue length limits (operators and administrators) and the most songs, and free songs, one
    person may have in a show (administrators only; operators can see them). 0 = unlimited."""
    if (user_max is not None or user_free_max is not None) and me.role != "administrator":
        raise HTTPException(403, "Only an administrator can change the per-user limit")
    audit_detail(request, f"free max {free_max[:8] or '-'}, total max {max_queue[:8] or '-'}"
                          + ("" if user_max is None else f", per user {user_max[:8] or '-'}")
                          + ("" if user_free_max is None else f", free per user {user_free_max[:8] or '-'}"))
    try:
        f, t = _limit_value(free_max, "The free queue limit"), _limit_value(max_queue, "The total queue limit")
        u = None if user_max is None else _limit_value(user_max, "The per-user limit")
        uf = None if user_free_max is None else _limit_value(user_free_max, "The free songs per person limit")
    except ValueError as e:
        from urllib.parse import quote
        return RedirectResponse(f"/operator?error={quote(str(e))}#controls", status_code=303)
    set_setting(db, "free_max", f)
    set_setting(db, "max_queue", t)
    if u is not None:
        set_setting(db, "user_max", u)
    if uf is not None:
        set_setting(db, "user_free_max", uf)
    return RedirectResponse("/operator#controls", status_code=303)


@app.post("/admin/prices")
def set_prices(request: Request, skip_price: str = Form(""), super_price: str = Form(""), db: Session = Depends(get_db),
               me=Depends(require_admin)):
    """What Skip and Super Skip cost for NEW submissions (administrators only: it is money). Songs already submitted keep
    the price they were charged. A blank field goes back to the .env value."""
    from urllib.parse import quote
    audit_detail(request, f"Skip {skip_price[:12] or 'default'}, Super Skip {super_price[:12] or 'default'}")
    try:
        skip = queues.parse_price(skip_price, "The Skip price") if skip_price.strip() else None
        sup = queues.parse_price(super_price, "The Super Skip price") if super_price.strip() else None
        eff_skip = skip if skip is not None else config.SKIP_PRICE_CENTS
        eff_sup = sup if sup is not None else config.SUPER_SKIP_PRICE_CENTS
        if eff_sup < eff_skip:
            raise ValueError("A Super Skip should not cost less than a Skip.")
    except ValueError as e:
        return RedirectResponse(f"/operator?error={quote(str(e))}#prices", status_code=303)
    set_setting(db, "skip_price_cents", "" if skip is None else str(skip))
    set_setting(db, "super_price_cents", "" if sup is None else str(sup))
    log.warning("%s set prices: Skip %s, Super Skip %s", me.username, eff_skip, eff_sup)
    return RedirectResponse("/operator?ok=" + quote("Prices saved. They apply to new submissions.") + "#prices", status_code=303)


def _shuffle_ago(db: Session) -> int | None:
    """Seconds since the free queue was last reshuffled (None if never)."""
    raw = get_setting(db, "last_shuffle")
    try:
        return max(0, int((utcnow() - datetime.fromisoformat(raw)).total_seconds())) if raw else None
    except ValueError:
        return None


SETTING_ACTIONS = {
    "open": ("queue_state", "open"), "close": ("queue_state", "closed"),
    "end": ("queue_state", "ended"),
    "paid_only_on": ("paid_only", "1"), "paid_only_off": ("paid_only", "0"),
    "order_random": ("free_order", "random"), "order_fifo": ("free_order", "fifo"),
}


@app.post("/admin/settings", dependencies=[Depends(require_operator)])
def change_settings(request: Request, action: str = Form(...), db: Session = Depends(get_db)):
    if action not in SETTING_ACTIONS:
        raise HTTPException(400, "Unknown action")
    key, value = SETTING_ACTIONS[action]
    audit_detail(request, f"{action} ({key} = {value})")
    set_setting(db, key, value)
    return RedirectResponse("/operator#controls", status_code=303)


@app.post("/admin/{sub_id}/refund", dependencies=[Depends(require_admin)])
def refund(sub_id: int, db: Session = Depends(get_db)):
    sub = get_sub(db, sub_id)
    if sub.payment_status != "paid" or sub.status not in ("rejected", "removed"):
        raise HTTPException(409, "Only paid, rejected or removed submissions can be refunded")
    try:
        payments.refund(sub)
    except Exception as e:
        log.exception("Refund failed")
        raise HTTPException(502, f"Refund failed: {e}")
    sub.payment_status = "refunded"
    db.commit()
    return back()


@app.get("/admin/file/{sub_id}", dependencies=[Depends(require_mod)])
def get_file(sub_id: int, db: Session = Depends(get_db)):
    """Operator preview is AUDIO ONLY. The original video is never served here."""
    sub = get_sub(db, sub_id)
    d = shield_auth.decide(db, sub, "preview")
    if not d.audio or d.audio_path is None:
        raise HTTPException(403, d.reason or "No authorized audio for this submission")
    return FileResponse(d.audio_path, media_type=_media_type(d.audio_path), headers={"Cache-Control": "no-store"})


@app.get("/admin/export.{fmt}", dependencies=[Depends(require_admin)])
def export_submissions(fmt: str, show: str = "", db: Session = Depends(get_db)):
    """?show=all exports every show; ?show=<id> a saved show; default is the current show."""
    if fmt not in export.FORMATS:
        raise HTTPException(404)
    if show == "all":
        show_id, tag = None, "all-shows"
    else:
        show_id = int(show) if show.isdigit() else shows.current_id(db)
        sh = db.get(dbmod.Show, show_id)
        if sh is None:
            raise HTTPException(404, "No such show")
        tag = "".join(ch if ch.isalnum() else "-" for ch in sh.name).strip("-")[:40] or f"show-{sh.id}"
    fn, mime = export.FORMATS[fmt]
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    return Response(
        fn(db, show_id), media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="submissions-{tag}-{stamp}.{fmt}"'},
    )


# ---- shows (administrators only)
@app.get("/admin/shows")
def shows_page(request: Request, db: Session = Depends(get_db), me=Depends(require_admin), error: str = ""):
    return templates.TemplateResponse(request, "shows.html", {
        "rows": shows.summaries(db), "error": error, "me": me, "is_admin": True,
        "default_name": shows.default_name()})


@app.post("/admin/shows/new")
def shows_new(name: str = Form(""), db: Session = Depends(get_db), me=Depends(require_operator)):
    shows.new_show(db, name)
    return RedirectResponse("/operator", status_code=303)


@app.post("/admin/shows/{show_id}/recall")
def shows_recall(show_id: int, db: Session = Depends(get_db), me=Depends(require_admin)):
    try:
        shows.recall(db, show_id)
    except ValueError:
        raise HTTPException(404, "No such show")
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/shows/{show_id}/rename")
def shows_rename(show_id: int, name: str = Form(...), db: Session = Depends(get_db), me=Depends(require_admin)):
    sh = db.get(dbmod.Show, show_id)
    if sh is None:
        raise HTTPException(404)
    clean = " ".join(name.split())[:120]
    if clean:
        sh.name = clean
        db.commit()
    return RedirectResponse("/admin/shows", status_code=303)


@app.get("/admin/shows/{show_id}")
def show_detail(show_id: int, request: Request, db: Session = Depends(get_db), me=Depends(require_admin),
                msg: str = "", error: str = ""):
    """View of any show's submissions (current or saved). Songs in a past show can be moved into the current one."""
    sh = db.get(dbmod.Show, show_id)
    if sh is None:
        raise HTTPException(404)
    subs = list(db.scalars(select(Submission).where(Submission.show_id == show_id).order_by(Submission.id)))
    movable = {s.id for s in subs if not shows.move_problem(db, s)}
    return templates.TemplateResponse(request, "show_detail.html", {
        "sh": sh, "subs": subs, "totals": queues.skip_totals(db, show_id), "current": sh.ended_at is None, "me": me, "is_admin": True,
        "movable": movable, "is_current_show": sh.id == shows.current_id(db), "msg": msg[:200], "error": error[:200]})


# ================================================================ ChaosShield
SHIELD_LABELS = {
    "PENDING": ("…", "Awaiting Scan", "wait"), "ACQUIRING_MEDIA": ("…", "Acquiring Media", "wait"),
    "SCANNING": ("…", "Screening", "wait"), "PASSED": ("✓", "Passed Screening", "ok"),
    "CAUTION": ("!", "Potential Hazard", "warn"), "BLOCKED": ("✕", "Video Blocked", "bad"),
    "SCAN_FAILED": ("!", "Scan Failed", "bad"), "UNSUPPORTED": ("?", "Unsupported Media", "warn"),
    "AUDIO_ONLY": ("♪", "Audio Only", "ok"), "NOT_SCREENED": ("♪", "Not Screened", "wait"),
}
EVENT_NAMES = {
    "general_flash": "Repeated luminance flashes", "red_flash": "Saturated red flashing",
    "pattern": "High-contrast repetitive patterns", "extended_flash_sequence": "Extended flashing sequence",
    "near_threshold": "Near-threshold flashing",
}
TAG_NAMES = {"large_area_flash": "large area", "localized_flash": "localized", "strobe": "strobe-rate",
             "alternating_frames": "alternating frames", "stationary": "stationary", "changing": "changing"}


def _media_type(path: Path) -> str:
    import mimetypes
    if path.name.endswith(".m4a"):
        return "audio/mp4"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _mmss(sec) -> str:
    sec = int(sec or 0)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def shield_rows(db: Session, subs: list) -> dict:
    out = {}
    on = shield_jobs.is_on(db)
    for s in subs:
        if s.id in out:
            continue
        scr = shield_jobs.current_screening(db, s)
        d = shield_auth.decide(db, s, "preview")
        rep = scr.report if scr else {}
        status = d.screening_status if scr is None or scr.status in shield_scan.FINAL else (scr.status if scr else "PENDING")
        icon, label, cls = SHIELD_LABELS.get(status, ("?", status, "warn"))
        if scr is not None and scr.status in shield_scan.FINAL and not shield_jobs.is_current(db, scr):
            icon, label, cls = "…", "Re-scan pending", "wait"
        elif scr is not None and status in shield_auth.REVIEWABLE and scr.override_at:
            icon, label, cls = "!", "Block Overridden", "warn"
        picture = scr.media_sha256 if not on and scr is not None and scr.status in shield_auth.HAS_PICTURE else ""
        picture_ok = shield_auth.picture_approved(s, picture)
        if not on:
            waiting = status not in shield_scan.FINAL
            icon, label, cls = (("✓", "Video, approved by a moderator", "ok") if picture_ok
                                else ("!", "Video, not reviewed yet" + (" (sound only)" if d.audio else ""), "warn") if picture
                                else ("♪", "Audio", "ok") if d.audio else ("…", "Preparing the sound", "wait") if waiting
                                else ("!", "Can't be played", "bad"))
        events = [{"when": f"{_mmss(e['start_s'])}–{_mmss(e['end_s'])}",
                   "what": EVENT_NAMES.get(e["category"], e["category"]),
                   "tags": ", ".join(TAG_NAMES.get(t, t) for t in e.get("tags", [])),
                   "severity": e["severity"], "formal": e.get("formal"), "from": max(0, round(e["start_s"] - 2, 1))}
                  for e in (rep.get("hazards", []) + rep.get("cautions", []))]
        out[s.id] = {"status": status, "icon": icon, "label": label, "cls": cls, "decision": d,
                     "progress": round((scr.progress if scr else 0) * 100), "scr": scr, "rep": rep,
                     "events": events, "picture": picture, "picture_ok": picture_ok, "duration": _mmss(rep.get("duration_s")),
                     "video": "ELIGIBLE" if d.video else "LOCKED",
                     "audio": "AVAILABLE" if d.audio else "NOT AVAILABLE"}
    return out


def _mem_mb():
    try:
        with open("/proc/meminfo") as f:
            m = {l.split(":")[0]: int(l.split()[1]) for l in f if ":" in l}
        return {"total": m["MemTotal"] // 1024, "available": m["MemAvailable"] // 1024}
    except Exception:
        return None


def _storage_mb() -> int:
    try:
        return sum(f.stat().st_size for f in config.UPLOAD_DIR.iterdir() if f.is_file()) // (1024 * 1024)
    except OSError:
        return 0


def _obs_status(db: Session) -> dict:
    if not config.SHIELD_OBS_URL:
        return {"configured": False}
    try:
        st = json.loads(get_setting(db, "obs_status") or "{}")
    except ValueError:
        st = {}
    fresh = bool(st) and time.time() - st.get("at", 0) < 10
    return dict(st, configured=True, fresh=fresh, url=config.SHIELD_OBS_URL, cover=config.SHIELD_OBS_COVER_SOURCE)


@app.get("/admin/shield", dependencies=[Depends(require_staff)])
def shield_panel(request: Request, db: Session = Depends(get_db), me=Depends(require_staff)):
    from sqlalchemy import select
    from .db import Screening
    running = db.scalars(select(Screening).where(Screening.status.in_(("ACQUIRING_MEDIA", "SCANNING")))).first()
    pending = list(db.scalars(select(Screening).where(Screening.status == "PENDING").order_by(Screening.id)))
    recent = list(db.scalars(select(Screening).order_by(Screening.id.desc()).limit(15)))
    from .chaosshield import standards as S, ENGINE_VERSION
    return templates.TemplateResponse(request, "shield.html", {
        "me": me, "is_admin": me.role == "administrator", "prot": shield_auth.protection_status(db), "running": running, "pending": pending, "recent": recent,
        "profile": shield_jobs.current_profile(db), "profiles": S.PROFILES.values(),
        "engine_version": ENGINE_VERSION, "load": os.getloadavg(), "cores": os.cpu_count(),
        "mem": _mem_mb(), "storage_mb": _storage_mb(), "storage_limit": config.SHIELD_STORAGE_LIMIT_MB,
        "worker_mode": config.SHIELD_WORKER_MODE, "nice": config.SHIELD_NICE,
        "threads": config.SHIELD_THREADS, "hwaccel": config.SHIELD_HWACCEL,
        "max_min": config.SHIELD_MAX_DURATION_MIN, "player_token_set": bool(config.SHIELD_PLAYER_TOKEN),
        "api_token_set": bool(config.SHIELD_API_TOKEN), "labels": SHIELD_LABELS,
        "malware_on": malware.enabled(), "malware_version": malware.version() if malware.enabled() else "",
        "malware_blocked": get_setting(db, "malware_blocked"), "malware_last": get_setting(db, "malware_last"),
        "obs": _obs_status(db), "link_playback": queues.link_playback_allowed(db),
        "blocked": _blocked_videos(db) if me.role in accounts.MOD_ROLES else None,
    })


def _blocked_videos(db: Session) -> list:
    """[(submission, its latest result)] for every video ChaosShield blocked that is still here, newest first."""
    from .db import Screening
    ids = db.scalars(select(Screening.submission_id).where(Screening.status.in_(shield_auth.REVIEWABLE)).distinct())
    subs = db.scalars(select(Submission).where(Submission.id.in_(list(ids))).order_by(Submission.id.desc()).limit(100))
    rows = [(s, shield_jobs.current_screening(db, s)) for s in subs]
    return [(s, scr) for s, scr in rows if scr and scr.status in shield_auth.REVIEWABLE and (config.UPLOAD_DIR / s.file_name).is_file()]


def _review_page(request: Request, db: Session, sub: Submission, me, grant: str = "", error: str = "", status: int = 200):
    sh = shield_rows(db, [sub])[sub.id]
    resp = templates.TemplateResponse(request, "review.html", {
        "me": me, "is_admin": me.role == "administrator", "sub": sub, "sh": sh, "grant": grant, "error": error,
        "problem": shield_auth.review_problem(db, sub), "override_problem": shield_auth.override_problem(db, sub),
        "overridden": bool(sh["scr"] and sh["scr"].override_at), "prot": shield_auth.protection_status(db)}, status_code=status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/admin/shield/review/{sub_id}")
def shield_review(sub_id: int, request: Request, db: Session = Depends(get_db), me=Depends(require_mod)):
    """What ChaosShield found in a blocked video, or, while it is off, any uploaded video. The video itself is not on this page. Never for operators: the person
    the screening protects may be the one running the show."""
    return _review_page(request, db, get_sub(db, sub_id), me)


@app.post("/admin/shield/review/{sub_id}")
def shield_review_open(sub_id: int, request: Request, ack: str = Form(""), db: Session = Depends(get_db), me=Depends(require_mod)):
    """After the reviewer says they aren't photosensitive: the same page with the video, paused."""
    sub = get_sub(db, sub_id)
    if ack != "yes":
        return _review_page(request, db, sub, me, error="Please confirm that you are not photosensitive first.", status=400)
    if shield_auth.review_problem(db, sub):
        return _review_page(request, db, sub, me, status=409)
    sha = shield_jobs.current_screening(db, sub).media_sha256
    return _review_page(request, db, sub, me, grant=shield_auth.issue_grant(sub.id, f"review-{me.id}", sha, shield_auth.REVIEW_TTL_S))


def _reviewing(db: Session, sub: Submission, me, grant: str):
    """The result being reviewed, or 403/409. The grant proves this person opened this very file in the last two hours."""
    if p := shield_auth.review_problem(db, sub):
        raise HTTPException(409, p)
    scr = shield_jobs.current_screening(db, sub)
    if not shield_auth.verify_grant(grant, sub.id, f"review-{me.id}", scr.media_sha256):
        raise HTTPException(403, "Open the review page again: this view has expired")
    return scr


@app.get("/admin/shield/review/{sub_id}/video")
def shield_review_video(sub_id: int, g: str = "", db: Session = Depends(get_db), me=Depends(require_mod)):
    sub = get_sub(db, sub_id)
    _reviewing(db, sub, me, g)
    path = config.UPLOAD_DIR / sub.file_name
    return FileResponse(path, media_type=_media_type(path), headers={"Cache-Control": "no-store"})


@app.post("/admin/shield/review/{sub_id}/override")
def shield_override(sub_id: int, request: Request, grant: str = Form(""), reason: str = Form(""), confirm: str = Form(""),
                    db: Session = Depends(get_db), me=Depends(require_admin)):
    """Allow one blocked video. Everything else still applies: video enabled and armed, engine online, song approved."""
    sub = get_sub(db, sub_id)
    scr = _reviewing(db, sub, me, grant)
    if p := shield_auth.override_problem(db, sub):
        raise HTTPException(409, p)
    reason = " ".join(reason.split())[:200]
    if confirm != "yes" or len(reason) < 3:
        return _review_page(request, db, sub, me, grant=grant, error="Please give a reason and tick the confirmation.", status=400)
    scr.override_by, scr.override_reason, scr.override_at = me.username[:40], reason, utcnow()
    if not sub.warning:
        when = next((e["when"] for e in shield_rows(db, [sub])[sub.id]["events"]), "")
        sub.warning, sub.warning_note = 1, f"The video may flash{f' around {when}' if when else ''}. Allowed after a manual review."
    db.commit()
    request.state.audit_detail = reason
    log.warning("ChaosShield block overridden for submission %s", sub.id)
    return RedirectResponse(f"/admin/shield/review/{sub.id}", status_code=303)


@app.post("/admin/shield/review/{sub_id}/revoke")
def shield_override_revoke(sub_id: int, db: Session = Depends(get_db), me=Depends(require_mod)):
    """Back to blocked, or to sound only while ChaosShield is off. Any moderator may do this: it only ever makes things safer."""
    sub = get_sub(db, sub_id)
    scr = shield_jobs.current_screening(db, sub)
    if scr is not None:
        scr.override_by, scr.override_reason, scr.override_at = "", "", None
    sub.video_ok_sha = sub.video_ok_by = ""
    db.commit()
    return RedirectResponse(f"/admin/shield/review/{sub_id}", status_code=303)


@app.post("/admin/shield/review/{sub_id}/allow")
def shield_allow_picture(sub_id: int, request: Request, grant: str = Form(""), confirm: str = Form(""), db: Session = Depends(get_db),
                         me=Depends(require_mod)):
    """While ChaosShield is off: let the picture of an already approved (or held) song be shown. A waiting song gets this
    by being approved."""
    sub = get_sub(db, sub_id)
    scr = _reviewing(db, sub, me, grant)
    if shield_jobs.is_on(db):
        raise HTTPException(409, branding.text("ChaosShield is on, so it decides about this video."))
    if sub.status == "playing":                  # the picture would appear on stream mid-song, without the operator's confirmation
        raise HTTPException(409, "This song is on air. Wait until it has finished.")
    if confirm != "yes":
        return _review_page(request, db, sub, me, grant=grant, error="Please tick the confirmation.", status=400)
    sub.video_ok_sha, sub.video_ok_by = scr.media_sha256, me.username[:80]
    db.commit()
    return RedirectResponse(f"/admin/shield/review/{sub.id}", status_code=303)


def _kill(db: Session) -> None:
    set_setting(db, "shield_killed", "1")
    set_setting(db, "shield_armed", "0")


@app.post("/admin/shield/kill", dependencies=[Depends(require_staff)])
def shield_kill(back_to: str = Form(""), db: Session = Depends(get_db)):
    """Emergency Kill Video: any signed-in account may use it (it only ever makes things safer)."""
    _kill(db)
    return RedirectResponse(back_to if back_to in ("/operator", "/admin") else "/admin/shield", status_code=303)


# ================================================================ Stream Deck API
deck_bad_token_limiter = RateLimiter(20, 5 * 60)


def _deck_authorize(request: Request, accept_read: bool) -> None:
    """Bearer token, and never through Cloudflare (the Stream Deck is on the Mac or the LAN).
    DECK_API_TOKEN may do everything; DECK_READ_TOKEN may only read the state. A route is off (404) when no token
    that it accepts is configured."""
    full, read = config.DECK_API_TOKEN, config.DECK_READ_TOKEN
    if not (full or (accept_read and read)):
        raise HTTPException(404)
    if any(h in request.headers for h in accounts.CLOUDFLARE_HEADERS):
        raise HTTPException(403, "Not available through Cloudflare")
    got = request.headers.get("authorization", "").encode()
    is_full = bool(full) & hmac.compare_digest(got, f"Bearer {full}".encode())       # (& not "and": compare both, always)
    is_read = bool(read) & hmac.compare_digest(got, f"Bearer {read}".encode())
    if is_full:
        request.state.audit_actor = ("(Stream Deck)", "token")
        return
    if is_read and accept_read:
        return
    if is_read:
        raise HTTPException(403, "This token is read-only")        # right token, wrong route: not a guessing attempt
    deck_bad_token_limiter.check(client_ip(request))
    raise HTTPException(401)


def deck_auth(request: Request) -> None:
    _deck_authorize(request, accept_read=False)


def deck_read_auth(request: Request) -> None:
    _deck_authorize(request, accept_read=True)


def _deck_popups(db: Session) -> list[dict]:
    t = utcnow()
    now = queues.now_playing(db)
    return [_public(s) for s in queues.upcoming(db) + ([now] if now else [])
            if s.tier != "free" and not s.promoted_by and s.approved_at and (t - s.approved_at).total_seconds() < POPUP_WINDOW_S]


def _deck_json(db: Session, ok: bool, code: str, message: str, status: int = 200, **extra):
    body = {"ok": ok, "code": code, "message": message, "state": deck.state(db, _deck_popups(db)), **extra}
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


@app.get("/deck/state", dependencies=[Depends(deck_read_auth)])
def deck_state(db: Session = Depends(get_db)):
    """Everything the Stream Deck shows. No emails, notes, YouTube names or links."""
    return JSONResponse(deck.state(db, _deck_popups(db)), headers={"Cache-Control": "no-store"})


@app.post("/deck/next", dependencies=[Depends(deck_auth)])
def deck_next(request: Request, db: Session = Depends(get_db)):
    ok, code, message = deck.next_track(db)
    audit_detail(request, code)
    return _deck_json(db, ok, code, message, 200 if ok else 409)


@app.post("/deck/previous", dependencies=[Depends(deck_auth)])
def deck_previous(request: Request, db: Session = Depends(get_db)):
    ok, code, message = deck.previous(db)
    audit_detail(request, code)
    return _deck_json(db, ok, code, message, 200 if ok else 409)


@app.post("/deck/kill", dependencies=[Depends(deck_auth)])
def deck_kill(request: Request, db: Session = Depends(get_db)):
    _kill(db)                                                         # only ever makes things safer
    audit_detail(request, "video hidden")
    return _deck_json(db, True, "ok", "Video hidden.")


@app.post("/deck/play", dependencies=[Depends(deck_auth)])
def deck_play(request: Request, db: Session = Depends(get_db)):
    """The link of the song on air, for the plugin to open on the Mac that OBS captures."""
    url, code, message = deck.play_link(db)
    audit_detail(request, code)
    if url is None:
        return _deck_json(db, False, code, message, 409)
    return _deck_json(db, True, code, message, url=url)


@app.post("/shield/kill")
async def shield_kill_api(request: Request, db: Session = Depends(get_db)):
    """Emergency Kill Video for Stream Deck / macOS Shortcuts: Authorization: Bearer <SHIELD_API_TOKEN>."""
    if not config.SHIELD_API_TOKEN:
        raise HTTPException(404)
    got = request.headers.get("authorization", "")
    if not hmac.compare_digest(got.encode(), f"Bearer {config.SHIELD_API_TOKEN}".encode()):
        raise HTTPException(401)
    _kill(db)
    return {"ok": True, "video": "hidden"}


@app.post("/admin/shield/switch", dependencies=[Depends(require_admin)])
def shield_switch(request: Request, on: str = Form(...), db: Session = Depends(get_db), me=Depends(require_admin)):
    """Turn screening on or off. On: video starts out disarmed. Off: moderators decide which pictures may be shown."""
    if on not in ("0", "1"):
        raise HTTPException(400, "Choose on or off")
    audit_detail(request, "turned ON" if on == "1" else "turned OFF")
    set_setting(db, "shield_on", on)
    set_setting(db, "shield_armed", "0")
    shield_jobs.ensure_current(db)          # off: songs without sound get it; on: whatever wasn't screened is screened now
    log.warning("ChaosShield turned %s by an administrator", "ON" if on == "1" else "OFF")
    return RedirectResponse("/admin/shield", status_code=303)


@app.post("/admin/shield/arm", dependencies=[Depends(require_admin)])
def shield_arm(db: Session = Depends(get_db)):
    """Also ends Kill Video, which is all there is to do while ChaosShield is off."""
    set_setting(db, "shield_killed", "0")
    if shield_jobs.is_on(db):
        set_setting(db, "shield_armed", "1")
    return RedirectResponse("/admin/shield", status_code=303)


@app.post("/admin/shield/disarm", dependencies=[Depends(require_admin)])
def shield_disarm(db: Session = Depends(get_db)):
    set_setting(db, "shield_armed", "0")
    return RedirectResponse("/admin/shield", status_code=303)


@app.post("/admin/shield/profile", dependencies=[Depends(require_admin)])
def shield_profile(request: Request, profile: str = Form(...), db: Session = Depends(get_db)):
    from .chaosshield import standards as S
    audit_detail(request, f"profile -> {profile[:20]}")
    if profile not in S.PROFILES:
        raise HTTPException(400, "Unknown profile")
    set_setting(db, "shield_profile", profile)
    shield_jobs.ensure_current(db)   # results from another profile are no longer valid
    return RedirectResponse("/admin/shield", status_code=303)


@app.post("/admin/shield/links", dependencies=[Depends(require_admin)])
def shield_links(request: Request, allow: str = Form(""), db: Session = Depends(get_db), me=Depends(require_admin)):
    """Allow (or stop allowing) playback of manually-vetted link submissions."""
    on = allow == "1"
    audit_detail(request, "link playback ALLOWED" if on else "link playback stopped")
    set_setting(db, "link_playback", "1" if on else "0")
    log.warning("administrator %s %s playback of manually-vetted link submissions", me.username,
                "ALLOWED" if on else "stopped")
    return RedirectResponse("/admin/shield", status_code=303)


@app.post("/admin/shield/rescan", dependencies=[Depends(require_admin)])
def shield_rescan(db: Session = Depends(get_db)):
    from sqlalchemy import select
    for sub in db.scalars(select(Submission).where(Submission.status.in_(shield_jobs.ACTIVE),
                                                   Submission.source_type == "file",
                                                   Submission.show_id == shows.current_id(db))):
        shield_jobs.enqueue(db, sub, force=True)
    return RedirectResponse("/admin/shield", status_code=303)


@app.post("/admin/shield/cache/clear", dependencies=[Depends(require_admin)])
def shield_cache_clear(db: Session = Depends(get_db)):
    from .db import Screening
    db.query(Screening).filter(Screening.status.in_(("PASSED", "CAUTION", "BLOCKED", "AUDIO_ONLY",
                                                     "UNSUPPORTED", "SCAN_FAILED", "NOT_SCREENED"))).delete()
    db.commit()
    shield_jobs.ensure_current(db)
    shield_jobs.cleanup_temp(db)
    return RedirectResponse("/admin/shield", status_code=303)


# ---- controlled player (OBS Browser Source)
def _player_key(key: str) -> None:
    if not config.SHIELD_PLAYER_TOKEN:
        raise HTTPException(404)
    if not hmac.compare_digest(key.encode(), config.SHIELD_PLAYER_TOKEN.encode()):
        raise HTTPException(403)


@app.get("/player")
def player_page(request: Request, key: str = ""):
    _player_key(key)
    return templates.TemplateResponse(request, "player.html", {})


@app.get("/shield/player/state")
def player_state(key: str = "", db: Session = Depends(get_db)):
    """What the player may show RIGHT NOW. Anything unexpected resolves to idle/audio."""
    _player_key(key)
    hdr = {"Cache-Control": "no-store"}
    now = queues.now_playing(db)
    prot = shield_auth.protection_status(db)
    base = {"mode": "idle", "protection": {"video_ready": prot["video_ready"], "killed": prot["killed"],
                                           "armed": prot["armed"]}}
    if now is None:
        return JSONResponse(base, headers=hdr)
    d = shield_auth.decide(db, now, "broadcast")
    out = dict(base, sub_id=now.id, title=now.title or "Untitled", artist=now.artist, by=now.submitter_name,
               reason=d.reason)
    q = f"?key={key}&g="
    if d.audio:
        out["audio_url"] = f"/shield/media/{now.id}/audio{q}{shield_auth.issue_grant(now.id, 'audio', d.sha256)}"
    if d.mode == "video":
        out.update(mode="video",
                   media_url=f"/shield/media/{now.id}/video{q}{shield_auth.issue_grant(now.id, 'video', d.sha256)}")
    elif d.mode == "audio_only":
        out.update(mode="audio", media_url=out["audio_url"])
    return JSONResponse(out, headers=hdr)


@app.get("/shield/media/{sub_id}/{kind}")
def shield_media(sub_id: int, kind: str, key: str = "", g: str = "", db: Session = Depends(get_db)):
    _player_key(key)
    if kind not in ("video", "audio"):
        raise HTTPException(404)
    sub = get_sub(db, sub_id)
    d = shield_auth.decide(db, sub, "broadcast")        # re-checked on EVERY request, incl. range requests
    if not (d.video if kind == "video" else d.audio):
        raise HTTPException(403, "Not authorized")
    if not shield_auth.verify_grant(g, sub_id, kind, d.sha256):
        raise HTTPException(403, "Grant invalid or expired")
    path = d.video_path if kind == "video" else d.audio_path
    return FileResponse(path, media_type=_media_type(path), headers={"Cache-Control": "no-store"})
