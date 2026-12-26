"""User accounts: password hashing (scrypt, stdlib), user management, administrator network rule."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import secrets

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config
from .db import LoginAttempt, User, utcnow

STAFF_ROLES = ("moderator", "operator", "administrator")
ROLES = ("submitter",) + STAFF_ROLES
# submitter: a public self-registered account. Submits songs, sees and edits its own, gets emailed when one is sent
#   back. Has NO access to any moderator, operator or administrator page.
# moderator: review/approve/reject submissions, from anywhere.
# operator: runs the queue (next track, open/close, paid-only, order, end/new show). Local network only.
# administrator: everything (includes operator and moderator abilities). Local network only.
MOD_ROLES = ("moderator", "administrator")
OPERATE_ROLES = ("operator", "administrator")
LOCAL_ONLY_ROLES = ("administrator",)      # plus operators when OPERATOR_REMOTE_LOGIN=0: see local_only()
MIN_PASSWORD = 12
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,38}[a-z0-9]$")
_N, _R, _P = 2 ** 15, 8, 1


def local_only(role: str) -> bool:
    """Roles that may only sign in / act from the local network (never via Cloudflare). Administrators always;
    operators only if OPERATOR_REMOTE_LOGIN=0."""
    return role in LOCAL_ONLY_ROLES or (role == "operator" and not config.OPERATOR_REMOTE_LOGIN)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=64 * 1024 * 1024, dklen=32)
    return "scrypt${}${}${}${}${}".format(_N, _R, _P, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def no_password() -> str:
    """For an account made with Google, Apple or Facebook: matches no password. Random, because sessions are tied to it."""
    return "none$" + secrets.token_hex(16)


def has_password(user: User) -> bool:
    return user.password_hash.startswith("scrypt$")


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, dk = stored.split("$")
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                              maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except Exception:
        return False


_DUMMY = hash_password(secrets.token_hex(16))      # equalises timing for unknown usernames


def normalize(username: str) -> str:
    return (username or "").strip().lower()


def check_username(username: str) -> str:
    u = normalize(username)
    if not _USERNAME.match(u):
        raise ValueError("Usernames are 3-40 characters: letters, digits, dot, dash, underscore.")
    return u


def check_password(password: str) -> str:
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"Passwords must be at least {MIN_PASSWORD} characters.")
    return password


def check_login(db: Session, username: str, password: str) -> tuple[User | None, str, User | None]:
    """(user, reason, account): `user` is the active account if the credentials are right, else None; `reason` is
    ok | unknown_user | bad_password | disabled; `account` is the matching account even when the attempt failed.
    The same work is done whether or not the account exists (timing), and a disabled account only reports "disabled"
    after the password was right, so the log never says more than the person at the keyboard could learn."""
    account = db.scalars(select(User).where(User.username == normalize(username))).first()
    ok = verify_password(password, account.password_hash if account and has_password(account) else _DUMMY)
    if account is None:
        return None, "unknown_user", None
    if not ok:
        return None, "bad_password", account
    if not account.active:
        return None, "disabled", account
    return account, "ok", account


def authenticate(db: Session, username: str, password: str) -> User | None:
    """Return the active user if the credentials are right. Same work whether or not the user exists."""
    return check_login(db, username, password)[0]


# ---- login log
LOG_KEEP_DAYS = 180
LOG_MAX_ROWS = 20000          # hard cap so a flood of attempts can never grow the database without limit
_log_writes = 0


def _clean(text: str, n: int) -> str:
    return "".join(ch for ch in (text or "") if ch.isprintable())[:n]


def record_login(db: Session, *, username: str, outcome: str, reason: str, ip: str, via_cloudflare: bool,
                 account: User | None = None, user_agent: str = "") -> None:
    """Write one row to the login log. Never raises: a logging problem must not stop anyone signing in (or out)."""
    global _log_writes
    try:
        db.add(LoginAttempt(username=_clean(username, 40), user_id=account.id if account else 0,
                            role=account.role if account else "", ip=_clean(ip, 64), via_cloudflare=int(via_cloudflare),
                            outcome=outcome, reason=reason, user_agent=_clean(user_agent, 200)))
        db.commit()
        _log_writes += 1
        if _log_writes % 100 == 0:
            prune_login_log(db)
    except Exception:       # noqa: BLE001
        db.rollback()


def prune_login_log(db: Session) -> None:
    """Drop rows older than LOG_KEEP_DAYS, and the oldest rows beyond LOG_MAX_ROWS."""
    from datetime import timedelta
    from sqlalchemy import delete
    db.execute(delete(LoginAttempt).where(LoginAttempt.at < utcnow() - timedelta(days=LOG_KEEP_DAYS)))
    total = db.scalar(select(func.count()).select_from(LoginAttempt)) or 0
    if total > LOG_MAX_ROWS:
        cutoff = db.scalars(select(LoginAttempt.id).order_by(LoginAttempt.id.desc()).offset(LOG_MAX_ROWS - 1).limit(1)).first()
        if cutoff:
            db.execute(delete(LoginAttempt).where(LoginAttempt.id < cutoff))
    db.commit()


def create_user(db: Session, username: str, password: str, role: str) -> User:
    if role not in ROLES:
        raise ValueError("Unknown role.")
    u = check_username(username)
    check_password(password)
    if db.scalars(select(User).where(User.username == u)).first():
        raise ValueError("That username is taken.")
    user = User(username=u, password_hash=hash_password(password), role=role, active=1)
    db.add(user)
    db.commit()
    return user


EMAIL_TOKEN_DAYS = 3


def register(db: Session, username: str, password: str, email: str) -> User:
    """A new self-service account. The role is always "submitter": it can never come from the form."""
    from . import notify
    u = check_username(username)
    check_password(password)
    if normalize(password) == u:
        raise ValueError("Your password can't be the same as your username.")
    email = (email or "").strip()
    if not notify.valid_address(email):
        raise ValueError("Please enter a valid email address.")
    if db.scalars(select(User).where(User.username == u)).first():
        raise ValueError("That username is taken.")
    user = User(username=u, password_hash=hash_password(password), role="submitter", active=1, email=email)
    db.add(user)
    db.commit()
    return user


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_email_token(db: Session, user: User) -> str:
    """Start (or restart) verifying the account's email: a one-time token, stored only as a hash."""
    token = secrets.token_urlsafe(32)
    user.email_token_hash = _hash_token(token)
    user.email_token_at = utcnow()
    user.email_verified = 0
    db.commit()
    return token


def verify_email(db: Session, token: str) -> User | None:
    """The account whose email this token confirms (now marked verified), or None if it is wrong, used or old."""
    from datetime import timedelta
    if not token or len(token) > 100:
        return None
    user = db.scalars(select(User).where(User.email_token_hash == _hash_token(token))).first()
    if user is None or not user.email_token_at or utcnow() - user.email_token_at > timedelta(days=EMAIL_TOKEN_DAYS):
        return None
    user.email_verified, user.email_token_hash, user.email_token_at = 1, "", None
    db.commit()
    return user


def rename_user(db: Session, user: User, new_name: str) -> None:
    u = check_username(new_name)
    if u == user.username:
        return
    if db.scalars(select(User).where(User.username == u, User.id != user.id)).first():
        raise ValueError("That username is taken.")
    user.username = u


def check_can_delete(db: Session, user: User, actor: User) -> None:
    """Raise ValueError unless `actor` may delete `user`."""
    if user.id == actor.id:
        raise ValueError("You cannot delete your own account.")
    if user.role == "administrator" and user.active and active_admins(db) <= 1:
        raise ValueError("There must be at least one active administrator.")


def active_admins(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(User)
                     .where(User.role == "administrator", User.active == 1)) or 0


def bootstrap(db: Session) -> bool:
    """Create the first administrator from ADMIN_PASSWORD when there are no users at all."""
    if db.scalar(select(func.count()).select_from(User)) or not config.ADMIN_PASSWORD:
        return False
    create_user(db, config.ADMIN_USERNAME, config.ADMIN_PASSWORD, "administrator")
    return True


# ---- administrator network rule
def _nets():
    out = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")]
    for n in config.ADMIN_ALLOWED_NETS:
        out.append(ipaddress.ip_network(n, strict=False))
    return out


def validate_nets() -> None:
    _nets()        # raises ValueError at startup for a bad CIDR


CLOUDFLARE_HEADERS = ("cf-connecting-ip", "cf-ray", "cf-visitor", "cf-ipcountry")


def admin_network_ok(ip: str, headers) -> bool:
    """Administrators may only act from loopback or ADMIN_ALLOWED_NETS, and never via Cloudflare
    (a request carrying Cloudflare headers came from the public internet, whatever address it claims)."""
    if any(h in headers for h in CLOUDFLARE_HEADERS):
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    return any(addr.version == n.version and addr in n for n in _nets())


def _cert_owner(fingerprint: str) -> str:
    """The username a certificate was issued to, from ADMIN_CERTS_FILE ("fingerprint username device date" per line).
    Read every time, so removing a line locks that device out at once. Anything unreadable means nobody."""
    try:
        with open(config.ADMIN_CERTS_FILE, encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0].lower() == fingerprint:
                    return parts[1]
    except (OSError, UnicodeDecodeError):
        pass
    return ""


def cert_user(headers) -> str:
    """The username whose certificate this request arrived with, or "". Only believed from our Caddy, which proves
    itself with the shared key and overwrites these headers, so a visitor can't make them up."""
    key = config.ADMIN_CERT_PROXY_KEY
    if not key or not config.ADMIN_CERTS_FILE:
        return ""
    if not hmac.compare_digest(headers.get("x-cert-proxy-key", "").encode(), key.encode()):
        return ""
    fingerprint = headers.get("x-client-cert", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        return ""
    return _cert_owner(fingerprint).casefold()


def admin_cert_ok(user: User, headers) -> bool:
    return cert_user(headers) == user.username.casefold()


def from_public(ip: str, headers) -> bool:
    """Is this one of the visitors the "Shut down public access" switch turns away? Behind a tunnel: whoever came
    through Cloudflare. On a server on the internet (certificates on): everyone but certificate holders and the
    allowed networks."""
    if any(h in headers for h in CLOUDFLARE_HEADERS):
        return True
    return bool(config.ADMIN_CERT_PROXY_KEY) and not admin_network_ok(ip, headers) and not cert_user(headers)


def admin_access_ok(user: User, ip: str, headers) -> bool:
    """The rule for local-only accounts: the local network, or that person's own certificate. Checked at login and
    again on every request, so a stolen session cookie is useless elsewhere."""
    return admin_network_ok(ip, headers) or admin_cert_ok(user, headers)


def validate_certs() -> None:
    if config.ADMIN_CERT_PROXY_KEY and len(config.ADMIN_CERT_PROXY_KEY) < 32:
        raise ValueError("ADMIN_CERT_PROXY_KEY must be at least 32 characters")


def session_stamp(user: User) -> str:
    """Tied to the current password: changing or resetting a password signs that account out everywhere else."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:24]
