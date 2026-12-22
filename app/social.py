"""Sign in with Google, Apple or Facebook (OAuth 2 / OpenID Connect, authorization-code flow).

Rules:
* Submitter accounts only. Staff accounts always use their password (administrators also need the local network), so a
  taken-over Google or Facebook account can never reach a staff page.
* A provider account is recognised by its permanent id at that provider ("subject"), never by its email address.
* The first time, it is attached to an existing submitter account only if BOTH sides have confirmed the same address.
  Facebook does not say whether an address is confirmed, so it never matches by email. Otherwise a new account is made.
* We keep the provider's id for the person and, on the account, name-derived username and email. No provider tokens are
  stored, and nothing is ever posted or read beyond the basic profile.

The ID token is read without checking its signature because it comes straight from the provider's token endpoint over
TLS, in answer to our own secret (OpenID Connect Core 3.1.3.7, point 6). It is never accepted from the browser."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import accounts, config, notify
from .db import SocialIdentity, User

log = logging.getLogger("chaosqueue")
logging.getLogger("httpx").setLevel(logging.WARNING)       # it logs request addresses at INFO

LABELS = {"google": "Google", "apple": "Apple", "facebook": "Facebook"}
COOKIE = "cq_signin"
STATE_MAX_AGE = 10 * 60
TIMEOUT = 10


class SocialError(Exception):
    """`code` picks the message the person sees (see main.SOCIAL_NOTES)."""
    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


@dataclass
class Profile:
    provider: str
    subject: str
    email: str = ""
    email_verified: bool = False
    name: str = ""


# ---------------------------------------------------------------- configuration
def _settings(p: str) -> dict:
    return {"google": {"GOOGLE_CLIENT_ID": config.GOOGLE_CLIENT_ID, "GOOGLE_CLIENT_SECRET": config.GOOGLE_CLIENT_SECRET},
            "facebook": {"FACEBOOK_APP_ID": config.FACEBOOK_APP_ID, "FACEBOOK_APP_SECRET": config.FACEBOOK_APP_SECRET},
            "apple": {"APPLE_CLIENT_ID": config.APPLE_CLIENT_ID, "APPLE_TEAM_ID": config.APPLE_TEAM_ID,
                      "APPLE_KEY_ID": config.APPLE_KEY_ID, "APPLE_PRIVATE_KEY": config.APPLE_PRIVATE_KEY}}[p]


def enabled(p: str) -> bool:
    return p in LABELS and all(_settings(p).values())


def providers() -> list[tuple[str, str]]:
    return [(p, name) for p, name in LABELS.items() if enabled(p)]


def startup_warnings() -> list[str]:
    """A half-finished or broken set-up hides that button; it must never stop the show from starting."""
    out = []
    for p, name in LABELS.items():
        missing = [k for k, v in _settings(p).items() if not v]
        if missing and len(missing) < len(_settings(p)):
            out.append(f"{name} sign-in is off: {', '.join(missing)} not set")
    if enabled("apple"):
        try:
            apple_client_secret()
        except Exception as e:                              # noqa: BLE001  (never include the key)
            out.append(f"Apple sign-in will fail: APPLE_PRIVATE_KEY could not be read ({type(e).__name__})")
    return out


def callback_url(p: str) -> str:
    return f"{config.BASE_URL}/auth/{p}/callback"


# ---------------------------------------------------------------- step 1: send the person to the provider
def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.SECRET_KEY, salt="social-sign-in")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def begin(p: str, link_to: User | None = None) -> tuple[str, str]:
    """(provider address, signed cookie value). The cookie ties the answer to this browser and this attempt."""
    st = {"p": p, "s": secrets.token_urlsafe(24), "n": secrets.token_urlsafe(24), "v": secrets.token_urlsafe(48)}
    if link_to is not None:
        st["uid"], st["pws"] = link_to.id, accounts.session_stamp(link_to)
    q = {"response_type": "code", "redirect_uri": callback_url(p), "state": st["s"]}
    if p == "google":
        base = "https://accounts.google.com/o/oauth2/v2/auth"
        q |= {"client_id": config.GOOGLE_CLIENT_ID, "scope": "openid email profile", "nonce": st["n"],
              "code_challenge": _b64(hashlib.sha256(st["v"].encode()).digest()), "code_challenge_method": "S256",
              "prompt": "select_account"}
    elif p == "apple":
        base = "https://appleid.apple.com/auth/authorize"
        # Apple only gives the name and email if it answers with a cross-site form POST
        q |= {"client_id": config.APPLE_CLIENT_ID, "scope": "name email", "nonce": st["n"], "response_mode": "form_post"}
    else:
        base = "https://www.facebook.com/dialog/oauth"
        q |= {"client_id": config.FACEBOOK_APP_ID, "scope": "public_profile,email"}
    return f"{base}?{urlencode(q)}", _signer().dumps(st)


def check_state(p: str, cookie: str, state: str) -> dict:
    try:
        st = _signer().loads(cookie or "", max_age=STATE_MAX_AGE)
    except BadSignature:                                    # includes expired
        raise SocialError("expired", "no valid sign-in cookie")
    if st.get("p") != p or not hmac.compare_digest(str(st.get("s", "")).encode(), (state or "").encode()):
        raise SocialError("expired", "state does not match")
    return st


# ---------------------------------------------------------------- step 2: turn the code into a profile
def _post(url: str, data: dict) -> dict:
    return _json(httpx.post(url, data=data, timeout=TIMEOUT, follow_redirects=False))


def _get(url: str, params: dict, token: str) -> dict:
    return _json(httpx.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT,
                           follow_redirects=False))


def _json(r: httpx.Response) -> dict:
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or not isinstance(body, dict):
        err = body.get("error") if isinstance(body, dict) else ""
        err = err.get("type", "") if isinstance(err, dict) else err       # a short code such as invalid_grant, never tokens
        raise SocialError("failed", f"provider answered {r.status_code} {str(err)[:60]!r}")
    return body


def apple_client_secret(now: int | None = None) -> str:
    """Apple has no fixed secret: each request is signed with the private key (ES256), here valid for five minutes."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    now = int(now or time.time())
    key = serialization.load_pem_private_key(config.APPLE_PRIVATE_KEY.encode(), password=None)
    head = {"alg": "ES256", "kid": config.APPLE_KEY_ID}
    body = {"iss": config.APPLE_TEAM_ID, "iat": now, "exp": now + 300, "aud": "https://appleid.apple.com",
            "sub": config.APPLE_CLIENT_ID}
    msg = ".".join(_b64(json.dumps(x, separators=(",", ":")).encode()) for x in (head, body))
    r, s = utils.decode_dss_signature(key.sign(msg.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{msg}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def _claims(id_token: str, issuers: tuple[str, ...], audience: str, nonce: str) -> dict:
    try:
        part = id_token.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        ok = (c["iss"] in issuers and c["aud"] == audience and float(c["exp"]) > time.time() - 60
              and hmac.compare_digest(str(c.get("nonce", "")).encode(), nonce.encode()) and c["sub"])
    except Exception:                                       # noqa: BLE001
        raise SocialError("failed", "unreadable id token")
    if not ok:
        raise SocialError("failed", "id token is not for this sign-in")
    return c


def fetch_profile(p: str, code: str, st: dict, apple_user: str = "") -> Profile:
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": callback_url(p)}
    try:
        if p == "facebook":
            tok = _post("https://graph.facebook.com/oauth/access_token", {
                **data, "client_id": config.FACEBOOK_APP_ID, "client_secret": config.FACEBOOK_APP_SECRET})["access_token"]
            proof = hmac.new(config.FACEBOOK_APP_SECRET.encode(), tok.encode(), hashlib.sha256).hexdigest()
            me = _get("https://graph.facebook.com/me", {"fields": "id,name,email", "appsecret_proof": proof}, tok)
            return Profile(p, str(me["id"]), str(me.get("email") or ""), False, str(me.get("name") or ""))
        if p == "google":
            r = _post("https://oauth2.googleapis.com/token", {
                **data, "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
                "code_verifier": st["v"]})
            c = _claims(r["id_token"], ("https://accounts.google.com", "accounts.google.com"), config.GOOGLE_CLIENT_ID, st["n"])
            name = str(c.get("name") or "")
        else:
            r = _post("https://appleid.apple.com/auth/token", {
                **data, "client_id": config.APPLE_CLIENT_ID, "client_secret": apple_client_secret()})
            c = _claims(r["id_token"], ("https://appleid.apple.com",), config.APPLE_CLIENT_ID, st["n"])
            name = _apple_name(apple_user)
    except SocialError:
        raise
    except httpx.HTTPError as e:
        raise SocialError("unreachable", type(e).__name__)
    except Exception as e:                                  # noqa: BLE001  (a missing field, a bad key...)
        raise SocialError("failed", type(e).__name__)
    return Profile(p, str(c["sub"]), str(c.get("email") or ""), str(c.get("email_verified")).lower() == "true", name)


def _apple_name(raw: str) -> str:
    """Apple sends the name once, on the very first sign-in, through the browser: good enough for a username, no more."""
    try:
        n = json.loads(raw)["name"]
        return f"{n.get('firstName') or ''} {n.get('lastName') or ''}".strip()
    except Exception:                                       # noqa: BLE001
        return ""


# ---------------------------------------------------------------- step 3: which account is this?
def find(db: Session, prof: Profile) -> User | None:
    row = db.scalars(select(SocialIdentity).where(SocialIdentity.provider == prof.provider,
                                                  SocialIdentity.subject == prof.subject)).first()
    return db.get(User, row.user_id) if row else None


def match_by_email(db: Session, prof: Profile) -> User | None:
    """The one submitter account whose confirmed address is the provider's confirmed address."""
    if not (prof.email and prof.email_verified):
        return None
    from sqlalchemy import func
    rows = list(db.scalars(select(User).where(func.lower(User.email) == prof.email.lower(), User.email_verified == 1,
                                              User.role == "submitter", User.active == 1)))
    return rows[0] if len(rows) == 1 else None


def attach(db: Session, user: User, prof: Profile) -> None:
    owner = find(db, prof)
    if owner is not None:
        if owner.id != user.id:
            raise SocialError("taken")
        return
    if prof.provider in connected(db, user):
        raise SocialError("second")
    db.add(SocialIdentity(user_id=user.id, provider=prof.provider, subject=prof.subject[:255]))
    db.commit()


def create(db: Session, prof: Profile) -> User:
    """A new submitter account without a password (one can be set later)."""
    email = prof.email if notify.valid_address(prof.email) else ""
    user = User(username=_free_username(db, prof), password_hash=accounts.no_password(), role="submitter", active=1,
                email=email, email_verified=int(bool(email) and prof.email_verified))
    db.add(user)
    db.flush()
    db.add(SocialIdentity(user_id=user.id, provider=prof.provider, subject=prof.subject[:255]))
    db.commit()
    return user


def _free_username(db: Session, prof: Profile) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKD", prof.name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", ".", text).strip(".")[:30].strip(".")
    if len(base) < 3:
        base = "listener"                                   # never derived from the address: usernames are shown to staff
    for name in [base] + [f"{base}.{secrets.randbelow(9000) + 1000}" for _ in range(20)]:
        if not db.scalars(select(User).where(User.username == name)).first():
            return accounts.check_username(name)
    raise SocialError("failed", "no free username")


def connected(db: Session, user: User) -> list[str]:
    have = set(db.scalars(select(SocialIdentity.provider).where(SocialIdentity.user_id == user.id)))
    return [p for p in LABELS if p in have]


def disconnect(db: Session, user: User, p: str) -> None:
    have = connected(db, user)
    if p in have and len(have) == 1 and not accounts.has_password(user):
        raise SocialError("last")
    forget(db, user.id, p)


def forget(db: Session, user_id: int, p: str = "", commit: bool = True) -> None:
    from sqlalchemy import delete
    q = delete(SocialIdentity).where(SocialIdentity.user_id == user_id)
    db.execute(q.where(SocialIdentity.provider == p) if p else q)
    if commit:
        db.commit()
