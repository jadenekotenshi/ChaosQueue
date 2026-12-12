"""Queue logic.

Approved submissions form one play order:
  1. Super skips (oldest approval first)  -- head of the paid queue
  2. Skips       (oldest approval first)  -- rest of the paid queue
  3. Free        (oldest approval first)
The paid queue is always played before the free queue.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Submission

_RANK = {"super": 0, "skip": 1, "free": 2}


def moderation_queue(db: Session) -> list[Submission]:
    q = select(Submission).where(Submission.status == "pending").order_by(
        Submission.created_at, Submission.id
    )
    return list(db.scalars(q))


def _approved(db: Session) -> list[Submission]:
    q = select(Submission).where(Submission.status == "approved")
    return sorted(
        db.scalars(q),
        key=lambda s: (_RANK[s.tier], s.approved_at or s.created_at, s.id),
    )


def paid_queue(db: Session) -> list[Submission]:
    return [s for s in _approved(db) if s.tier in ("super", "skip")]


def free_queue(db: Session) -> list[Submission]:
    return [s for s in _approved(db) if s.tier == "free"]


def next_up(db: Session) -> Submission | None:
    items = _approved(db)
    return items[0] if items else None


def recently_played(db: Session, limit: int = 10) -> list[Submission]:
    q = (
        select(Submission)
        .where(Submission.status == "played")
        .order_by(Submission.played_at.desc())
        .limit(limit)
    )
    return list(db.scalars(q))
