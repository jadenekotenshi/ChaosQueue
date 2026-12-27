"""Central playback authorization. EVERY path that could show or play submitted
media must call decide(); the UI hiding a button is never the control.

While ChaosShield is OFF, people decide instead: an uploaded video's picture is authorized when a moderator approved the
very file (by its SHA-256), the Kill flag is clear and, for broadcast, the song is approved or playing. The conditions
below about the engine, arming and configuration are about trusting the automatic screening, so they don't apply then.

While it is ON, video is authorized only when ALL hold:
  * video playback is enabled in configuration (off until validation sign-off)
  * playback protection is ARMED by the operator (it resets to DISARMED on every
    app start and on Kill Video) and the Kill flag is clear
  * the analysis engine heartbeat is fresh (protection operational)
  * the current file's SHA-256 equals the screened hash (media unchanged)
  * the stored result is PASSED, from this engine version, under the selected profile; or it is BLOCKED/CAUTION and an
    administrator overrode that very result after watching the video, and the song still carries its flashing-lights warning
  * (broadcast purpose) the submission is approved or playing
Audio-only is authorized for audio files and for the audio track extracted from
any fully analysed video (even a BLOCKED one) whose file hash still matches.
Anything else, or any error, resolves to mode 'none'.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from .. import branding, config
from ..db import Submission, get_setting
from . import ENGINE_VERSION, jobs, scan

_KEY = hashlib.sha256((config.SECRET_KEY or secrets.token_hex(32)).encode() + b"|chaosshield-grant").digest()
_hash_cache: dict = {}
REVIEWABLE = (scan.BLOCKED, scan.CAUTION)       # fully analysed, so a reviewer knows where to look
HAS_PICTURE = (scan.NOT_SCREENED, scan.PASSED, scan.CAUTION, scan.BLOCKED)      # what people can review while it is off
REVIEW_TTL_S = 2 * 3600


@dataclass(frozen=True)
class Decision:
    mode: str                       # video | audio_only | none
    video: bool
    audio: bool
    reason: str
    screening_status: str
    audio_path: Path | None = None
    video_path: Path | None = None
    sha256: str = ""
    notes: tuple = field(default_factory=tuple)


def file_sha(path: Path) -> str:
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _hash_cache:
        if len(_hash_cache) > 2000:
            _hash_cache.clear()
        _hash_cache[key] = jobs.sha256_file(path)
    return _hash_cache[key]


def protection_status(db: Session) -> dict:
    online = jobs.engine_online(db)
    armed = get_setting(db, "shield_armed") == "1"
    killed = get_setting(db, "shield_killed") == "1"
    enabled = config.SHIELD_VIDEO_PLAYBACK_ENABLED
    on = jobs.is_on(db)
    reasons = []
    if not on:
        if killed:
            reasons.append("Kill Video is active")
        return {"on": False, "video_ready": not killed, "engine_online": online, "armed": armed, "killed": killed,
                "video_enabled_in_config": enabled, "reasons": reasons}
    if not enabled:
        reasons.append("Video playback is not enabled in configuration (validation pending)")
    if not online:
        reasons.append("Analysis engine is offline")
    if killed:
        reasons.append("Kill Video is active")
    if not armed:
        reasons.append("Playback protection is not armed")
    return {"on": on, "video_ready": enabled and online and armed and not killed,
            "engine_online": online, "armed": armed, "killed": killed,
            "video_enabled_in_config": enabled, "reasons": reasons}


def decide(db: Session, sub: Submission, purpose: str = "broadcast") -> Decision:
    try:
        return _decide(db, sub, purpose)
    except Exception as e:           # fail closed on ANY error
        return Decision("none", False, False, f"Authorization error: {type(e).__name__}", "SCAN_FAILED")


def _decide(db: Session, sub: Submission, purpose: str) -> Decision:
    from .. import malware
    if sub.source_type == "file" and (wait := malware.waiting_reason(sub)):      # before anything opens the file
        return Decision("none", False, False, wait, scan.SCAN_FAILED if sub.malware_status else scan.PENDING)
    if sub.source_type != "file" or not sub.file_name:
        return Decision("none", False, False,
                        "Links cannot be screened. Ask the submitter for a media file.", scan.UNSUPPORTED)
    scr = jobs.current_screening(db, sub)
    if scr is None:
        return Decision("none", False, False, "Awaiting scan", scan.PENDING)
    status = scr.status
    if status not in scan.FINAL:
        return Decision("none", False, False, "Screening in progress", status)
    path = config.UPLOAD_DIR / sub.file_name
    if not path.is_file():
        return Decision("none", False, False, "Media file is missing", scan.SCAN_FAILED)
    sha = file_sha(path)
    if sha != scr.media_sha256:
        return Decision("none", False, False, "Media changed after screening", scan.PENDING, sha256=sha)
    current = jobs.is_current(db, scr)
    rep = scr.report
    audio_path = None
    if status == scan.AUDIO_ONLY:
        audio_path = path
    elif rep.get("audio_only_available") and scr.audio_file and (config.UPLOAD_DIR / scr.audio_file).is_file():
        audio_path = config.UPLOAD_DIR / scr.audio_file
    notes = []
    video_ok = False
    overridden = status in REVIEWABLE and scr.override_at is not None
    if not jobs.is_on(db):
        if status in HAS_PICTURE:
            if not picture_approved(sub, sha):
                notes.append("No moderator has approved this video's picture yet, so it plays as sound only")
            elif purpose == "broadcast" and sub.status not in ("approved", "playing"):
                notes.append("Not approved for broadcast")
            elif get_setting(db, "shield_killed") == "1":
                notes.append("Kill Video is active")
            else:
                video_ok = True
        elif status in (scan.UNSUPPORTED, scan.SCAN_FAILED):
            notes.append(scr.error or "Could not be prepared")
    elif status == scan.PASSED or overridden:
        prot = protection_status(db)
        okstate = purpose != "broadcast" or sub.status in ("approved", "playing")
        if not current:
            notes.append("Screening result is stale (engine or profile changed); re-scan pending")
        elif not okstate:
            notes.append("Not approved for broadcast")
        elif overridden and not sub.warning:
            notes.append("The block was overridden, but the flashing-lights warning was cleared; add the warning back")
        elif not prot["video_ready"]:
            notes.extend(prot["reasons"])
        else:
            video_ok = True
    elif status == scan.NOT_SCREENED:
        notes.append("Not screened, so it plays as sound only")
    elif status in REVIEWABLE:
        notes.append("Video locked by screening result")
    elif status in (scan.UNSUPPORTED, scan.SCAN_FAILED):
        notes.append(scr.error or "Could not be screened")
    audio_ok = audio_path is not None and (purpose != "broadcast" or sub.status in ("approved", "playing"))
    if status == scan.AUDIO_ONLY and not current:
        pass  # audio files carry no visual hazard; a stale profile does not affect them
    mode = "video" if video_ok else "audio_only" if audio_ok else "none"
    reason = ("; ".join(notes) if mode != "video" else
              "Approved by a moderator" if not jobs.is_on(db) else
              "Block overridden after a manual review" if overridden else "Screened and authorized")
    return Decision(mode, video_ok, audio_ok, reason, status, audio_path, path if video_ok else None,
                    sha, tuple(notes))


def picture_approved(sub: Submission, sha: str) -> bool:
    return bool(sha) and sub.video_ok_sha == sha


def review_problem(db: Session, sub: Submission) -> str:
    """Why this video can't be opened for manual review; "" when it can. The file must be malware-checked and be the very
    one that was screened."""
    from .. import malware
    if sub.source_type != "file" or not sub.file_name:
        return "Only uploaded videos can be reviewed here."
    if wait := malware.waiting_reason(sub):
        return f"This file can't be opened: {wait}."
    scr = jobs.current_screening(db, sub)
    on = jobs.is_on(db)
    if scr is None or scr.status not in scan.FINAL:
        return "Screening hasn't finished yet." if on else "This file is still being prepared. Try again in a moment."
    if not on and scr.status not in HAS_PICTURE:
        return "This file has no picture to review." if scr.status == scan.AUDIO_ONLY else f"This file can't be played: {scr.error or 'it could not be read'}."
    if on and scr.status not in REVIEWABLE:
        return branding.text("ChaosShield didn't block this for flashing or patterns, so there is nothing to override.")
    path = config.UPLOAD_DIR / sub.file_name
    if not path.is_file() or file_sha(path) != scr.media_sha256:
        return "The file is missing or has changed since it was screened."
    return ""


def override_problem(db: Session, sub: Submission) -> str:
    if p := review_problem(db, sub):
        return p
    if not jobs.is_on(db):
        return branding.text("ChaosShield is off, so there is no block to override.")
    if not jobs.is_current(db, jobs.current_screening(db, sub)):
        return "This result is out of date. Re-scan the video first, then review it again."
    if sub.status == "playing":                  # the video would appear on stream mid-song, without the operator's confirmation
        return "This song is on air. Wait until it has finished."
    return ""


# ---- signed, expiring grants bound to the exact media
def issue_grant(sub_id: int, kind: str, sha: str, ttl: int | None = None) -> str:
    exp = int(time.time()) + (ttl or config.SHIELD_GRANT_TTL_S)
    payload = json.dumps({"s": sub_id, "k": kind, "h": sha, "e": exp}, separators=(",", ":"))
    b = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    sig = hmac.new(_KEY, b.encode(), hashlib.sha256).hexdigest()
    return f"{b}.{sig}"


def verify_grant(token: str, sub_id: int, kind: str, sha: str) -> bool:
    try:
        b, sig = token.split(".")
        if not hmac.compare_digest(sig, hmac.new(_KEY, b.encode(), hashlib.sha256).hexdigest()):
            return False
        d = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        return d["s"] == sub_id and d["k"] == kind and d["h"] == sha and d["e"] > time.time()
    except Exception:
        return False
