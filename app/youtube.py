"""YouTube usernames: clean what people type, and tell whether we have seen the person before.

People type a handle ("@AngelFan"), a display name ("Angel Fan") or sometimes paste a channel link. We store the
cleaned name as typed (without a leading "@") and a case-insensitive key used only to recognise returning people.
"""
import re
import unicodedata
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Submission

MAX_LEN = 100
_HANDLE_IN_URL = re.compile(r"^/@([^/?#\s]+)")


def clean(raw: str) -> str:
    """The username as we store and show it; raises ValueError with a message the submitter can act on."""
    s = unicodedata.normalize("NFKC", raw or "")
    s = " ".join(s.split())                                   # trim, collapse runs of whitespace
    if re.match(r"^[a-z]+://", s, re.I) or re.match(r"^(www\.)?youtube\.com/", s, re.I):
        u = urlparse(s if "://" in s else "https://" + s)
        m = _HANDLE_IN_URL.match(u.path or "")
        if not (u.hostname or "").endswith("youtube.com") or not m:
            raise ValueError("Please enter your YouTube username (the name you use in the live chat), not a link.")
        s = m.group(1)
    s = s.lstrip("@").strip()
    if not s:
        raise ValueError("Please enter your YouTube username (the name you use in the live chat).")
    if len(s) > MAX_LEN:
        raise ValueError(f"That YouTube username is too long (up to {MAX_LEN} characters).")
    if any(unicodedata.category(ch).startswith("C") for ch in s):
        raise ValueError("That YouTube username has characters we can't accept.")
    return s


def key(name: str) -> str:
    """Case-insensitive identity of a cleaned username."""
    return unicodedata.normalize("NFKC", name).casefold()


def seen_before(db: Session, name: str, exclude_id: int | None = None) -> bool:
    """True if someone with this username has made a real submission before (any show, any outcome).
    A paid checkout that was never completed does not count: that person was never actually seen."""
    q = select(Submission.id).where(Submission.youtube_key == key(name), Submission.payment_status != "pending")
    if exclude_id is not None:
        q = q.where(Submission.id != exclude_id)
    return db.scalars(q.limit(1)).first() is not None
