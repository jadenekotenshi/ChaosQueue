"""Queue logic.

Statuses: pending -> approved -> playing -> played (or needs_edit / rejected / removed / held for a future show).

Play order of approved submissions:
  1. Super skips (oldest approval first)  -- head of the paid queue
  2. Skips       (oldest approval first)  -- rest of the paid queue
  3. Free        (oldest approval first, or random order if the moderator chose it)
The paid queue is always played before the free queue. The song that is
currently `playing` is fixed: new arrivals / reshuffles never change it.
"""
import random
from datetime import timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, shows
from .db import Screening, Submission, get_setting, set_setting, utcnow

_RANK = {"super": 0, "skip": 1, "free": 2}


def _ts(dt) -> float:
    """A naive UTC datetime as a POSIX timestamp (the app stores naive UTC everywhere)."""
    return dt.replace(tzinfo=timezone.utc).timestamp() if dt.tzinfo is None else dt.timestamp()


def _sort_ts(s: Submission) -> float:
    """Position key inside a tier: a hand-picked value (queue_ts) if an operator placed the song, else its approval time."""
    return s.queue_ts if s.queue_ts is not None else _ts(s.approved_at or s.created_at)


def _here(db: Session):
    return Submission.show_id == shows.current_id(db)


def fingerprint(db: Session) -> str:
    """A short digest of everything the moderator page shows about tonight's queue: who is waiting, approved, on air,
    sent back or held, in what order and tier, and the queue settings. It changes whenever a song is approved, moved,
    paid for, played, held, removed and so on, by anyone, so a page can refresh itself exactly when it has gone stale.
    Anything a song's card shows that can change by itself (payment, screening, link check) must be in here. Scan
    progress is left out on purpose: it would reload the page every few seconds.
    Contains no titles, names or links."""
    import hashlib
    rows = db.execute(select(Submission.id, Submission.status, Submission.tier, Submission.queue_ts, Submission.updated_at,
                             Submission.warning, Submission.warning_note, Submission.payment_status,
                             Submission.fetch_status, Submission.fetch_note,
                             Submission.malware_checked, Submission.malware_status, Submission.video_ok_sha).where(_here(db), Submission.status.in_(
        ("pending", "approved", "playing", "needs_edit", "held", "played", "rejected", "removed"))).order_by(Submission.id)).all()
    scans = db.execute(select(Screening.id, Screening.submission_id, Screening.status, Screening.override_at).where(
        Screening.submission_id.in_([r.id for r in rows])).order_by(Screening.id)).all()
    cfg = [get_setting(db, k) for k in ("queue_state", "free_order", "paid_only", "free_max", "max_queue", "user_max", "last_shuffle", "shield_on", "shield_killed")]
    basis = repr((shows.current_id(db), [tuple(map(str, r)) for r in rows], [tuple(r) for r in scans], cfg))
    return hashlib.sha1(basis.encode()).hexdigest()[:16]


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
        return (_RANK[s.tier], _sort_ts(s), s.id)

    return sorted(db.scalars(q), key=key)


PROMOTE_STEP = 0.01          # seconds between hand-placed neighbours at the ends of a tier
_MIN_GAP = 1e-5              # closer than this and the tier is renumbered before a song is slotted between two others


def unpromote(sub: Submission) -> None:
    """A song that an operator moved into the paid queue goes back to being a free song when it leaves the approved
    queue (edited, sent back, rejected, removed): nobody paid for it, and it has to be approved afresh."""
    if sub.promoted_by:
        sub.tier, sub.queue_ts, sub.promoted_by, sub.promoted_at = "free", None, "", None
    else:
        sub.queue_ts = None                     # a hand-placed position is lost when the song leaves the queue


def back_to_moderation_keeping_place(sub: Submission) -> None:
    """The song's media changed, so it must be reviewed again, but it is the same (perhaps paid) slot: remember where it
    stood, so approving it puts it back there instead of at the end. A song moved into the paid queue stays paid-tier."""
    was = sub.held_status if sub.status == "held" else sub.status
    if was == "approved":
        sub.queue_ts = _sort_ts(sub)
    sub.approved_at = None
    if sub.status == "held":
        sub.held_status = "pending"                 # stays held; comes back to moderation, not straight into a queue
    else:
        sub.status = "pending"


def _slot_ts(peers: list[Submission], pos: int) -> float:
    """A sort time that puts a song at 1-based `pos` among `peers` (the other songs of its queue, in play order).
    If two neighbours are almost tied, the whole group is spaced out again first (keeping its order)."""
    n = len(peers)
    prev = peers[pos - 2] if pos >= 2 else None
    nxt = peers[pos - 1] if pos - 1 < n else None
    lo = _sort_ts(prev) if prev is not None else None
    hi = _sort_ts(nxt) if nxt is not None else None
    if lo is not None and hi is not None and hi - lo < _MIN_GAP:
        base = _sort_ts(peers[0])
        for i, x in enumerate(peers):
            x.queue_ts = base + i * 0.01
        lo, hi = _sort_ts(prev), _sort_ts(nxt)
    if lo is not None and hi is not None:
        return (lo + hi) / 2
    if lo is not None:
        return lo + PROMOTE_STEP
    if hi is not None:
        return hi - PROMOTE_STEP
    return _ts(utcnow())


def move_in_queue(db: Session, sub: Submission, position: int | None) -> tuple[bool, str]:
    """Change an approved song's place within its OWN queue: 1 = next to play, empty/beyond the end = last. A free song
    moves among the free songs (only while the free queue is first-come); a paid song moves among songs of the same
    kind (a Skip can't pass a Priority Skip, because that is what was paid for). Returns (ok, message)."""
    if sub.status != "approved" or sub.show_id != shows.current_id(db):
        return False, "Only a song waiting in tonight's queue can be moved."
    if sub.tier == "free" and get_setting(db, "free_order") == "random":
        return False, "The free queue is in random order, so its songs have no fixed place. Switch it to first-come to place songs."
    peers = [x for x in _approved(db) if x.tier == sub.tier and x.id != sub.id]
    n = len(peers)
    pos = n + 1 if position is None or position > n + 1 else max(1, position)
    name = {"free": "the free queue", "skip": "the Skip songs", "super": "the Priority Skip songs"}[sub.tier]
    if n == 0:
        return True, f"\u201c{sub.title or 'Untitled'}\u201d is the only song in {name}."
    sub.queue_ts = _slot_ts(peers, pos)
    sub.updated_at = utcnow()
    db.commit()
    where = f"the end of {name}" if pos == n + 1 else f"position {pos} of {name}"
    return True, f"Moved \u201c{sub.title or 'Untitled'}\u201d to {where}."


def promote_to_paid(db: Session, sub: Submission, position: int | None, who: str) -> tuple[bool, str]:
    """Move an approved free song into the paid queue at `position` (1 = next to play; None or beyond the end = last).
    No payment is recorded and no skip alert is raised. The tier follows the slot: ahead of a Priority Skip it becomes a
    Priority Skip (head of the paid queue), anywhere else a Skip. Returns (ok, message)."""
    if config.PAYMENT_MODE == "off":
        return False, "There is no paid queue while the show is free-only."
    if sub.status != "approved" or sub.tier != "free" or sub.show_id != shows.current_id(db):
        return False, "Only an approved song in tonight's free queue can be moved."
    paid = paid_queue(db)
    n = len(paid)
    pos = n + 1 if position is None or position > n + 1 else max(1, position)
    prev = paid[pos - 2] if pos >= 2 else None
    nxt = paid[pos - 1] if pos - 1 < n else None
    tier = "super" if nxt is not None and nxt.tier == "super" else "skip"
    lo = _sort_ts(prev) if prev is not None and prev.tier == tier else None
    hi = _sort_ts(nxt) if nxt is not None and nxt.tier == tier else None
    if lo is not None and hi is not None and hi - lo < _MIN_GAP:
        # neighbours are (almost) tied: space the whole tier out again, keeping its order, then slot in
        base = _sort_ts(next(x for x in paid if x.tier == tier))
        for i, x in enumerate(x for x in paid if x.tier == tier):
            x.queue_ts = base + i * 0.01
        lo, hi = _sort_ts(prev), _sort_ts(nxt)
    if lo is not None and hi is not None:
        ts = (lo + hi) / 2
    elif lo is not None:
        ts = lo + PROMOTE_STEP
    elif hi is not None:
        ts = hi - PROMOTE_STEP
    else:
        ts = _ts(utcnow())
    sub.tier, sub.queue_ts, sub.promoted_by, sub.promoted_at = tier, ts, who[:80], utcnow()
    sub.updated_at = utcnow()
    db.commit()
    where = "the end of the paid queue" if pos == n + 1 else f"position {pos} of the paid queue"
    return True, f"Moved \u201c{sub.title or 'Untitled'}\u201d to {where}."


def requeue(db: Session, sub: Submission, position: int | None, who: str, to_paid: bool = False) -> tuple[bool, str]:
    """Take a played song (e.g. one that was skipped for now) out of ChaosVault and put it back in the queue: a paid
    song among songs of its own kind, a free one in the free queue or, with to_paid, in the paid queue (nothing is
    charged). It was approved already and keeps its payment and warning, so nothing is asked again and there is no
    second skip alert. Returns (ok, message)."""
    name = f"\u201c{sub.title or 'Untitled'}\u201d"
    if sub.status != "played" or sub.erased_at or sub.show_id != shows.current_id(db):
        return False, "Only a song played in tonight's show can be put back in the queue."
    to_paid = to_paid and sub.tier == "free"
    if to_paid and config.PAYMENT_MODE == "off":
        return False, "There is no paid queue while the show is free-only."
    sub.status, sub.started_at, sub.played_at, sub.updated_at = "approved", None, None, utcnow()
    if to_paid:
        return promote_to_paid(db, sub, position, who)
    if sub.tier == "free" and get_setting(db, "free_order") == "random":
        sub.queue_ts, sub.shuffle_key = None, random.random()
        db.commit()
        return True, f"Put {name} back in the free queue. The free queue is in random order, so it has no fixed place."
    where = {"free": "free queue", "skip": "paid queue", "super": "front of the paid queue"}[sub.tier]
    alone = not any(x.tier == sub.tier for x in _approved(db) if x.id != sub.id)
    db.commit()                                 # it is back whatever happens next: placing saves nothing if there is nothing to place it among
    if alone:
        kind = {"free": "free song", "skip": "Skip", "super": "Priority Skip"}[sub.tier]
        return True, f"Put {name} back in the {where}. It is the only {kind} waiting."
    ok, message = move_in_queue(db, sub, position)
    return ok, message.replace("Moved ", "Put back: ", 1)


def paid_queue(db: Session) -> list[Submission]:
    return [s for s in _approved(db) if s.tier in ("super", "skip")]


def free_queue(db: Session) -> list[Submission]:
    return [s for s in _approved(db) if s.tier == "free"]


def upcoming(db: Session) -> list[Submission]:
    return _approved(db)


def now_playing(db: Session) -> Submission | None:
    q = select(Submission).where(Submission.status == "playing", _here(db)).order_by(Submission.started_at.desc())
    return db.scalars(q).first()


def link_playback_allowed(db: Session) -> bool:
    """May manually-vetted link songs be played (opened in a tab outside ChaosShield)? Administrator's choice in
    the ChaosShield panel; until one is made, the LINK_PLAYBACK starting value in .env (off by default)."""
    v = get_setting(db, "link_playback")
    return config.LINK_PLAYBACK if v == "" else v == "1"


def startable(db: Session, cand: Submission) -> bool:
    """May this song be put on air? Files need authorized media (ChaosShield); links need LINK_PLAYBACK."""
    if not config.SHIELD_ENFORCE:
        return True
    if cand.source_type != "file":
        return link_playback_allowed(db)       # opened in a tab outside ChaosShield, behind the moderator's review
    from .chaosshield import auth
    return auth.decide(db, cand, "broadcast").mode != "none"


def start_next(db: Session) -> Submission | None:
    """Finish the current song (if any) and start the head of the queue."""
    release_autostart_hold(db)                  # the operator is ready: carried-over songs may start, and so may later ones
    now = utcnow()
    for cur in db.scalars(select(Submission).where(Submission.status == "playing", _here(db))):
        cur.status, cur.played_at = "played", now
    # Songs that are not startable (no safe media yet) stay in the queue, flagged, until they are.
    nxt = next((c for c in _approved(db) if startable(db, c)), None)
    if nxt:
        nxt.status, nxt.started_at = "playing", now
    db.commit()
    return nxt


def autostart_held(db: Session) -> bool:
    """True after a new show was started with songs carried over: nothing starts by itself until the operator
    presses Next track, clicks a song or goes back (any manual start releases it)."""
    return get_setting(db, "autostart_hold") == "1"


def release_autostart_hold(db: Session) -> None:
    if autostart_held(db):
        set_setting(db, "autostart_hold", "0")


def ensure_playing(db: Session) -> Submission | None:
    """If nothing is on air, put the head of the queue on air (the operator no longer has to press Next first).
    Skipped when the show has ended, and it never auto-starts a song with a flashing-lights warning (the operator
    must start those knowingly) or one that is not startable (e.g. no safe media yet). Returns the song started."""
    if not config.AUTO_START or now_playing(db) is not None or autostart_held(db):
        return None
    if get_setting(db, "queue_state") == "ended":
        return None
    head = next((c for c in _approved(db) if startable(db, c)), None)
    if head is None or head.warning:
        return None
    head.status, head.started_at = "playing", utcnow()
    db.commit()
    return head


def start_specific(db: Session, sub_id: int) -> tuple[Submission | None, str]:
    """Put one queued song on air now (the operator clicked it). The song on air is marked played.
    Returns (song, "") or (None, reason); nothing changes on failure."""
    target = db.get(Submission, sub_id)
    if target is None or target.show_id != shows.current_id(db) or target.status not in ("approved", "playing"):
        return None, "That song is no longer in the queue."
    if target.status == "playing":
        return target, ""                       # already on air: nothing to do
    if not startable(db, target):
        return None, "That song can't be played yet (no safe media)."
    now = utcnow()
    for cur in db.scalars(select(Submission).where(Submission.status == "playing", _here(db))):
        cur.status, cur.played_at = "played", now
    target.status, target.started_at = "playing", now
    release_autostart_hold(db)
    db.commit()
    return target, ""


def previous_song(db: Session) -> Submission | None:
    """The song played just before now (what Previous would bring back), or None."""
    q = (select(Submission).where(Submission.status == "played", Submission.erased_at.is_(None), _here(db))
         .order_by(Submission.played_at.desc(), Submission.id.desc()))
    return db.scalars(q).first()


def go_previous(db: Session) -> tuple[Submission | None, str]:
    """Back one song: the song on air returns to the queue and the last played song goes on air again."""
    prev = previous_song(db)
    if prev is None:
        return None, "There is no earlier song to go back to."
    if not startable(db, prev):
        return None, "The previous song can't be played again yet (no safe media)."
    now = utcnow()
    for cur in db.scalars(select(Submission).where(Submission.status == "playing", _here(db))):
        cur.status, cur.started_at = "approved", None          # back in the queue, in its normal place
    prev.status, prev.started_at, prev.played_at = "playing", now, None
    release_autostart_hold(db)
    db.commit()
    return prev, ""


def reshuffle(db: Session) -> None:
    for s in db.scalars(select(Submission).where(Submission.status == "approved", Submission.tier == "free", _here(db))):
        s.shuffle_key = random.random()
    db.commit()


def refused_and_removed(db: Session, refunds_elsewhere: bool = False) -> list[Submission]:
    """Every song of this show that was refused by a moderator or taken out of the queue, newest first. Staff only.
    With refunds_elsewhere (administrators), paid songs refused in EARLIER shows stay listed too, so a refund that is
    still owed is never lost when a new show starts."""
    from sqlalchemy import and_, or_
    here = and_(Submission.status.in_(("rejected", "removed")), _here(db))
    if refunds_elsewhere:
        here = or_(here, and_(Submission.status == "rejected", Submission.payment_status == "paid"))
    return list(db.scalars(select(Submission).where(here).order_by(Submission.id.desc())))


def removed_recent(db: Session, limit: int = 20) -> list[Submission]:
    """Songs taken out of the queue (e.g. the submitter asked to be removed), newest first, so they can be put back."""
    q = select(Submission).where(Submission.status == "removed", _here(db)).order_by(Submission.id.desc()).limit(limit)
    return list(db.scalars(q))


def held_here(db: Session) -> list[Submission]:
    """Songs of this show that were set aside for a future show (they leave tonight's queue and free their slot)."""
    return list(db.scalars(select(Submission).where(Submission.status == "held", _here(db)).order_by(Submission.id)))


def recently_played(db: Session, limit: int | None = None) -> list[Submission]:
    """Everything played in this show, newest first (no limit unless one is asked for). Not songs erased on request."""
    q = (select(Submission).where(Submission.status == "played", Submission.erased_at.is_(None), _here(db))
         .order_by(Submission.played_at.desc()))
    if limit:
        q = q.limit(limit)
    return list(db.scalars(q))


SLOT_STATUSES = ("pending", "needs_edit", "approved")      # songs waiting: in moderation, sent back, or queued


def slots_used(db: Session, free_only: bool = False) -> int:
    """Songs waiting in this show. Paid songs whose payment has not completed do not take a slot, so
    abandoned checkouts cannot fill the queue."""
    from sqlalchemy import func
    q = select(func.count()).select_from(Submission).where(
        Submission.status.in_(SLOT_STATUSES), Submission.payment_status != "pending", _here(db))
    if free_only:
        q = q.where(Submission.tier == "free")
    return db.scalar(q) or 0


def limits(db: Session) -> tuple[int, int]:
    """(free_max, total_max); 0 = unlimited. A blank setting means 'use the .env starting value'."""
    def val(key, default):
        raw = get_setting(db, key)
        return max(0, int(raw)) if raw.strip().isdigit() else default
    return val("free_max", config.FREE_QUEUE_MAX), val("max_queue", config.MAX_QUEUE_LENGTH)


def user_limit(db: Session) -> int:
    """Most songs one YouTube username may have in a show; 0 = unlimited. Blank setting = the .env starting value."""
    raw = get_setting(db, "user_max")
    return max(0, int(raw)) if raw.strip().isdigit() else config.USER_SUBMISSION_MAX


def user_count(db: Session, youtube_key: str, user_id: int = 0, free_only: bool = False) -> int:
    """Songs this person has in tonight's show. A signed-in submitter is counted by their ACCOUNT (so changing the
    YouTube name they type doesn't help); a guest is counted by the YouTube username they gave (which also counts
    songs that username's owner submitted while signed in). Rejected and removed songs don't count (so a removal
    frees the slot), and neither does a paid checkout that was never completed.
    free_only counts the songs they sent for free: also one the hosts since moved into the paid queue, but not a paid
    song that was refunded, nor one the hosts held over from an earlier show (it was sent for that show, not this one)."""
    from sqlalchemy import func
    if user_id:
        who = Submission.user_id == user_id
    elif youtube_key:
        who = Submission.youtube_key == youtube_key
    else:
        return 0
    q = select(func.count()).select_from(Submission).where(
        who, Submission.status.notin_(("rejected", "removed")),
        Submission.payment_status != "pending", _here(db))
    if free_only:
        q = q.where(Submission.price_cents == 0, Submission.carried_from == 0)
    return db.scalar(q) or 0


GUEST_FREE_MAX = 1          # free songs per show for someone without an account, while the free-song limit is on


def user_free_limit(db: Session) -> int:
    """Most free songs one account may send for a show; 0 = no limit. Blank setting = the .env starting value."""
    raw = get_setting(db, "user_free_max")
    return max(0, int(raw)) if raw.strip().isdigit() else config.USER_FREE_MAX


def free_songs_left(db: Session, user_id: int = 0, youtube_key: str = "") -> int | None:
    """Free songs this person may still send for tonight's show, or None if there is no limit. An account is counted by
    account; a guest gets GUEST_FREE_MAX per YouTube username (the full allowance while the name isn't known yet).
    Never more than the overall songs-per-person limit leaves them."""
    cap = user_free_limit(db)
    if not cap:
        return None
    left = (cap if user_id else GUEST_FREE_MAX) - user_count(db, youtube_key, user_id, free_only=True)
    if user_limit(db):
        left = min(left, user_limit(db) - user_count(db, youtube_key, user_id))
    return max(0, left)


MIN_PRICE_CENTS, MAX_PRICE_CENTS = 100, 50000        # $1.00 - $500.00 (Stripe's own minimum is lower)


def prices(db: Session) -> tuple[int, int]:
    """(Skip, Super Skip) prices in cents: the administrator's setting, else the SKIP_PRICE_CENTS / SUPER_SKIP_PRICE_CENTS
    value from .env. A stored value outside the allowed range is ignored, so a bad setting can never underprice a song."""
    def val(key: str, default: int) -> int:
        raw = get_setting(db, key)
        try:
            v = int(raw)
        except (TypeError, ValueError):
            return default
        return v if MIN_PRICE_CENTS <= v <= MAX_PRICE_CENTS else default
    return val("skip_price_cents", config.SKIP_PRICE_CENTS), val("super_price_cents", config.SUPER_SKIP_PRICE_CENTS)


def tiers(db: Session) -> dict:
    """The queue options with today's prices (config.TIERS holds only the labels, ranks and the .env default prices)."""
    skip, sup = prices(db)
    out = {k: dict(v) for k, v in config.TIERS.items()}
    out["skip"]["price"], out["super"]["price"] = skip, sup
    return out


def available_tiers(db: Session) -> dict:
    t = tiers(db)
    return {k: v for k, v in t.items() if k == "free"} if config.PAYMENT_MODE == "off" else t


def parse_price(text: str, what: str) -> int:
    """'7', '7.5', '$7.50' -> cents. Raises ValueError with a message for the form."""
    from decimal import Decimal, InvalidOperation
    raw = (text or "").strip().lstrip("$").strip()
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"{what} must be an amount in dollars, such as 7 or 7.50.") from None
    if not amount.is_finite():
        raise ValueError(f"{what} must be an amount in dollars, such as 7 or 7.50.")
    cents = amount * 100
    if cents != cents.to_integral_value():
        raise ValueError(f"{what} can have at most two decimal places.")
    cents = int(cents)
    if not MIN_PRICE_CENTS <= cents <= MAX_PRICE_CENTS:
        raise ValueError(f"{what} must be between ${MIN_PRICE_CENTS / 100:.2f} and ${MAX_PRICE_CENTS / 100:.2f}.")
    return cents


def skip_totals(db: Session, show_id: int | None = None) -> dict:
    """How many Skips and Super Skips were paid for in a show (default: the current one). Counts payments that
    were taken and not refunded, whatever happened to the song, so the numbers line up with Stripe."""
    from sqlalchemy import func
    sid = show_id if show_id is not None else shows.current_id(db)
    rows = dict(db.execute(select(Submission.tier, func.count()).where(
        Submission.show_id == sid, Submission.payment_status == "paid", Submission.tier.in_(("skip", "super")))
        .group_by(Submission.tier)).all())
    return {"skips": rows.get("skip", 0), "supers": rows.get("super", 0)}


def show_state(db: Session) -> dict:
    free_max, total_max = limits(db)
    free_used, total_used = slots_used(db, True), slots_used(db)
    free_full = free_max > 0 and free_used >= free_max
    total_full = total_max > 0 and total_used >= total_max
    manual = get_setting(db, "paid_only") == "1"
    payments = config.PAYMENT_MODE != "off"
    if not payments:
        # Free-only: there is no paid option to fall back to, so a full free queue is simply a full queue,
        # and paid-only mode does not exist.
        total_full, free_full, manual = total_full or free_full, False, False
    return {
        "payments_enabled": payments,
        "state": get_setting(db, "queue_state"),       # open | closed | ended
        # effective: the operator's paid-only switch OR the free queue being full (reopens by itself as songs play)
        "paid_only": manual or free_full,
        "paid_only_manual": manual,
        "free_order": get_setting(db, "free_order"),   # fifo | random
        "free_max": free_max, "free_used": free_used, "free_full": free_full,
        "total_max": total_max, "total_used": total_used, "total_full": total_full,
        "user_max": user_limit(db), "user_free_max": user_free_limit(db),
        "skip_price": prices(db)[0], "super_price": prices(db)[1],
    }