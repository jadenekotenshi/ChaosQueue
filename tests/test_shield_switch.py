"""The ChaosShield on/off switch. Off (the default) means no screening and no blocks: moderators watch each
video, and only a picture they approved is shown."""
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


def approve(c, sid, **kw):
    assert c.post(f"/admin/{sid}/approve", data=kw, headers=H, follow_redirects=False).status_code == 303


def ready(c, clips, monkeypatch, clip="strobe"):
    monkeypatch.setattr(config, "SHIELD_PLAYER_TOKEN", KEY)
    sid = upload(c, clips[clip], "s.mp4"); work()
    return sid, screening(sid).media_sha256


def grant_of(c, sid):
    r = c.post(f"/admin/shield/review/{sid}", data={"ack": "yes"}, headers=H); assert r.status_code == 200, r.text[:300]
    return r.text.split("/video?g=")[1].split('"')[0]


def test_off_a_moderator_watches_and_approves_the_video(off, clips, monkeypatch):
    """Video playback is not enabled or armed here: that is about the automatic screening."""
    sid, sha = ready(off, clips, monkeypatch)
    assert screening(sid).status == scan.NOT_SCREENED and not decision(sid, "preview").video
    page = off.get("/admin").text
    assert "Watch the video" in page and "Video Blocked" not in page and "CHAOSSHIELD REPORT" not in page
    assert f'name="picture" value="{sha}"' in page and "watched all of it?" in page          # Approve asks first
    first = off.get(f"/admin/shield/review/{sid}").text
    assert "<video" not in first and "not photosensitive" in first and "What ChaosShield found" not in first
    assert off.get(f"/admin/shield/review/{sid}/video?g={grant_of(off, sid)}").content == clips["strobe"]
    assert not decision(sid, "preview").video                                                # looking changes nothing
    approve(off, sid, picture=sha); off.post("/admin/next", headers=H)
    st = state(off)
    assert st["mode"] == "video" and st["protection"]["video_ready"] and off.get(st["media_url"]).content == clips["strobe"]
    assert "Video, approved by a moderator" in off.get("/operator").text
    assert "/video" not in off.get("/operator").text and "<video" not in off.get("/operator").text
    off.post("/admin/shield/kill", headers=H)                                                # still the emergency stop
    assert state(off)["mode"] == "audio" and off.get(st["media_url"]).status_code == 403
    assert "Kill Video is active" in off.get("/operator").text
    off.post("/admin/shield/arm", headers=H)
    assert state(off)["mode"] == "video"
    off.post(f"/admin/shield/review/{sid}/revoke", headers=H)
    assert state(off)["mode"] == "audio"


def test_off_an_approval_that_never_asked_about_the_picture_gives_sound_only(off, clips, monkeypatch):
    sid, sha = ready(off, clips, monkeypatch)
    approve(off, sid, picture="0" * 64)                       # asked about another file; an old page sends nothing at all
    x = decision(sid); assert x.mode == "audio_only" and "No moderator" in x.reason
    assert off.post(f"/admin/shield/review/{sid}/allow", data={"grant": "a.b", "confirm": "yes"}, headers=H).status_code == 403
    g = grant_of(off, sid)
    off.post("/admin/next", headers=H)                        # not while it is on air
    assert off.post(f"/admin/shield/review/{sid}/allow", data={"grant": g, "confirm": "yes"}, headers=H).status_code == 409
    s = d.SessionLocal(); s.get(d.Submission, sid).status = "approved"; s.commit(); s.close()
    assert off.post(f"/admin/shield/review/{sid}/allow", data={"grant": g}, headers=H).status_code == 400
    assert off.post(f"/admin/shield/review/{sid}/allow", data={"grant": g, "confirm": "yes"}, headers=H, follow_redirects=False).status_code == 303
    assert decision(sid).video and "Allowed a video&#39;s picture" in off.get("/admin/audit").text


def test_off_a_changed_file_has_to_be_watched_again(off, clips, monkeypatch):
    sid, sha = ready(off, clips, monkeypatch)
    approve(off, sid, picture=sha); assert decision(sid, "preview").video
    s = d.SessionLocal(); f = s.get(d.Submission, sid).file_name; s.close()
    (config.UPLOAD_DIR / f).write_bytes(clips["calm"])
    assert not decision(sid, "preview").video
    other = upload(off, clips["calm2"], "o.mp4"); work()
    import io
    off.post(f"/admin/{sid}/edit-link", data={"title": "t", "artist": "a"}, files={"audio": ("n.mp4", io.BytesIO(clips["calm"]), "video/mp4")}, headers=H)
    work(); assert not decision(sid, "preview").video and not decision(other, "preview").video


def test_operators_cannot_watch_or_allow(off, clips, monkeypatch):
    sid, _ = ready(off, clips, monkeypatch); g = grant_of(off, sid)
    s = d.SessionLocal(); accounts.create_user(s, "sw_op2", "correct horse battery", "operator"); s.close()
    off.post("/logout", headers=H)
    assert off.post("/login", data={"username": "sw_op2", "password": "correct horse battery"}, headers=H, follow_redirects=False).status_code == 303
    assert off.get(f"/admin/shield/review/{sid}/video?g={g}", follow_redirects=False).status_code in (303, 403)
    assert off.post(f"/admin/shield/review/{sid}/allow", data={"grant": g, "confirm": "yes"}, headers=H, follow_redirects=False).status_code in (303, 403)
    assert not decision(sid, "preview").video


def test_off_limits_meant_for_screening_do_not_apply(off, clips, monkeypatch):
    monkeypatch.setattr(config, "SHIELD_MAX_DURATION_MIN", 0)
    a, b = upload(off, clips["mp3"], "a.mp3"), upload(off, clips["calm"], "v.mp4"); work()
    assert screening(a).status == scan.AUDIO_ONLY and screening(b).status == scan.NOT_SCREENED
    assert decision(a, "preview").audio and decision(b, "preview").audio


def test_off_a_video_without_sound_can_be_approved(off, clips):
    sid = upload(off, clips["silent"], "q.mp4"); work()
    assert decision(sid, "preview").mode == "none"             # nothing to play until someone has watched it
    approve(off, sid, picture=screening(sid).media_sha256)
    assert decision(sid).mode == "video"
    s = d.SessionLocal(); assert jobs.ensure_current(s) == 0; s.close()        # not tried again for ever


def test_turning_it_off_frees_blocked_songs_and_on_screens_everything_again(c, clips, monkeypatch):
    enable_video(monkeypatch)
    sid, silent = upload(c, clips["strobe"], "s.mp4"), upload(c, clips["calm"], "v.mp4"); work()
    assert screening(sid).status == scan.BLOCKED and decision(silent, "preview").video
    switch(c, "0")
    assert "Video Blocked" not in c.get("/admin").text and "Blocked videos" not in c.get("/admin/shield").text
    assert not decision(silent, "preview").video               # people decide now, even about one that passed
    approve(c, sid, picture=screening(sid).media_sha256); assert decision(sid).video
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
    assert c.post("/admin/shield/switch", data={"on": "x"}, headers=H).status_code == 400
    audit = c.get("/admin/audit").text
    assert "Switched ChaosShield on or off" in audit and "turned OFF" in audit
    for role in ("moderator", "operator"):
        c.post("/logout", headers=H)
        assert c.post("/login", data={"username": f"sw_{role}", "password": "correct horse battery"}, headers=H, follow_redirects=False).status_code == 303
        assert "Turn ChaosShield on</button>" not in c.get("/admin/shield").text
        assert c.post("/admin/shield/switch", data={"on": "1"}, headers=H, follow_redirects=False).status_code == 403
