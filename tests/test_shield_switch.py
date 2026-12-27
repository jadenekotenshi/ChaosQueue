"""The ChaosShield on/off switch. Off (the default) means no screening and no blocks, but never an unscreened picture."""
import os, tempfile
os.environ.update(DATA_DIR=os.environ.get("DATA_DIR") or tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from app import accounts, config, db as d, queues
from app.chaosshield import auth, jobs, scan
from tests.test_chaosshield_integration import (H, KEY, approve_and_play, c, clips, decision, enable_video, pytestmark,  # noqa: F401
                                                screening, upload, work)


def switch(c, on):
    r = c.post("/admin/shield/switch", data={"on": on}, headers=H, follow_redirects=False)
    assert r.status_code == 303
    return r


@pytest.fixture()
def off(c, monkeypatch):
    monkeypatch.setattr(config, "CHAOSSHIELD", False)
    return c


def state(c):
    return c.get(f"/shield/player/state?key={KEY}").json()


def test_it_is_off_by_default(monkeypatch):
    import subprocess, sys
    env = {k: v for k, v in os.environ.items() if k != "CHAOSSHIELD"}
    out = subprocess.run([sys.executable, "-c", "from app import config; print(config.CHAOSSHIELD)"], env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "False", out.stderr[-300:]


def test_off_a_flashing_video_is_not_blocked_but_plays_as_sound_only(off, clips, monkeypatch):
    enable_video(monkeypatch)                                  # even with everything else set to show video
    sid = upload(off, clips["strobe"], "s.mp4"); work()
    assert screening(sid).status == scan.NOT_SCREENED
    x = decision(sid, "preview")
    assert x.audio and not x.video and x.video_path is None
    page = off.get("/admin").text
    assert "ChaosShield is off" in page and "Video Blocked" not in page and "CHAOSSHIELD REPORT" not in page
    approve_and_play(off, sid)
    st = state(off)
    assert st["mode"] == "audio" and st["protection"]["video_ready"] is False
    assert off.get(st["media_url"]).headers["content-type"] == "audio/mp4"
    assert off.get(st["media_url"].replace("/audio?", "/video?")).status_code == 403
    assert "Sound only" in off.get("/operator").text


def test_off_limits_meant_for_screening_do_not_apply(off, clips, monkeypatch):
    monkeypatch.setattr(config, "SHIELD_MAX_DURATION_MIN", 0)
    a, b = upload(off, clips["mp3"], "a.mp3"), upload(off, clips["calm"], "v.mp4"); work()
    assert screening(a).status == scan.AUDIO_ONLY and screening(b).status == scan.NOT_SCREENED
    assert decision(a, "preview").audio and decision(b, "preview").audio


def test_off_a_video_without_sound_says_why(off, clips):
    sid = upload(off, clips["silent"], "q.mp4"); work()
    assert decision(sid, "preview").mode == "none"
    assert "This video has no sound" in off.get("/admin").text
    s = d.SessionLocal(); assert jobs.ensure_current(s) == 0; s.close()        # not tried again for ever


def test_turning_it_off_frees_blocked_songs_and_on_screens_everything_again(c, clips, monkeypatch):
    enable_video(monkeypatch)
    sid, silent = upload(c, clips["strobe"], "s.mp4"), upload(c, clips["calm"], "v.mp4"); work()
    assert screening(sid).status == scan.BLOCKED and decision(silent, "preview").video
    switch(c, "0")
    assert "Video Blocked" not in c.get("/admin").text and "Blocked videos" not in c.get("/admin/shield").text
    assert not decision(silent, "preview").video               # a passed video is hidden too
    s = d.SessionLocal(); assert d.get_setting(s, "shield_armed") == "0"; s.close()
    late = upload(c, clips["calm2"], "n.mp4"); work()
    assert screening(late).status == scan.NOT_SCREENED
    switch(c, "1")
    enable_video(monkeypatch)
    assert decision(late, "preview").mode == "none"            # not until it has been screened
    work()
    assert screening(late).status == scan.PASSED and decision(late, "preview").video
    assert screening(sid).status == scan.BLOCKED and not decision(sid, "preview").video


def test_a_failed_screening_is_done_again_as_sound_only(c, clips, monkeypatch):
    monkeypatch.setattr(config, "SHIELD_MAX_DURATION_MIN", 0)
    sid = upload(c, clips["calm"], "v.mp4"); work()
    assert screening(sid).status == scan.UNSUPPORTED and decision(sid, "preview").mode == "none"
    switch(c, "0"); work()
    assert decision(sid, "preview").audio


def test_a_job_that_was_waiting_follows_the_switch(c, clips):
    a = upload(c, clips["strobe"], "s.mp4"); switch(c, "0"); work()
    assert screening(a).status == scan.NOT_SCREENED
    b = upload(c, clips["calm"], "v.mp4"); switch(c, "1"); work()
    assert screening(b).status == scan.PASSED and screening(a).status == scan.BLOCKED


def test_switching_off_stops_a_running_screening(c, clips, monkeypatch):
    sid = upload(c, clips["strobe"], "s.mp4")
    real, times = scan.scan_file, iter(range(0, 10**6, 5))
    def slow(*a, **k):
        s = d.SessionLocal(); d.set_setting(s, "shield_on", "0"); s.commit(); s.close()
        return real(*a, **k)
    monkeypatch.setattr(scan, "scan_file", slow)
    monkeypatch.setattr(jobs.time, "monotonic", lambda: next(times))
    s = d.SessionLocal(); jobs.process_pending(s, max_jobs=1); s.close()
    assert screening(sid).status == scan.SCAN_FAILED
    s = d.SessionLocal(); assert jobs.ensure_current(s) == 1; s.close(); work()
    assert decision(sid, "preview").audio


def test_only_administrators_switch_it_and_it_is_logged(c):
    s = d.SessionLocal()
    for role in ("moderator", "operator"):
        accounts.create_user(s, f"sw_{role}", "correct horse battery", role)
    s.close()
    before = queues.fingerprint(s := d.SessionLocal()); s.close()
    switch(c, "0")
    after = queues.fingerprint(s := d.SessionLocal()); s.close()
    assert before != after                                     # open pages refresh themselves
    assert "Turn ChaosShield on" in c.get("/admin/shield").text
    assert c.post("/admin/shield/arm", headers=H).status_code == 409
    assert c.post("/admin/shield/switch", data={"on": "x"}, headers=H).status_code == 400
    audit = c.get("/admin/audit").text
    assert "Switched ChaosShield on or off" in audit and "turned OFF" in audit
    for role in ("moderator", "operator"):
        c.post("/logout", headers=H)
        assert c.post("/login", data={"username": f"sw_{role}", "password": "correct horse battery"}, headers=H, follow_redirects=False).status_code == 303
        assert "Turn ChaosShield on</button>" not in c.get("/admin/shield").text
        assert c.post("/admin/shield/switch", data={"on": "1"}, headers=H, follow_redirects=False).status_code == 403
