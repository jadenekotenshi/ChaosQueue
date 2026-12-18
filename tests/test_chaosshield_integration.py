"""Playback-protection behaviour against real encoded files. Fail-closed is the point."""
import io, os, shutil, subprocess, tempfile
from concurrent.futures import ThreadPoolExecutor
os.environ.update(DATA_DIR=os.environ.get("DATA_DIR") or tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app import config, db as d, queues
from app.main import app, login_limiter, user_login_limiter, submit_limiter
from app.chaosshield import auth, jobs, scan

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
H = {"origin": "http://localhost:8000"}
KEY = "pk-test"


def ffmpeg(args, out):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, str(out)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode()[-300:]
    return out.read_bytes()


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    t = tmp_path_factory.mktemp("clips")
    def vid(name, expr, with_audio=True):
        args = ["-f", "lavfi", "-i", "color=c=black:s=320x180:r=30:d=3"]
        if with_audio: args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=3"]
        args += ["-vf", f"geq=lum='{expr}':cb=128:cr=128,format=yuv420p", "-c:v", "libx264", "-crf", "8"]
        if with_audio: args += ["-c:a", "aac", "-shortest"]
        return ffmpeg(args, t / name)
    return {"strobe": vid("strobe.mp4", "255*lt(mod(T*8,2),1)"), "calm": vid("calm.mp4", "128"),
            "calm2": vid("calm2.mp4", "100"), "silent": vid("silent.mp4", "255*lt(mod(T*8,2),1)", False),
            "mp3": ffmpeg(["-f", "lavfi", "-i", "sine=frequency=300:duration=2", "-c:a", "libmp3lame"], t / "a.mp3")}


@pytest.fixture()
def c(monkeypatch):
    login_limiter.hits.clear(); user_login_limiter.hits.clear(); submit_limiter.hits.clear()
    monkeypatch.setattr(config, "SHIELD_ENFORCE", True)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal()
        for m in (d.Submission, d.Setting, d.Screening): s.query(m).delete()
        s.commit(); s.close()
        c.post("/login", data={"username": "admin", "password": "correct horse battery"}, headers=H)
        yield c


def upload(c, data, name, tier="free", **kw):
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="Z", email="z@z.z", source_type="file", tier=tier, agree="yes", **kw),
               headers=H, files={"audio": (name, io.BytesIO(data), "application/octet-stream")}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    loc = r.headers["location"]
    if "/mock-pay/" in loc:
        r = c.post(loc.replace("http://localhost:8000", ""), headers=H, follow_redirects=False)
        loc = r.headers["location"]
    tok = loc.split("/s/")[1].split("?")[0]
    s = d.SessionLocal(); sid = s.query(d.Submission).filter_by(edit_token=tok).one().id; s.close()
    return sid


def work():
    s = d.SessionLocal(); jobs.heartbeat(s); n = jobs.process_pending(s); s.close(); return n


def sub_of(sid):
    s = d.SessionLocal(); x = s.get(d.Submission, sid); s.close(); return x


def decision(sid, purpose="broadcast"):
    s = d.SessionLocal(); x = s.get(d.Submission, sid); r = auth.decide(s, x, purpose); s.close(); return r


def screening(sid):
    s = d.SessionLocal(); x = jobs.current_screening(s, s.get(d.Submission, sid)); s.close(); return x


def approve_and_play(c, sid):
    assert c.post(f"/admin/{sid}/approve", headers=H, follow_redirects=False).status_code == 303
    c.post("/admin/next", headers=H)


def enable_video(monkeypatch):
    monkeypatch.setattr(config, "SHIELD_VIDEO_PLAYBACK_ENABLED", True)
    c_ = TestClient  # noqa
    s = d.SessionLocal(); d.set_setting(s, "shield_armed", "1"); d.set_setting(s, "shield_killed", "0"); s.close()


# ------------------------------------------------------------------ screening states
def test_upload_creates_pending_job_and_nothing_is_playable_yet(c, clips):
    sid = upload(c, clips["calm"], "calm.mp4")
    assert screening(sid).status == "PENDING"
    dec = decision(sid, "preview")
    assert dec.mode == "none" and not dec.video and not dec.audio


def test_blocked_video_is_locked_but_audio_only_available(c, clips):
    sid = upload(c, clips["strobe"], "strobe.mp4"); work()
    assert screening(sid).status == "BLOCKED"
    dec = decision(sid, "preview")
    assert not dec.video and dec.audio and dec.mode == "audio_only"
    r = c.get(f"/admin/file/{sid}")
    assert r.status_code == 200 and r.content != clips["strobe"]        # derived audio, never the video
    assert r.content[4:8] == b"ftyp" and len(r.content) < len(clips["strobe"]) * 2
    html = c.get("/admin").text
    assert "Video Blocked" in html and "Repeated luminance flashes" in html and "Video LOCKED" in html


def test_audio_file_is_audio_only(c, clips):
    sid = upload(c, clips["mp3"], "a.mp3"); work()
    assert screening(sid).status == "AUDIO_ONLY"
    assert decision(sid, "preview").audio and c.get(f"/admin/file/{sid}").content == clips["mp3"]


def test_silent_blocked_video_has_no_audio_fallback(c, clips):
    sid = upload(c, clips["silent"], "silent.mp4"); work()
    dec = decision(sid, "preview")
    assert screening(sid).status == "BLOCKED" and dec.mode == "none"
    assert c.get(f"/admin/file/{sid}").status_code == 403


def test_corrupt_upload_fails_closed(c, clips):
    bad = bytearray(clips["calm"]); bad[len(bad) // 2: len(bad) // 2 + 3000] = b"\0" * 3000
    sid = upload(c, bytes(bad), "bad.mp4"); work()
    assert screening(sid).status in ("SCAN_FAILED", "UNSUPPORTED") and decision(sid, "preview").mode == "none"


def test_links_cannot_be_screened_but_are_clickable_in_a_new_tab_for_moderators(c):
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="L", email="l@l.l", source_type="link", url="https://youtu.be/xyz",
                                    tier="free", agree="yes"), headers=H, follow_redirects=False)
    assert r.status_code == 303
    html = c.get("/admin").text
    assert ('<a class="extlink" href="https://youtu.be/xyz" target="_blank" '
            'rel="noopener noreferrer nofollow">') in html
    s = d.SessionLocal(); sub = s.query(d.Submission).one(); dec = auth.decide(s, sub); s.close()
    assert dec.mode == "none" and dec.screening_status == "UNSUPPORTED"


def test_duplicate_submission_uses_cache(c, clips):
    a = upload(c, clips["strobe"], "s1.mp4"); work()
    b = upload(c, clips["strobe"], "s2.mp4"); work()
    rb = screening(b).report
    assert screening(b).status == "BLOCKED" and rb.get("cache_hit_of_job") == screening(a).id


# ------------------------------------------------------------------ authorization
def test_video_stays_locked_while_playback_disabled_in_config(c, clips):
    sid = upload(c, clips["calm"], "calm.mp4"); work()
    assert screening(sid).status == "PASSED"
    c.post(f"/admin/{sid}/approve", headers=H); c.post("/admin/next", headers=H)
    dec = decision(sid)
    assert not dec.video and dec.mode == "audio_only" and "not enabled" in dec.reason


def test_full_authorized_video_path_then_kill(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work()
    approve_and_play(c, sid)
    enable_video(monkeypatch)
    st = c.get(f"/shield/player/state?key={KEY}").json()
    assert st["mode"] == "video" and st["audio_url"]
    assert c.get(st["media_url"]).status_code == 200
    assert c.get(st["media_url"].rsplit("g=", 1)[0] + "g=forged").status_code == 403
    # Kill Video: video revoked immediately, audio continues
    assert c.post("/admin/shield/kill", headers=H, follow_redirects=False).status_code == 303
    st2 = c.get(f"/shield/player/state?key={KEY}").json()
    assert st2["mode"] == "audio" and st2["media_url"].startswith("/shield/media/%d/audio" % sid)
    assert c.get(st["media_url"]).status_code == 403                    # old video grant is dead
    assert c.get(st2["media_url"]).status_code == 200                   # audio keeps working
    # video stays hidden until explicitly armed again
    assert c.get(f"/shield/player/state?key={KEY}").json()["mode"] == "audio"
    c.post("/admin/shield/arm", headers=H)
    assert c.get(f"/shield/player/state?key={KEY}").json()["mode"] == "video"


def test_blocked_video_never_gets_video_even_when_armed(c, clips, monkeypatch):
    sid = upload(c, clips["strobe"], "strobe.mp4"); work()
    approve_and_play(c, sid); enable_video(monkeypatch)
    st = c.get(f"/shield/player/state?key={KEY}").json()
    assert st["mode"] == "audio"
    assert c.get(f"/shield/media/{sid}/video?key={KEY}&g=x").status_code == 403


def test_unapproved_submission_is_not_broadcast_authorized(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work(); enable_video(monkeypatch)
    assert decision(sid, "broadcast").mode == "none"                    # not approved
    assert decision(sid, "preview").video                               # eligible, but approval gates broadcast


def test_media_changed_after_screening_is_locked(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work()
    approve_and_play(c, sid); enable_video(monkeypatch)
    assert decision(sid).video
    p = config.UPLOAD_DIR / sub_of(sid).file_name
    p.write_bytes(p.read_bytes() + b"tamper")
    dec = decision(sid)
    assert dec.mode == "none" and "changed" in dec.reason


def test_profile_change_invalidates_cached_pass(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work()
    approve_and_play(c, sid); enable_video(monkeypatch)
    assert decision(sid).video
    assert c.post("/admin/shield/profile", data={"profile": "standard"}, headers=H).status_code in (200, 303)
    dec = decision(sid)
    assert not dec.video and dec.mode == "none"          # re-scan already queued: locked until it completes
    assert work() >= 1 and screening(sid).profile_id == "standard"
    enable_video(monkeypatch); assert decision(sid).video


def test_engine_offline_hides_video(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work(); approve_and_play(c, sid); enable_video(monkeypatch)
    assert decision(sid).video
    s = d.SessionLocal(); d.set_setting(s, "shield_heartbeat", "2000-01-01T00:00:00+00:00"); s.close()
    dec = decision(sid)
    assert not dec.video and dec.audio and "offline" in dec.reason.lower()


def test_app_restart_disarms(c, clips, monkeypatch):
    s = d.SessionLocal(); d.set_setting(s, "shield_armed", "1"); s.close()
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)):
        pass                                                           # lifespan startup runs again
    s = d.SessionLocal(); assert d.get_setting(s, "shield_armed") == "0"; s.close()


def test_authorization_error_fails_closed(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work()
    monkeypatch.setattr(auth, "_decide", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert decision(sid).mode == "none"


def test_player_and_kill_api_require_credentials(c, clips):
    anon = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
    assert anon.get("/shield/player/state").status_code == 403
    assert anon.get("/shield/player/state?key=wrong").status_code == 403
    assert anon.get("/player").status_code == 403
    assert anon.get("/shield/media/1/video?key=wrong&g=x").status_code == 403
    assert anon.get("/admin/file/1", follow_redirects=False).status_code == 303
    assert anon.post("/admin/shield/kill", headers=H, follow_redirects=False).status_code == 303
    assert anon.post("/shield/kill").status_code == 401
    assert anon.post("/shield/kill", headers={"Authorization": "Bearer nope"}).status_code == 401
    ok = anon.post("/shield/kill", headers={"Authorization": "Bearer api-test"})
    assert ok.status_code == 200
    s = d.SessionLocal(); assert d.get_setting(s, "shield_killed") == "1" and d.get_setting(s, "shield_armed") == "0"; s.close()


def test_grant_expiry_and_binding():
    g = auth.issue_grant(5, "video", "abc", ttl=60)
    assert auth.verify_grant(g, 5, "video", "abc")
    assert not auth.verify_grant(g, 6, "video", "abc") and not auth.verify_grant(g, 5, "audio", "abc")
    assert not auth.verify_grant(g, 5, "video", "different-hash")
    assert not auth.verify_grant(auth.issue_grant(5, "video", "abc", ttl=-5), 5, "video", "abc")


def test_concurrent_requests_after_kill_all_denied(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work(); approve_and_play(c, sid); enable_video(monkeypatch)
    url = c.get(f"/shield/player/state?key={KEY}").json()["media_url"]
    c.post("/admin/shield/kill", headers=H)
    with ThreadPoolExecutor(16) as ex:
        codes = list(ex.map(lambda _: TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)).get(url).status_code, range(24)))
    assert set(codes) == {403}


# ------------------------------------------------------------------ queue behaviour
def test_paid_skip_does_not_bypass_screening_or_start_unsafe_media(c, clips, monkeypatch):
    monkeypatch.setattr(config, "LINK_PLAYBACK", False)      # strict mode: link songs can never be started
    link = c.post("/submit", data=dict(youtube_username="yt_tester", name="P", email="p@p.p", source_type="link", url="https://example.com/v",
                                       tier="super", agree="yes"), headers=H, follow_redirects=False)
    loc = c.post(link.headers["location"].replace("http://localhost:8000", ""), headers=H, follow_redirects=False)
    s = d.SessionLocal(); super_id = s.query(d.Submission).filter_by(tier="super").one().id; s.close()
    free_id = upload(c, clips["mp3"], "a.mp3"); work()
    for i in (super_id, free_id):
        c.post(f"/admin/{i}/approve", headers=H)
    c.post("/admin/next", headers=H)
    assert sub_of(super_id).status == "approved"         # paid link can't start: no screenable media
    assert sub_of(free_id).status == "playing"           # screened audio file is started instead


def test_interrupted_scan_is_requeued_not_trusted(c, clips):
    sid = upload(c, clips["calm"], "calm.mp4")
    s = d.SessionLocal(); j = s.query(d.Screening).one(); j.status = "SCANNING"; s.commit()
    assert decision(sid, "preview").mode == "none"                      # mid-scan is never playable
    assert jobs.requeue_interrupted(s) == 1 and s.get(d.Screening, j.id).status == "PENDING"; s.close()
    work(); assert screening(sid).status == "PASSED"


def test_edit_with_new_media_requires_new_screening(c, clips, monkeypatch):
    sid = upload(c, clips["calm"], "calm.mp4"); work()
    c.post(f"/admin/{sid}/approve", headers=H)           # approved, queued (not yet playing)
    tok = sub_of(sid).edit_token
    r = c.post(f"/s/{tok}/edit", data=dict(title="n", source_type="file", agree="yes"), headers=H,
               files={"audio": ("new.mp4", io.BytesIO(clips["strobe"]), "video/mp4")}, follow_redirects=False)
    assert r.status_code == 303 and screening(sid).status == "PENDING"
    assert decision(sid, "preview").mode == "none"
    work(); assert screening(sid).status == "BLOCKED"


def test_operator_consoles_play_the_song_on_air_as_audio_only(c, clips):
    sid = upload(c, clips["mp3"], "secretname.mp3", title="Hidden Title"); work()
    approve_and_play(c, sid)
    assert sub_of(sid).status == "playing"
    r = c.get(f"/operator/{sid}/audio")
    assert r.status_code == 200 and r.content == clips["mp3"] and r.headers["cache-control"] == "no-store"
    full, lite = c.get("/operator").text, c.get("/operator/lite").text
    for page in (full, lite):
        assert 'id="playaudio"' in page and f'src="/operator/{sid}/audio"' in page
    quiet = c.get("/operator/lite?info=0").text                                              # the stream-safe form hides the title too
    assert "secretname" not in lite and ".mp3" not in lite                                   # file names never reach the lite page
    assert "Hidden Title" not in quiet and "Hidden Title" in lite and 'id="playaudio"' in quiet
    assert "controls" in full.split('id="localaudio"')[1][:60]                               # full console shows a scrubber
    assert "controls" not in lite.split('id="localaudio"')[1][:60]
    js = c.get("/static/operator.js").text
    assert "listening()" in js and "!listening()" in js                                      # the refresh must not cut a song off


def test_a_video_is_never_sent_to_the_operator_only_its_audio(c, clips):
    sid = upload(c, clips["strobe"], "strobe.mp4"); work()
    approve_and_play(c, sid)
    assert screening(sid).status == "BLOCKED"
    r = c.get(f"/operator/{sid}/audio")
    assert r.status_code == 200 and r.content != clips["strobe"] and r.content[4:8] == b"ftyp"
    assert len(r.content) < len(clips["strobe"]) * 2


def test_no_audio_means_no_play_button_and_a_refusal(c, clips):
    sid = upload(c, clips["silent"], "silent.mp4"); work()
    approve_and_play(c, sid)
    assert sub_of(sid).status != "playing"                                  # ChaosShield won't start it at all
    assert c.get(f"/operator/{sid}/audio").status_code == 409
    db = d.SessionLocal(); db.get(d.Submission, sid).status = "playing"; db.commit(); db.close()   # even if forced onto the air
    assert c.get(f"/operator/{sid}/audio").status_code == 403
    assert 'id="playaudio"' not in c.get("/operator").text and 'id="playaudio"' not in c.get("/operator/lite").text


def test_only_the_song_on_air_can_be_played_and_only_when_signed_in(c, clips):
    on_air = upload(c, clips["mp3"], "a.mp3"); waiting = upload(c, clips["mp3"], "b.mp3"); work()
    approve_and_play(c, on_air)
    c.post(f"/admin/{waiting}/approve", headers=H)
    assert sub_of(waiting).status == "approved"
    assert c.get(f"/operator/{waiting}/audio").status_code == 409           # queued songs are not offered
    assert c.get(f"/operator/{on_air}/audio").status_code == 200
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50001)) as anon:
        r = anon.get(f"/operator/{on_air}/audio", follow_redirects=False)
        assert r.status_code in (303, 401, 403) and r.content != clips["mp3"]
