"""Stream Deck API: a small, token-protected surface for a Stream Deck (keys and the Neo's infobar).

Deliberately narrow: what is on air / up next, Previous / Next, Kill Video, and the link of the song on air (so the
plugin, which runs on the Mac that OBS captures, can open it there). It never exposes emails, notes, YouTube names or
the queue's links. A key press has no "are you sure?", so anything that needs one (a song with a flashing-lights warning)
is refused here and left for the operator console, where the confirmation exists."""
from __future__ import annotations

from sqlalchemy.orm import Session

from . import config, queues, shows
from .db import Submission, get_setting

NEEDS_CONSOLE = "That song has a flashing-lights warning. Start it from the operator console, where you are asked to confirm."


def _song(s: Submission | None, db: Session | None = None) -> dict | None:
    if s is None:
        return None
    out = {"id": s.id, "title": s.title or "Untitled", "artist": s.artist, "by": s.submitter_name, "tier": s.tier,
           "warning": bool(s.warning), "is_link": s.source_type == "link"}
    if db is not None:
        out["startable"] = queues.startable(db, s)
    return out


def head(db: Session) -> Submission | None:
    """What Next would put on air: the first startable song, exactly as the console's Next picks it."""
    return next((c for c in queues._approved(db) if queues.startable(db, c)), None)


def state(db: Session, popups: list[dict] | None = None) -> dict:
    now, nxt, prev = queues.now_playing(db), head(db), queues.previous_song(db)
    show = queues.show_state(db)
    try:
        from .chaosshield import auth as shield_auth
        prot = shield_auth.protection_status(db)
        video = {"ready": bool(prot["video_ready"]), "killed": bool(prot["killed"])}
    except Exception:       # noqa: BLE001  (the deck must still show the queue if ChaosShield is unavailable)
        video = {"ready": False, "killed": False}
    link_ok = bool(now and now.source_type == "link" and queues.link_playback_allowed(db)
                   and (now.url or "").lower().startswith(("http://", "https://")))
    alert = None
    if popups:
        p = popups[0]
        alert = {"tier": p.get("tier"), "tier_label": p.get("tier_label"), "by": p.get("by"), "title": p.get("title")}
    return {
        "ok": True,
        "show": {"name": shows.current(db).name, "state": show["state"], "paid_only": show["paid_only"],
                 "payments_enabled": show["payments_enabled"], "free_full": show["free_full"]},
        "now": _song(now),
        "next": _song(nxt, db),
        "waiting": len(queues.upcoming(db)),
        "counts": {"paid": len(queues.paid_queue(db)), "free": len(queues.free_queue(db)),
                   "moderation": len(queues.moderation_queue(db))},
        "can_next": show["state"] != "ended" and (nxt is not None or now is not None) and not (nxt and nxt.warning),
        "can_previous": prev is not None and not prev.warning and queues.startable(db, prev),
        "can_play": link_ok and not bool(now and now.warning),
        "needs_console": ("next" if nxt is not None and nxt.warning
                          else "play" if link_ok and now is not None and now.warning else None),
        "video": video,
        "alert": alert,
    }


def next_track(db: Session) -> tuple[bool, str, str]:
    """(ok, code, message). Refuses, changing nothing, when the song that would start has a warning."""
    if get_setting(db, "queue_state") == "ended":
        return False, "ended", "The show has ended."
    nxt = head(db)
    if nxt is not None and nxt.warning:
        return False, "needs_console", NEEDS_CONSOLE
    queues.start_next(db)
    return True, "ok", "Next track."


def previous(db: Session) -> tuple[bool, str, str]:
    prev = queues.previous_song(db)
    if prev is None:
        return False, "nothing_before", "There is no earlier song to go back to."
    if prev.warning:
        return False, "needs_console", NEEDS_CONSOLE
    song, why = queues.go_previous(db)
    return (True, "ok", "Previous track.") if song else (False, "cannot", why)


def play_link(db: Session) -> tuple[str | None, str, str]:
    """(url, code, message): the link of the song on air, only if it is a link song and link playback is allowed."""
    now = queues.now_playing(db)
    if (now is None or now.source_type != "link" or not queues.link_playback_allowed(db)
            or not (now.url or "").lower().startswith(("http://", "https://"))):
        return None, "not_a_link", "The song on air is not a link that can be opened."
    if now.warning:
        return None, "needs_console", NEEDS_CONSOLE
    return now.url, "ok", "Link ready."
