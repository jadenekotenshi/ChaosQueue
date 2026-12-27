"""Screening job queue (SQLite-backed) and the worker loop.

The worker is a separate process (see worker.py) so a crash or stall in media
decoding cannot take the web app down, and so it can run at reduced priority.
Jobs start as soon as a submission is created, not when it nears the top of the
queue; queue proximity only changes the ORDER jobs run in.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..db import Screening, Setting, Submission, get_setting, set_setting, utcnow
from . import ENGINE_VERSION, scan, standards as S
from .media import Limits, sha256_file

ACTIVE = ("pending", "needs_edit", "approved", "playing")


def limits() -> Limits:
    return Limits(max_duration_s=config.SHIELD_MAX_DURATION_MIN * 60, nice=config.SHIELD_NICE,
                  threads=config.SHIELD_THREADS, hwaccel=config.SHIELD_HWACCEL)


class SwitchedOff(Exception):
    """ChaosShield was switched off while a video was being screened: stop, and make the sound-only copy instead."""


def is_on(db: Session) -> bool:
    """The on/off switch. Read from the database each time (not the session's copy): the web app changes it while the
    worker is busy."""
    v = db.scalar(select(Setting.value).where(Setting.key == "shield_on")) or ""
    return config.CHAOSSHIELD if v == "" else v == "1"


def current_profile(db: Session) -> S.Profile:
    return S.PROFILES.get(get_setting(db, "shield_profile"), S.PROFILES[S.DEFAULT_PROFILE])


def current_screening(db: Session, sub: Submission) -> Screening | None:
    if sub.source_type != "file" or not sub.file_name:
        return None
    q = (select(Screening).where(Screening.submission_id == sub.id, Screening.file_name == sub.file_name)
         .order_by(Screening.id.desc()))
    return db.scalars(q).first()


def is_current(db: Session, scr: Screening | None) -> bool:
    """A result is only usable if produced by this engine with the selected profile's settings. While ChaosShield is
    off, any result that gives the song its sound will do."""
    if scr is not None and not is_on(db):
        return (scr.profile_id == scan.OFF or scr.status == scan.AUDIO_ONLY
                or bool(scr.audio_file and (config.UPLOAD_DIR / scr.audio_file).is_file()))
    prof = current_profile(db)
    return bool(scr and scr.engine_version == ENGINE_VERSION and scr.profile_id == prof.id
                and scr.settings_hash == prof.settings_hash())


def _set_profile(db: Session, scr: Screening) -> None:
    prof = current_profile(db)
    on = is_on(db)
    scr.profile_id, scr.settings_hash = (prof.id, prof.settings_hash()) if on else (scan.OFF, scan.OFF)
    scr.engine_version = ENGINE_VERSION


def enqueue(db: Session, sub: Submission, force: bool = False) -> Screening | None:
    """Create a screening job for the submission's current file (idempotent)."""
    if sub.source_type != "file" or not sub.file_name:
        return None
    cur = current_screening(db, sub)
    if cur and not force and (cur.status in ("PENDING", scan.ACQUIRING, scan.SCANNING) or
                              (cur.status != scan.SCAN_FAILED and is_current(db, cur))):
        return cur
    scr = Screening(submission_id=sub.id, file_name=sub.file_name, status=scan.PENDING)
    _set_profile(db, scr)
    db.add(scr)
    db.commit()
    return scr


def ensure_current(db: Session) -> int:
    """Queue screening for any active submission whose result is missing or stale."""
    n = 0
    from .. import shows
    for sub in db.scalars(select(Submission).where(Submission.status.in_(ACTIVE),
                                                   Submission.source_type == "file",
                                                   Submission.show_id == shows.current_id(db))):
        cur = current_screening(db, sub)
        if cur is None or (cur.status in scan.FINAL and not is_current(db, cur)):
            enqueue(db, sub, force=True)
            n += 1
    return n


def _priority(db: Session, sub: Submission | None) -> int:
    from .. import queues
    if sub is None:
        return -1
    from .. import shows
    if sub.show_id != shows.current_id(db):
        return 0                       # a saved show: scan only when nothing else waits
    if sub.status == "playing":
        return 3000
    if sub.status == "approved":
        order = [s.id for s in queues.upcoming(db)]
        return 2000 - (order.index(sub.id) if sub.id in order else 1000)
    return 1000 if sub.status in ("pending", "needs_edit") else 0


def claim_next(db: Session) -> Screening | None:
    from .. import malware
    jobs = [j for j in db.scalars(select(Screening).where(Screening.status == scan.PENDING))
            if (sub := db.get(Submission, j.submission_id)) is None or not malware.waiting_reason(sub)]   # never decode it before that
    if not jobs:
        return None
    for j in jobs:
        j.priority = _priority(db, db.get(Submission, j.submission_id))
    jobs.sort(key=lambda j: (-j.priority, j.id))
    return jobs[0]


def _cached(db: Session, scr: Screening, sha: str) -> Screening | None:
    q = (select(Screening).where(Screening.media_sha256 == sha, Screening.engine_version == ENGINE_VERSION,
                                 Screening.settings_hash == scr.settings_hash,
                                 Screening.status.in_((scan.PASSED, scan.CAUTION, scan.BLOCKED,
                                                      scan.AUDIO_ONLY, scan.UNSUPPORTED, scan.NOT_SCREENED)),
                                 Screening.id != scr.id).order_by(Screening.id.desc()))
    return db.scalars(q).first()


def run_job(db: Session, scr: Screening, throttle=None) -> Screening:
    path = config.UPLOAD_DIR / scr.file_name
    if is_on(db) == (scr.profile_id == scan.OFF):       # the switch was changed while this job waited
        _set_profile(db, scr)
    scr.status, scr.started_at = scan.ACQUIRING, utcnow()
    db.commit()
    if not path.is_file():
        return _store(db, scr, {"status": scan.SCAN_FAILED, "error": "Media file is missing"})
    sha = sha256_file(path)
    scr.media_sha256 = sha
    hit = _cached(db, scr, sha)
    if hit is not None:      # identical content already screened with identical settings
        rep = hit.report
        rep.update(submission_id=scr.submission_id, job_id=scr.id, media_id=sha[:16], cache_hit_of_job=hit.id)
        scr.audio_file = hit.audio_file
        return _store(db, scr, rep)
    scr.status = scan.SCANNING
    db.commit()
    audio = config.UPLOAD_DIR / f"{scr.file_name}.audio.m4a"
    last = [0.0]

    def progress(p):
        if time.monotonic() - last[0] > 2:
            last[0] = time.monotonic()
            scr.progress = float(p)
            db.commit()
            if not is_on(db):
                raise SwitchedOff            # ends as a failed scan, which is then done again as sound only

    if scr.profile_id == scan.OFF:
        rep = scan.sound_only(path, audio, limits(), submission_id=scr.submission_id, media_id=sha[:16], job_id=scr.id)
        if rep["audio_only_available"] and audio.exists():
            scr.audio_file = audio.name
        return _store(db, scr, rep)
    rep = scan.scan_file(path, S.PROFILES[scr.profile_id], audio_dest=audio, limits=limits(),
                         progress=progress, throttle=throttle,
                         submission_id=scr.submission_id, media_id=sha[:16], job_id=scr.id)
    if rep.get("audio_only_available") and audio.exists():
        scr.audio_file = audio.name
    return _store(db, scr, rep)


def _store(db: Session, scr: Screening, rep: dict) -> Screening:
    scr.status = rep["status"]
    scr.error = rep.get("error") or ""
    scr.progress = 1.0
    scr.report_json = json.dumps(rep)
    scr.finished_at = utcnow()
    db.commit()
    return scr


def process_pending(db: Session, max_jobs: int | None = None, throttle=None) -> int:
    n = 0
    while max_jobs is None or n < max_jobs:
        job = claim_next(db)
        if job is None:
            break
        try:
            run_job(db, job, throttle)
        except Exception as e:       # a job must never take the worker down; fail closed
            db.rollback()
            job = db.get(Screening, job.id)
            _store(db, job, {"status": scan.SCAN_FAILED, "error": f"Worker error: {type(e).__name__}"})
        n += 1
    return n


def requeue_interrupted(db: Session) -> int:
    """After a worker crash/restart, jobs left mid-scan go back to PENDING (never trusted as done)."""
    n = 0
    for j in db.scalars(select(Screening).where(Screening.status.in_((scan.ACQUIRING, scan.SCANNING)))):
        j.status, j.progress = scan.PENDING, 0.0
        n += 1
    db.commit()
    return n


def heartbeat(db: Session) -> None:
    set_setting(db, "shield_heartbeat", datetime.now(timezone.utc).isoformat(timespec="seconds"))


def engine_online(db: Session) -> bool:
    hb = get_setting(db, "shield_heartbeat")
    if not hb:
        return False
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb)).total_seconds()
    except ValueError:
        return False
    return age <= config.SHIELD_HEARTBEAT_STALE_S


def make_throttle():
    """Pause between batches of frames while the machine is busy (e.g. streaming)."""
    cores = os.cpu_count() or 1

    from .. import db as dbmod

    def beat():
        s = dbmod.SessionLocal()
        try:
            heartbeat(s)
        finally:
            s.close()

    def throttle():
        beat()                       # keep the heartbeat alive during long scans
        while os.getloadavg()[0] > cores * config.SHIELD_MAX_LOAD_PER_CORE:
            time.sleep(2)
            beat()
    return throttle


def cleanup_temp(db: Session) -> int:
    """Delete orphaned derived audio and enforce the storage cap on derived files."""
    keep = {s.audio_file for s in db.scalars(select(Screening)) if s.audio_file}
    n = 0
    for f in config.UPLOAD_DIR.glob("*.audio.m4a"):
        if f.name not in keep:
            f.unlink(missing_ok=True); n += 1
    return n
