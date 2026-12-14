"""Queue logic.

Statuses: pending -> approved -> playing -> played (or needs_edit / rejected).

Play order of approved submissions:
  1. Super skips (oldest approval first)  -- head of the paid queue
  2. Skips       (oldest approval first)  -- rest of the paid queue
  3. Free        (oldest approval first, or random order if the moderator chose it)
The paid queue is always played before the free queue. The song that is
currently `playing` is fixed: new arrivals / reshuffles never change it.
"""
import random

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, shows
from .db import Submission, get_setting, set_setting, utcnow

_RANK = {"super": 0, "skip": 1, "free": 2}


def _here(db: Session):
    return Submission.show_id == shows.current_id(db)


def moderation_queue(db: Session) -> list[Submission]:
    q = select(Submission).where(Submission.status == "pending", _here(db)).order_by(
        Submission.created_at, Submission.id)
    return list(db.scalars(q))


def awaiting_edit(db: Session) -> list[Submission]:
    q = select(Submission).where(Submission.status == "needs_edit", _here(db)).order_by(Submission.id)
    return list(db.scalars(q))


def _approved(db: Session) -> list[Submission]:
    q = select(Submission).where(Submission.status == "approved", _here(db))
    randomized = get_setting(db, "free_order") == "random"

    def key(s: Submission):
        if s.tier == "free" and randomized:
            return (_RANK["free"], s.shuffle_key, s.id)
        return (_RANK[s.tier], s.approved_at or s.created_at, s.id)

    return sorted(db.scalars(q), key=key)


def paid_queue(db: Session) -> list[Submission]:
    return [s for s in _approved(db) if s.tier in ("super", "skip")]


def free_queue(db: Session) -> list[Submission]:
    return [s for s in _approved(db) if s.tier == "free"]


def upcoming(db: Session) -> list[Submission]:
    return _approved(db)


def now_playing(db: Session) -> Submission | None:
    q = select(Submission).where(Submission.status == "playing", _here(db)).order_by(Submission.started_at.desc())
    return db.scalars(q).first()


def start_next(db: Session) -> Submission | None:
    """Finish the current song (if any) and start the head of the queue."""
    now = utcnow()
    for cur in db.scalars(select(Submission).where(Submission.status == "playing", _here(db))):
        cur.status, cur.played_at = "played", now
    items = _approved(db)
    nxt = None
    if config.SHIELD_ENFORCE:
        # ChaosShield: only start a song whose media is authorized (video or audio-only).
        # Others stay in the queue, flagged, until safe media exists.
        from .chaosshield import auth
        for cand in items:
            if auth.decide(db, cand, "broadcast").mode != "none":
                nxt = cand
                break
    else:
        nxt = items[0] if items else None
    if nxt:
        nxt.status, nxt.started_at = "playing", now
    db.commit()
    return nxt


def reshuffle(db: Session) -> None:
    for s in db.scalars(select(Submission).where(Submission.status == "approved", Submission.tier == "free", _here(db))):
        s.shuffle_key = random.random()
    db.commit()


def recently_played(db: Session, limit: int = 10) -> list[Submission]:
    q = (select(Submission).where(Submission.status == "played", _here(db))
         .order_by(Submission.played_at.desc()).limit(limit))
    return list(db.scalars(q))


def show_state(db: Session) -> dict:
    return {
        "state": get_setting(db, "queue_state"),       # open | closed | ended
        "paid_only": get_setting(db, "paid_only") == "1",
        "free_order": get_setting(db, "free_order"),   # fifo | random
    }
