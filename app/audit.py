"""Audit trail: which signed-in user did what, to what, from where, and whether it worked.

Recorded centrally by a middleware, so every state-changing staff route is covered automatically; handlers may add a
short `request.state.audit_detail` (never a password or anything typed into a secret field). The log is read-only for
administrators at /admin/audit. Public traffic (submissions, payments, webhooks) is not staff activity and is not here."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import branding
from .db import AuditEntry, utcnow

KEEP_DAYS = 365
MAX_ROWS = 100000          # hard cap so a flood can never grow the database without limit

# route template -> what a person reads in the log
LABELS = {
    "/admin/{sub_id}/approve": "Approved a submission",
    "/admin/{sub_id}/reject": "Rejected a submission",
    "/admin/{sub_id}/send-back": "Sent a submission back to the submitter",
    "/admin/{sub_id}/ask-audio": "Asked a submitter for an audio file instead of a link",
    "/admin/{sub_id}/warning": "Changed a flashing-lights warning",
    "/admin/{sub_id}/edit-link": "Edited a submitter's link or file",
    "/admin/{sub_id}/approve-free": "Approved an unpaid skip as a free song",
    "/admin/{sub_id}/hold": "Held a song for a future show",
    "/admin/{sub_id}/unhold": "Put a held song back in tonight's queue",
    "/admin/{sub_id}/remove": "Removed a song from the queue",
    "/admin/{sub_id}/restore": "Put a refused or removed song back for moderation",
    "/admin/{sub_id}/delete-permanently": "Permanently deleted a removed song",
    "/admin/{sub_id}/move-to-current": "Moved a song from a past show into the current show",
    "/admin/{sub_id}/refund": "Refunded a payment",
    "/admin/next": "Next track",
    "/operator/previous": "Previous track",
    "/operator/{sub_id}/start": "Started a song",
    "/operator/{sub_id}/promote": "Moved a song into the paid queue",
    "/admin/{sub_id}/promote": "Moved a song into the paid queue",
    "/admin/{sub_id}/requeue": "Put a played song back in the queue",
    "/admin/{sub_id}/position": "Changed a song's place in its queue",
    "/operator/{sub_id}/open": "Opened a song's link",
    "/admin/settings": "Changed a queue setting",
    "/admin/shuffle": "Reshuffled the free queue",
    "/admin/order": "Changed the free queue order",
    "/admin/limits": "Changed the queue limits",
    "/admin/prices": "Changed the prices",
    "/operator/test-alert": "Sent a test alert",
    "/admin/public-access": "Turned public access off or on",
    "/admin/shows/new": "Started a new show",
    "/admin/shows/{show_id}/recall": "Recalled a saved show",
    "/admin/shows/{show_id}/rename": "Renamed a show",
    "/admin/users/create": "Created a user",
    "/admin/users/test-email": "Sent a test email",
    "/admin/users/{uid}/update": "Changed a user",
    "/admin/users/{uid}/delete": "Deleted a user",
    "/admin/erase/find": "Looked up a person's data to erase",
    "/admin/erase": "Erased a person's data",
    "/admin/terms": "Edited the terms",
    "/admin/shield/switch": branding.text("Switched ChaosShield on or off"),
    "/admin/shield/arm": branding.text("Armed ChaosShield playback"),
    "/admin/shield/disarm": branding.text("Disarmed ChaosShield playback"),
    "/admin/shield/kill": "Kill Video",
    "/shield/kill": "Kill Video (hotkey)",
    "/deck/next": "Next track (Stream Deck)",
    "/deck/previous": "Previous track (Stream Deck)",
    "/deck/kill": "Kill Video (Stream Deck)",
    "/deck/play": "Opened a song's link (Stream Deck)",
    "/admin/shield/links": "Changed link playback",
    "/admin/shield/profile": "Changed the screening profile",
    "/admin/shield/review/{sub_id}": "Opened a video for review",
    "/admin/shield/review/{sub_id}/allow": "Allowed a video's picture after a manual review",
    "/admin/shield/review/{sub_id}/override": branding.text("OVERRODE a ChaosShield video block"),
    "/admin/shield/review/{sub_id}/revoke": branding.text("Put a ChaosShield video block back"),
    "/admin/shield/rescan": "Re-scanned a submission",
    "/admin/shield/cache/clear": "Cleared the screening cache",
    "/account/password": "Changed their own password",
    "/my/social/{provider}/disconnect": "Disconnected a Google/Apple/Facebook sign-in",
    "/my/email": "Changed their email address",
    "/my/songs/{sub_id}/title": "Changed the title or artist of their song",
    "/my/links": "Changed their profile links",
    "/my/verify-email": "Asked for a new email confirmation",
    "/logout": "Signed out",
    "/admin/logout": "Signed out",
    "/admin/export.{fmt}": "Exported submissions",
    "/admin/file/{sub_id}": "Played an uploaded file",
}
AUDIT_GETS = {"/admin/export.{fmt}", "/admin/file/{sub_id}", "/operator/{sub_id}/open"}      # reads of submitter data
# Not staff actions (the public, a payment provider, or recorded in the login log instead)
EXEMPT = {"/login", "/register", "/submit", "/finish", "/s/{token}/edit", "/s/{token}/venmo/switch", "/mock-pay/{sub_id}", "/stripe/webhook", "/paypal/webhook", "/tunnel/ack",
          "/auth/apple/callback"}


def covered(path: str, methods: set[str]) -> bool:
    """Used by a test: every route that changes state must be labelled or deliberately exempt."""
    if path in LABELS or path in EXEMPT:
        return True
    return not (methods - {"GET", "HEAD", "OPTIONS"}) and path not in AUDIT_GETS


def target_text(params: dict) -> str:
    """Name the thing acted on. Looked up BEFORE the handler runs, so a deleted user or song is still named."""
    from . import db as dbmod
    from .db import Show, Submission, User
    s = dbmod.SessionLocal()
    try:
        if "sub_id" in params:
            r = s.get(Submission, int(params["sub_id"]))
            return f'"{(r.title or "Untitled")[:60]}" (#{r.id})' if r else f"submission #{params['sub_id']}"
        if "uid" in params:
            r = s.get(User, int(params["uid"]))
            return f"{r.username} (#{r.id}, {r.role})" if r else f"user #{params['uid']}"
        if "show_id" in params:
            r = s.get(Show, int(params["show_id"]))
            return f"{r.name[:60]} (#{r.id})" if r else f"show #{params['show_id']}"
        if "fmt" in params:
            return str(params["fmt"])[:10].upper()
    except Exception:       # noqa: BLE001  (a lookup problem must never block the action)
        return ""
    finally:
        s.close()
    return ""


_writes = 0


def record(*, user, route: str, method: str, target: str, detail: str, status: int, refused: bool,
           ip: str, via_cloudflare: bool, actor: str = "", role: str = "") -> None:
    """Never raises: a logging problem must not stop staff doing their job."""
    global _writes
    from . import db as dbmod
    s = dbmod.SessionLocal()
    try:
        s.add(AuditEntry(user_id=user.id if user else 0, username=(user.username if user else actor)[:40],
                         role=(user.role if user else role)[:20], action=route[:80], method=method[:6], target=target[:200],
                         detail=detail[:300], status=status, outcome="refused" if refused else "done", ip=ip[:64],
                         via_cloudflare=int(via_cloudflare)))
        s.commit()
        _writes += 1
        if _writes % 200 == 0:
            prune(s)
    except Exception:       # noqa: BLE001
        s.rollback()
    finally:
        s.close()


def prune(db: Session) -> None:
    db.execute(delete(AuditEntry).where(AuditEntry.at < utcnow() - timedelta(days=KEEP_DAYS)))
    total = db.scalar(select(func.count()).select_from(AuditEntry)) or 0
    if total > MAX_ROWS:
        cutoff = db.scalars(select(AuditEntry.id).order_by(AuditEntry.id.desc()).offset(MAX_ROWS - 1).limit(1)).first()
        if cutoff:
            db.execute(delete(AuditEntry).where(AuditEntry.id < cutoff))
    db.commit()
