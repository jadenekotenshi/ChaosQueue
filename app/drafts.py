"""A guest's submission, kept while they log in or sign up, so they don't have to type it (or upload it) again.

It is not a submission yet: nobody but the visitor sees it, and it holds no place in the queue. The visitor's session
cookie carries a random token, of which only a hash is stored. Unfinished ones are deleted, file included, after KEEP (the app looks every hour)."""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import config
from .db import Draft, Submission, utcnow

KEEP = timedelta(hours=12)              # as long as the session cookie that leads back to it
FIELDS = ("name", "email", "youtube_username", "title", "artist", "note", "source_type", "url", "tier", "pay_with")
LIMITS = {"name": 120, "email": 254, "youtube_username": 100, "title": 200, "artist": 200, "note": 2000}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def save(db: Session, form: dict, stored: str, original: str, clean: bool, terms_version: str) -> str:
    """Returns the token for the visitor's session."""
    token = secrets.token_urlsafe(24)
    data = {k: str(form.get(k) or "").strip()[:LIMITS.get(k, 2000)] for k in FIELDS}
    db.add(Draft(token_hash=_hash(token), data=json.dumps(data), file_name=stored, original_filename=original,
                 malware_checked=stored if clean else "", terms_version=terms_version))
    db.commit()
    return token


def load(db: Session, token) -> Draft | None:
    if not isinstance(token, str) or not token:
        return None
    return db.scalars(select(Draft).where(Draft.token_hash == _hash(token), Draft.created_at > utcnow() - KEEP)).first()


def form(d: Draft) -> dict:
    return {**json.loads(d.data), "saved_file": d.original_filename if d.file_name else ""}


def claim(db: Session, d: Draft) -> bool:
    """Take it, once, in the caller's transaction: two clicks must not send the song twice. The file is left alone."""
    return db.execute(delete(Draft).where(Draft.id == d.id)).rowcount == 1


def discard(db: Session, d: Draft, keep_file: str = "") -> None:
    name = d.file_name
    claim(db, d)
    db.commit()
    if name and name != keep_file:
        _remove(db, name)


def prune(db: Session) -> int:
    old = list(db.scalars(select(Draft).where(Draft.created_at <= utcnow() - KEEP)))
    for d in old:
        discard(db, d)
    return len(old)


def _remove(db: Session, name: str) -> None:
    if db.scalars(select(Submission.id).where(Submission.file_name == name).limit(1)).first() is None:
        (config.UPLOAD_DIR / name).unlink(missing_ok=True)
