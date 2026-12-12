import hmac
import logging
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import config, db as dbmod, export, payments, queues
from .db import Submission, get_db, utcnow

log = logging.getLogger("chaosqueue")
BASE = Path(__file__).parent
templates = Jinja2Templates(directory=BASE / "templates")
templates.env.globals.update(config=config, money=lambda c: f"${c / 100:.2f}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    dbmod.init_db()
    payments.configure()
    local = urlparse(config.BASE_URL).hostname in ("localhost", "127.0.0.1", "::1")
    if config.PAYMENT_MODE not in ("mock", "stripe"):
        raise RuntimeError("PAYMENT_MODE must be 'mock' or 'stripe'")
    if config.PAYMENT_MODE == "mock" and not local:
        raise RuntimeError("PAYMENT_MODE=mock lets anyone mark a submission paid; "
                           "it is only allowed when BASE_URL is localhost")
    if config.PAYMENT_MODE == "stripe" and not config.STRIPE_WEBHOOK_SECRET:
        raise RuntimeError("PAYMENT_MODE=stripe requires STRIPE_WEBHOOK_SECRET")
    if not local and (len(config.SECRET_KEY) < 32 or not config.BASE_URL.startswith("https://")):
        raise RuntimeError("Non-local deployments need an https BASE_URL and a SECRET_KEY of 32+ chars")
    if config.ADMIN_PASSWORD and len(config.ADMIN_PASSWORD) < 12 and not local:
        raise RuntimeError("ADMIN_PASSWORD must be at least 12 characters")
    if not config.ADMIN_PASSWORD:
        log.warning("ADMIN_PASSWORD is not set: moderator login is disabled")
    yield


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


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "media-src 'self'; connect-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")


@app.middleware("http")
async def security(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path != "/stripe/webhook":
        # CSRF defence in depth (cookies are also SameSite=Lax): require same-origin Origin
        origin = request.headers.get("origin")
        if origin != config.BASE_URL:
            return Response("Cross-origin request rejected", status_code=403)
    if request.method == "POST" and request.url.path == "/submit":
        try:
            if int(request.headers.get("content-length", "0")) > (config.MAX_UPLOAD_MB + 1) * 1024 * 1024:
                return Response("Request too large", status_code=413)
        except ValueError:
            return Response("Bad request", status_code=400)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if config.BASE_URL.startswith("https://"):
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path.startswith("/admin"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


# ---------------------------------------------------------------- helpers
def require_mod(request: Request) -> None:
    if not request.session.get("mod"):
        raise HTTPException(status_code=303, headers={"Location": "/admin/login"})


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
    head = path.read_bytes()[:16] if path.stat().st_size else b""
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


async def save_upload(upload: UploadFile) -> tuple[str, str]:
    ext = Path(upload.filename or "").suffix.lower()
    if ext not in config.ALLOWED_AUDIO_EXT:
        raise ValueError(
            "Unsupported file type. Allowed: "
            + ", ".join(sorted(config.ALLOWED_AUDIO_EXT))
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
    return stored, (upload.filename or stored)[:255]


def mark_paid(db: Session, sub: Submission, payment_intent: str = "") -> None:
    if sub.payment_status == "pending":
        sub.payment_status = "paid"
        if payment_intent:
            sub.stripe_payment_intent = payment_intent
        db.commit()


# ---------------------------------------------------------------- public
@app.get("/")
def home(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "submit.html", {"error": None, "form": {}}
    )


@app.post("/submit")
async def submit(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(...),
    email: str = Form(""),
    title: str = Form(""),
    artist: str = Form(""),
    note: str = Form(""),
    source_type: str = Form(...),
    url: str = Form(""),
    tier: str = Form("free"),
    audio: UploadFile | None = File(None),
):
    submit_limiter.check(client_ip(request))
    form = dict(name=name, email=email, title=title, artist=artist, note=note,
                source_type=source_type, url=url, tier=tier)
    stored = original = ""
    try:
        if tier not in config.TIERS:
            raise ValueError("Please choose a queue option.")
        if tier != "free" and not email.strip():
            raise ValueError("An email address is required for paid options (for your receipt).")
        if not name.strip():
            raise ValueError("Please enter your name.")
        if source_type == "link":
            url = clean_url(url)
        elif source_type == "file":
            if audio is None or not audio.filename:
                raise ValueError("Please choose an audio file.")
            stored, original = await save_upload(audio)
        else:
            raise ValueError("Please choose link or file.")
    except ValueError as e:
        return templates.TemplateResponse(
            request, "submit.html", {"error": str(e), "form": form}, status_code=400
        )

    price = config.TIERS[tier]["price"]
    sub = Submission(
        submitter_name=name.strip()[:120],
        submitter_email=email.strip()[:254],
        title=title.strip()[:200],
        artist=artist.strip()[:200],
        note=note.strip()[:2000],
        source_type=source_type,
        url=url if source_type == "link" else "",
        file_name=stored,
        original_filename=original,
        tier=tier,
        price_cents=price,
        payment_status="pending" if price else "none",
    )
    db.add(sub)
    db.flush()
    redirect = f"/submitted/{sub.id}"
    if price:
        try:
            redirect = payments.start_checkout(sub)
        except Exception:
            log.exception("Could not start checkout")
            db.rollback()
            if stored:
                (config.UPLOAD_DIR / stored).unlink(missing_ok=True)
            return templates.TemplateResponse(
                request, "submit.html",
                {"error": "Payment is unavailable right now. Please try again, or pick the free option.",
                 "form": form},
                status_code=502,
            )
    db.commit()
    # Remember which submissions this browser made so the status page is not guessable data
    mine = request.session.get("mine", [])
    request.session["mine"] = (mine + [sub.id])[-20:]
    return RedirectResponse(redirect, status_code=303)


@app.get("/submitted/{sub_id}")
def submitted(sub_id: int, request: Request, db: Session = Depends(get_db)):
    if sub_id not in request.session.get("mine", []):
        raise HTTPException(404)
    sub = get_sub(db, sub_id)
    return templates.TemplateResponse(request, "submitted.html", {"sub": sub})


@app.get("/queue")
def public_queue(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "queue.html",
        {"paid": queues.paid_queue(db), "free": queues.free_queue(db),
         "played": queues.recently_played(db)},
    )


# ---------------------------------------------------------------- OBS overlay
def _public(s: Submission) -> dict:
    return {"id": s.id, "title": s.title or "Untitled", "artist": s.artist,
            "by": s.submitter_name, "tier": s.tier, "tier_label": s.tier_label}


@app.get("/overlay/data")
def overlay_data(db: Session = Depends(get_db)):
    """Public feed for the OBS overlay. Approved submissions only; no emails or links."""
    paid, free = queues.paid_queue(db), queues.free_queue(db)
    order = paid + free
    return JSONResponse(
        {"now": _public(order[0]) if order else None,
         "next": [_public(x) for x in order[1:11]],
         "paid_count": len(paid), "free_count": len(free)},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/overlay")
def overlay(request: Request):
    return templates.TemplateResponse(request, "overlay.html", {})


# ---------------------------------------------------------------- payments
@app.get("/mock-pay/{sub_id}")
def mock_pay_page(sub_id: int, request: Request, db: Session = Depends(get_db)):
    if config.PAYMENT_MODE != "mock":
        raise HTTPException(404)
    return templates.TemplateResponse(
        request, "mock_pay.html", {"sub": get_sub(db, sub_id)}
    )


@app.post("/mock-pay/{sub_id}")
def mock_pay(sub_id: int, db: Session = Depends(get_db)):
    if config.PAYMENT_MODE != "mock":
        raise HTTPException(404)
    mark_paid(db, get_sub(db, sub_id), "mock_pi")
    return RedirectResponse(f"/submitted/{sub_id}?paid=1", status_code=303)


@app.post("/stripe/webhook")
async def stripe_webhook(request: Request, db: Session = Depends(get_db)):
    if config.PAYMENT_MODE != "stripe":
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
    return {"ok": True}


# ---------------------------------------------------------------- admin
@app.get("/admin/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": None})


@app.post("/admin/login")
def login(request: Request, password: str = Form(...)):
    login_limiter.check(client_ip(request))
    ok = bool(config.ADMIN_PASSWORD) and hmac.compare_digest(
        password.encode(), config.ADMIN_PASSWORD.encode()
    )
    if not ok:
        return templates.TemplateResponse(
            request, "login.html", {"error": "Wrong password."}, status_code=401
        )
    request.session.clear()  # fresh session on privilege change
    request.session["mod"] = True
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/logout")
def logout(request: Request):
    request.session.pop("mod", None)
    return RedirectResponse("/", status_code=303)


@app.get("/admin", dependencies=[Depends(require_mod)])
def admin_home(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "admin.html",
        {"pending": queues.moderation_queue(db), "paid": queues.paid_queue(db),
         "free": queues.free_queue(db), "next": queues.next_up(db),
         "played": queues.recently_played(db),
         "refunds": db.query(Submission).filter(
             Submission.status == "rejected", Submission.payment_status == "paid").all()},
    )


@app.post("/admin/{sub_id}/approve", dependencies=[Depends(require_mod)])
def approve(sub_id: int, db: Session = Depends(get_db)):
    sub = get_sub(db, sub_id)
    if sub.status != "pending":
        raise HTTPException(409, "Not awaiting moderation")
    if sub.price_cents and sub.payment_status != "paid":
        raise HTTPException(409, "Payment has not been received for this submission")
    sub.status = "approved"
    sub.approved_at = utcnow()
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/{sub_id}/reject", dependencies=[Depends(require_mod)])
def reject(sub_id: int, reason: str = Form(""), db: Session = Depends(get_db)):
    sub = get_sub(db, sub_id)
    if sub.status not in ("pending", "approved"):
        raise HTTPException(409, "Cannot reject this submission")
    sub.status = "rejected"
    sub.moderator_note = reason.strip()[:1000]
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/{sub_id}/played", dependencies=[Depends(require_mod)])
def played(sub_id: int, db: Session = Depends(get_db)):
    sub = get_sub(db, sub_id)
    if sub.status != "approved":
        raise HTTPException(409, "Not in a queue")
    sub.status = "played"
    sub.played_at = utcnow()
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/{sub_id}/refund", dependencies=[Depends(require_mod)])
def refund(sub_id: int, db: Session = Depends(get_db)):
    sub = get_sub(db, sub_id)
    if sub.payment_status != "paid" or sub.status != "rejected":
        raise HTTPException(409, "Only paid, rejected submissions can be refunded")
    try:
        payments.refund(sub)
    except Exception as e:
        log.exception("Refund failed")
        raise HTTPException(502, f"Refund failed: {e}")
    sub.payment_status = "refunded"
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.get("/admin/file/{sub_id}", dependencies=[Depends(require_mod)])
def get_file(sub_id: int, db: Session = Depends(get_db)):
    sub = get_sub(db, sub_id)
    path = config.UPLOAD_DIR / sub.file_name
    if sub.source_type != "file" or not sub.file_name or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, filename=sub.original_filename)


@app.get("/admin/export.{fmt}", dependencies=[Depends(require_mod)])
def export_submissions(fmt: str, db: Session = Depends(get_db)):
    if fmt not in export.FORMATS:
        raise HTTPException(404)
    fn, mime = export.FORMATS[fmt]
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    return Response(
        fn(db), media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="submissions-{stamp}.{fmt}"'},
    )
