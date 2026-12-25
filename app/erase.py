"""Erase one person's data on request (what /privacy#delete promises). Administrators only; there is no undo.

An account and its songs are found together. Guests have no account, so their songs are found by email address, YouTube
username or name, and the administrator ticks which ones are really theirs: anybody can type any name into the form.

A song's row stays, emptied, so show history and the money still add up: its number, show, times, tier, amount, payment
status and Stripe references. Everything the person wrote or sent goes, including the uploaded file."""
from __future__ import annotations

import re
import secrets
from datetime import timedelta
from typing import NamedTuple

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from . import config, social, youtube
from .db import AuditEntry, LoginAttempt, Screening, Submission, User, utcnow

ERASED = "Erased"
WAITING = ("pending", "needs_edit", "approved", "held")      # still to be played: erasing one takes it out of the queue
SONG_ROUTES = "%{sub_id}%"
USER_ROUTES = "/admin/users/{uid}%"


class Match(NamedTuple):
    sub: Submission
    why: str
    sure: bool           # ticked to begin with
    problem: str         # why it can't be erased yet ("" = it can)


def problem(sub: Submission) -> str:
    if sub.status == "playing":
        return "on air now: wait until it has finished"
    if sub.status in WAITING and sub.payment_status == "paid" and sub.price_cents:
        return "paid for but not played yet: play it, or remove and refund it, first"
    return ""


def find_account(db: Session, q: str) -> User | None:
    """The submitter account with this username or email address (only if exactly one has it)."""
    q = q.strip().lower()
    if not q:
        return None
    rows = list(db.scalars(select(User).where(User.role == "submitter",
                                              or_(User.username == q.lstrip("@"), func.lower(User.email) == q))))
    return rows[0] if len(rows) == 1 else None


def find_songs(db: Session, user: User | None, q: str = "") -> list[Match]:
    """Songs that are, or might be, this person's. Best reason wins; erased ones are left out."""
    found: dict[int, Match] = {}

    def add(where, why: str, sure: bool) -> None:
        for s in db.scalars(select(Submission).where(where, Submission.erased_at.is_(None)).order_by(Submission.id)):
            found.setdefault(s.id, Match(s, why, sure and not problem(s), problem(s)))

    q = q.strip()
    if user is not None:
        add(Submission.user_id == user.id, "sent from this account", True)
        if user.email:
            add(func.lower(Submission.submitter_email) == user.email.lower(), "same email address", bool(user.email_verified))
    if q:
        if "@" in q[1:]:
            add(func.lower(Submission.submitter_email) == q.lower(), "same email address", True)
        try:
            add(Submission.youtube_key == youtube.key(youtube.clean(q)), "same YouTube username", True)
        except ValueError:
            pass
        add(func.lower(Submission.submitter_name) == q.lower(), "same name only", False)
    # an account's songs may carry a YouTube username that guest songs share: likely, but not certain
    keys = {m.sub.youtube_key for m in found.values() if m.sub.youtube_key and m.why == "sent from this account"}
    if keys:
        add(Submission.youtube_key.in_(keys), "same YouTube username as this account's songs", False)
    return [found[i] for i in sorted(found)]


def erase(db: Session, user: User | None, subs: list[Submission]) -> int:
    """All of it in one transaction, then the files. Raises ValueError (nothing changed) if any part isn't allowed."""
    if user is not None and user.role != "submitter":
        raise ValueError("Staff accounts can't be erased here. Set the role to submitter first.")
    own = list(db.scalars(select(Submission).where(Submission.user_id == user.id))) if user is not None else []
    for s in subs + own:                                     # an account's blocked song would otherwise be left with their name on it
        if problem(s):
            raise ValueError(f"Song #{s.id} can't be erased yet ({problem(s)}). Nothing was changed.")
    db.execute(text("PRAGMA secure_delete=ON"))              # overwrite the old text in the file, don't just unlink it
    ids, files = [s.id for s in subs], set()
    for s in subs:
        files.add(s.file_name)
        _blank(s)
    if ids:
        files |= set(db.scalars(select(Screening.audio_file).where(Screening.submission_id.in_(ids))))
        db.execute(delete(Screening).where(Screening.submission_id.in_(ids)))
        for i in ids:                                        # the audit trail names songs by title, and links in details
            db.execute(update(AuditEntry).where(AuditEntry.action.like(SONG_ROUTES), AuditEntry.target.like(f"%(#{i})"))
                       .values(target=f"erased song (#{i})", detail=""))
    if user is not None:
        _forget_account(db, user)
    db.flush()
    files -= set(db.scalars(select(Submission.file_name))) | set(db.scalars(select(Screening.audio_file)))   # still in use
    db.commit()
    for name in files:
        if name:
            (config.UPLOAD_DIR / name).unlink(missing_ok=True)
    return len(ids)


def _blank(s: Submission) -> None:
    if s.status in WAITING:
        s.status, s.held_status = "removed", ""
    s.submitter_name, s.title = ERASED, "Erased song"
    s.submitter_email = s.youtube_username = s.youtube_key = s.artist = s.note = s.moderator_note = s.warning_note = s.retitled_from = ""
    s.url = s.file_name = s.original_filename = s.fetch_status = s.fetch_note = s.malware_checked = ""
    s.user_id = s.first_time = 0
    s.edit_token = secrets.token_urlsafe(24)                 # the private link they were given stops working
    s.erased_at = s.updated_at = utcnow()


def _forget_account(db: Session, u: User) -> None:
    # Account numbers can be used again after a deletion, so older rows with this number may be about somebody else
    since = (u.created_at or utcnow()) - timedelta(minutes=5)
    db.execute(delete(LoginAttempt).where(or_(LoginAttempt.username == u.username,
                                              and_(LoginAttempt.user_id == u.id, LoginAttempt.at >= since))))
    db.execute(update(AuditEntry).where(AuditEntry.user_id == u.id, AuditEntry.at >= since)
               .values(username="erased", ip="", detail=""))
    db.execute(update(AuditEntry).where(AuditEntry.action.like(USER_ROUTES), AuditEntry.at >= since,
                                        AuditEntry.target.like(f"%(#{u.id}, %")).values(target=f"erased user (#{u.id})", detail=""))
    db.execute(update(AuditEntry).where(AuditEntry.action == "/admin/users/create",
                                        AuditEntry.detail.contains(f"{u.username!r}", autoescape=True)).values(detail=""))
    db.execute(update(Screening).where(Screening.override_by == u.username).values(override_by="erased"))
    release_songs(db, u.id)
    social.forget(db, u.id, commit=False)
    db.delete(u)


def release_songs(db: Session, user_id: int) -> None:
    """Songs of a deleted account become guest songs. Otherwise the next person to be given that account number would
    see and edit them."""
    db.execute(update(Submission).where(Submission.user_id == user_id).values(user_id=0))


def valid_confirmation(typed: str) -> bool:
    return re.sub(r"\s+", "", typed or "").upper() == "ERASE"
