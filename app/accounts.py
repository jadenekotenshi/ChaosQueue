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
from .db import User, utcnow

ROLES = ("moderator", "operator", "administrator")
# moderator: review/approve/reject submissions, from anywhere.
# operator: runs the queue (next track, open/close, paid-only, order, end/new show). Local network only.
# administrator: everything (includes operator and moderator abilities). Local network only.
MOD_ROLES = ("moderator", "administrator")
OPERATE_ROLES = ("operator", "administrator")
LOCAL_ONLY_ROLES = ("operator", "administrator")
MIN_PASSWORD = 12
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,38}[a-z0-9]$")
_N, _R, _P = 2 ** 15, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=64 * 1024 * 1024, dklen=32)
    return "scrypt${}${}${}${}${}".format(_N, _R, _P, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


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


def authenticate(db: Session, username: str, password: str) -> User | None:
    """Return the active user if the credentials are right. Same work whether or not the user exists."""
    user = db.scalars(select(User).where(User.username == normalize(username))).first()
    ok = verify_password(password, user.password_hash if user else _DUMMY)
    return user if (user and user.active and ok) else None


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


def session_stamp(user: User) -> str:
    """Tied to the current password: changing or resetting a password signs that account out everywhere else."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:24]
