"""ChaosShield worker process: `python -m app.chaosshield.worker`.

Runs at reduced priority, one job at a time by default, and writes a heartbeat the
web app uses to decide whether playback protection is operational."""
import logging
import os
import time

from .. import config, db as dbmod, linkfetch, malware
from . import jobs

log = logging.getLogger("chaosshield.worker")


def _beat() -> None:
    """Keep the heartbeat fresh during a long download (the screening loop does the same while it decodes)."""
    s = dbmod.SessionLocal()
    try:
        jobs.heartbeat(s)
    finally:
        s.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        os.nice(config.SHIELD_NICE)
    except OSError:
        pass
    dbmod.init_db()
    throttle = jobs.make_throttle()
    _db = dbmod.SessionLocal()
    try:
        log.info('re-queued %s interrupted job(s)', jobs.requeue_interrupted(_db))
        log.info('re-queued %s interrupted link fetch(es)', linkfetch.requeue_interrupted(_db))
    finally:
        _db.close()
    log.info("ChaosShield worker started (nice=%s)", config.SHIELD_NICE)
    tick = 0
    while True:
        db = dbmod.SessionLocal()
        try:
            jobs.heartbeat(db)
            if tick % 5 == 0:
                jobs.ensure_current(db)
            checked = malware.process_one(db, beat=_beat)
            fetched = linkfetch.process_one(db, beat=_beat) if linkfetch.enabled() else 0
            if jobs.process_pending(db, max_jobs=1, throttle=throttle) == 0 and not fetched and not checked:
                if tick % 60 == 0:
                    jobs.cleanup_temp(db)
                time.sleep(2)
        except Exception:
            log.exception("worker loop error")
            time.sleep(5)
        finally:
            db.close()
        tick += 1


if __name__ == "__main__":
    main()
