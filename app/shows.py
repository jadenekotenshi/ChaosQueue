"""Multiple shows. Each show has its own queue; archived shows are kept and can be recalled.

Invariant: exactly one Show has ended_at NULL, and that is the current show. The queue controls
(open/closed/ended, paid-only, free order) belong to a show: they are saved with it when it is
archived and restored when it is recalled."""
import json

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from . import config
from .db import Show, Submission, get_setting, set_setting, utcnow

SETTING_KEYS = ("queue_state", "paid_only", "free_order")
FRESH = {"queue_state": "open", "paid_only": "0", "free_order": "fifo"}


def default_name() -> str:
    return f"{config.SHOW_NAME} {utcnow():%Y-%m-%d}"


def current(db: Session) -> Show:
    live = list(db.scalars(select(Show).where(Show.ended_at.is_(None)).order_by(Show.id.desc())))
    if live:
        for extra in live[1:]:               # repair a broken invariant: keep only the newest as current
            extra.ended_at = utcnow()
        if len(live) > 1:
            db.commit()
        return live[0]
    show = db.scalars(select(Show).order_by(Show.id.desc())).first()
    if show is None:
        show = Show(name=default_name())
        db.add(show)
    else:
        show.ended_at = None
    db.commit()
    return show


def current_id(db: Session) -> int:
    return current(db).id


def ensure(db: Session) -> Show:
    """Startup: make sure a current show exists and adopt submissions that predate shows."""
    show = current(db)
    db.execute(text("UPDATE submissions SET show_id=:i WHERE show_id IS NULL OR show_id=0"), {"i": show.id})
    db.commit()
    return show


def _archive(db: Session, show: Show) -> None:
    now = utcnow()
    for s in db.scalars(select(Submission).where(Submission.show_id == show.id, Submission.status == "playing")):
        s.status, s.played_at = "played", now          # whatever was on air has finished
    show.settings_json = json.dumps({k: get_setting(db, k) for k in SETTING_KEYS})
    show.ended_at = now


def _apply_settings(db: Session, values: dict) -> None:
    for k in SETTING_KEYS:
        set_setting(db, k, values.get(k, FRESH[k]))


def held_count(db: Session) -> int:
    """Songs set aside for a future show (any show); they all move into the next show that is started."""
    from sqlalchemy import func
    return db.scalar(select(func.count()).select_from(Submission).where(Submission.status == "held")) or 0


def carry_held(db: Session, show: Show) -> int:
    """Move every held song into `show`, back to the status it was held from. Approved songs keep their approval
    time, so within their queue they stay ahead of songs approved later. Returns how many were carried."""
    n = 0
    for s in db.scalars(select(Submission).where(Submission.status == "held").order_by(Submission.id)):
        s.carried_from, s.show_id = s.show_id, show.id
        s.status, s.held_status = (s.held_status or "approved"), ""
        n += 1
    if n:
        db.commit()
    return n


MOVABLE = ("pending", "needs_edit", "approved", "held", "removed", "rejected")       # not played, not on air


def move_problem(db: Session, sub: Submission) -> str:
    """Why this song can't be moved into the current show ("" if it can)."""
    cur = current(db)
    if sub.show_id == cur.id:
        return "That song is already in the current show."
    if sub.erased_at:
        return "That song was erased at the submitter's request."
    if sub.status not in MOVABLE:
        return "Only songs that haven't played and aren't on air can be moved."
    if sub.status == "rejected" and sub.source_type == "file" and not sub.file_name:
        return "That song has no file any more, so there is nothing to play."
    if sub.payment_status in ("pending", "refunded"):
        return "That song's payment was never completed or was refunded, so it can't be moved."
    if get_setting(db, "queue_state") == "ended":
        return "The current show has ended. Start a new show first, then move songs into it."
    return ""


def move_to_current(db: Session, sub: Submission) -> str:
    """Bring a song from a past show into the current one. It keeps its approval, payment and place within its queue
    (like a held song carried over), except that a removed or refused song goes back to moderation. Returns "" on success or
    the reason it could not be moved."""
    why = move_problem(db, sub)
    if why:
        return why
    sub.carried_from, sub.show_id = sub.show_id, current(db).id
    if sub.status == "held":
        sub.status, sub.held_status = (sub.held_status or "approved"), ""
    elif sub.status in ("removed", "rejected"):
        sub.status, sub.moderator_note = "pending", ""
    sub.updated_at = utcnow()
    db.commit()
    return ""


def new_show(db: Session, name: str) -> Show:
    name = " ".join((name or "").split())[:120] or default_name()
    _archive(db, current(db))
    show = Show(name=name)
    db.add(show)
    db.commit()
    _apply_settings(db, FRESH)
    # Carried-over songs wait: nothing is put on air until the operator presses Next track or clicks a song.
    set_setting(db, "autostart_hold", "1" if carry_held(db, show) else "0")
    return show


def recall(db: Session, show_id: int) -> Show:
    target = db.get(Show, show_id)
    if target is None:
        raise ValueError("No such show")
    cur = current(db)
    if target.id == cur.id:
        return cur
    _archive(db, cur)
    target.ended_at = None
    db.commit()
    try:
        saved = json.loads(target.settings_json or "{}")
    except ValueError:
        saved = {}
    _apply_settings(db, saved)
    set_setting(db, "autostart_hold", "0")
    return target


def summaries(db: Session) -> list[dict]:
    """Every show with simple counts, newest first."""
    from sqlalchemy import func
    counts: dict = {}
    for sid, status, n in db.execute(select(Submission.show_id, Submission.status, func.count())
                                     .group_by(Submission.show_id, Submission.status)):
        counts.setdefault(sid, {})[status] = n
    paid: dict = {}
    for sid, tier, n in db.execute(select(Submission.show_id, Submission.tier, func.count()).where(
            Submission.payment_status == "paid", Submission.tier.in_(("skip", "super")))
            .group_by(Submission.show_id, Submission.tier)):
        paid.setdefault(sid, {})[tier] = n
    out = []
    for sh in db.scalars(select(Show).order_by(Show.id.desc())):
        c = counts.get(sh.id, {})
        out.append({"show": sh, "current": sh.ended_at is None, "total": sum(c.values()), "counts": c,
                    "skips": paid.get(sh.id, {}).get("skip", 0), "supers": paid.get(sh.id, {}).get("super", 0)})
    return out
