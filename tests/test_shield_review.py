"""Manual review of a blocked video, and the override. The video must stay locked unless every condition holds."""
import pytest
import test_chaosshield_integration as base
from test_chaosshield_integration import H, KEY, approve_and_play, c, clips, decision, screening, sub_of, upload, work   # noqa: F401
from app import accounts, config, db as d
from app.chaosshield import jobs, scan

pytestmark = base.pytestmark
PW = "another horse battery"


@pytest.fixture()
def armed(c, monkeypatch):
    monkeypatch.setattr(config, "SHIELD_VIDEO_PLAYBACK_ENABLED", True); monkeypatch.setattr(config, "SHIELD_PLAYER_TOKEN", KEY)
    c.post("/admin/shield/arm", headers=H); return c


def grant_of(c, sid):
    r = c.post(f"/admin/shield/review/{sid}", data={"ack": "yes"}, headers=H); assert r.status_code == 200, r.text[:300]
    return r.text.split("/video?g=")[1].split('"')[0]


def override(c, sid, grant=None, **kw):
    data = dict(grant=grant or grant_of(c, sid), reason="slow fade, not a strobe", confirm="yes"); data.update(kw)
    return c.post(f"/admin/shield/review/{sid}/override", data=data, headers=H, follow_redirects=False)


def as_role(c, role):
    """Sign the same client in as a fresh account of this role."""
    s = d.SessionLocal(); s.query(d.User).filter_by(username=f"rev{role}").delete()
    s.add(d.User(username=f"rev{role}", role=role, password_hash=accounts.hash_password(PW))); s.commit(); s.close()
    c.post("/logout", headers=H)
    assert c.post("/login", data={"username": f"rev{role}", "password": PW}, headers=H, follow_redirects=False).status_code == 303


def blocked(c, clips):
    sid = upload(c, clips["strobe"], "s.mp4"); work(); assert screening(sid).status == scan.BLOCKED; return sid


def test_video_appears_only_after_the_reviewer_confirms(c, clips):
    sid = blocked(c, clips); page = c.get(f"/admin/shield/review/{sid}").text
    assert "<video" not in page and "not photosensitive" in page and "Repeated luminance flashes" in page
    assert c.post(f"/admin/shield/review/{sid}", headers=H).status_code == 400
    assert c.get(f"/admin/shield/review/{sid}/video").status_code == 403 and c.get(f"/admin/shield/review/{sid}/video?g=x.y").status_code == 403
    g = grant_of(c, sid); page = c.post(f"/admin/shield/review/{sid}", data={"ack": "yes"}, headers=H).text
    assert "autoplay" not in page and 'preload="none"' in page
    r = c.get(f"/admin/shield/review/{sid}/video?g={g}"); assert r.content == clips["strobe"] and r.headers["cache-control"] == "no-store"
    assert not decision(sid, "preview").video                                    # looking changes nothing
    assert f"/admin/shield/review/{sid}" in c.get("/admin").text and f"/admin/shield/review/{sid}" in c.get("/admin/shield").text


def test_override_lets_this_video_play_with_a_warning(armed, clips):
    c = armed; sid = blocked(c, clips); assert override(c, sid).status_code == 303
    s = sub_of(sid); assert s.warning == 1 and "manual review" in s.warning_note
    scr = screening(sid); assert scr.override_by == "admin" and scr.status == scan.BLOCKED      # the finding itself is kept
    assert not decision(sid).video                                               # not approved yet
    approve_and_play(c, sid); st = c.get(f"/shield/player/state?key={KEY}").json()
    assert st["mode"] == "video" and "admin" not in st["reason"] and c.get(st["media_url"]).content == clips["strobe"]
    a = d.SessionLocal(); e = a.query(d.AuditEntry).filter(d.AuditEntry.action.contains("/override")).order_by(d.AuditEntry.id.desc()).first(); a.close()
    assert e.username == "admin" and e.detail == "slow fade, not a strobe" and f"#{sid}" in e.target
    c.post("/admin/shield/kill", headers=H); assert c.get(f"/shield/player/state?key={KEY}").json()["mode"] == "audio"


def test_every_other_lock_still_applies(armed, clips, monkeypatch):
    c = armed; sid = blocked(c, clips); override(c, sid); c.post(f"/admin/{sid}/approve", headers=H); assert decision(sid).video
    c.post(f"/admin/{sid}/warning", data={"action": "clear"}, headers=H); assert not decision(sid).video and "warning" in decision(sid).reason
    c.post(f"/admin/{sid}/warning", data={"action": "set"}, headers=H); assert decision(sid).video
    c.post("/admin/shield/disarm", headers=H); assert not decision(sid).video
    c.post("/admin/shield/arm", headers=H); monkeypatch.setattr(config, "SHIELD_VIDEO_PLAYBACK_ENABLED", False); assert not decision(sid).video


def test_blocking_again_takes_effect_at_once(armed, clips):
    c = armed; sid = blocked(c, clips); override(c, sid); approve_and_play(c, sid); assert decision(sid).video
    url = c.get(f"/shield/player/state?key={KEY}").json()["media_url"]
    as_role(c, "moderator"); c.post(f"/admin/shield/review/{sid}/revoke", headers=H)
    assert not decision(sid).video and decision(sid).audio and c.get(url).status_code == 403


def test_override_lapses_with_a_new_scan_a_new_profile_or_a_changed_file(armed, clips):
    c = armed; sid = blocked(c, clips); override(c, sid); c.post(f"/admin/{sid}/approve", headers=H)
    c.post("/admin/shield/rescan", headers=H); work(); assert screening(sid).override_at is None and not decision(sid).video
    override(c, sid); assert decision(sid).video
    c.post("/admin/shield/profile", data={"profile": "standard"}, headers=H); assert not decision(sid).video
    work(); assert screening(sid).status == scan.BLOCKED and not decision(sid).video
    override(c, sid); assert decision(sid).video
    (config.UPLOAD_DIR / sub_of(sid).file_name).write_bytes(clips["strobe"] + b"x"); assert not decision(sid).video


def test_the_same_file_sent_again_is_not_covered(armed, clips):
    c = armed; a = blocked(c, clips); override(c, a); b = upload(c, clips["strobe"], "again.mp4"); work()
    c.post(f"/admin/{b}/approve", headers=H); assert screening(b).override_at is None and not decision(b).video


def test_override_needs_the_review_a_reason_and_the_confirmation(armed, clips):
    c = armed; sid = blocked(c, clips); other = upload(c, clips["strobe"] + b"\0" * 8, "o.mp4"); work()
    assert override(c, sid, grant="x.y").status_code == 403 and override(c, sid, grant=grant_of(c, other)).status_code == 403
    assert override(c, sid, reason=" ").status_code == 400 and override(c, sid, confirm="").status_code == 400
    assert screening(sid).override_at is None and sub_of(sid).warning == 0


def test_not_while_the_song_is_on_air(armed, clips):
    c = armed; sid = blocked(c, clips); approve_and_play(c, sid); assert sub_of(sid).status == "playing"
    assert override(c, sid).status_code == 409 and not decision(sid).video


def test_who_may_do_what(c, clips):
    sid = blocked(c, clips); admin_grant = grant_of(c, sid)
    as_role(c, "moderator"); g = grant_of(c, sid); assert c.get(f"/admin/shield/review/{sid}/video?g={g}").status_code == 200
    assert c.get(f"/admin/shield/review/{sid}/video?g={admin_grant}").status_code == 403             # someone else's view
    assert override(c, sid, grant=g).status_code == 403 and "Only an administrator" in c.post(f"/admin/shield/review/{sid}", data={"ack": "yes"}, headers=H).text
    for role in ("operator", "submitter"):
        as_role(c, role)
        for r in (c.get(f"/admin/shield/review/{sid}"), c.get(f"/admin/shield/review/{sid}/video?g={g}"), override(c, sid, grant=g),
                  c.post(f"/admin/shield/review/{sid}", data={"ack": "yes"}, headers=H), c.post(f"/admin/shield/review/{sid}/revoke", headers=H)):
            assert r.status_code == 403, role
    as_role(c, "operator"); assert "/admin/shield/review/" not in c.get("/admin/shield").text + c.get("/operator").text
    c.post("/logout", headers=H); assert "/login" in c.get(f"/admin/shield/review/{sid}", follow_redirects=False).headers["location"]
    assert screening(sid).override_at is None


def test_only_blocked_videos_can_be_reviewed(c, clips, monkeypatch):
    for data, name in ((clips["calm"], "calm.mp4"), (clips["mp3"], "a.mp3")):
        sid = upload(c, data, name)
        assert c.post(f"/admin/shield/review/{sid}", data={"ack": "yes"}, headers=H).status_code == 409      # not screened yet
        work(); r = c.post(f"/admin/shield/review/{sid}", data={"ack": "yes"}, headers=H); assert r.status_code == 409 and "<video" not in r.text
    sid = blocked(c, clips); g = grant_of(c, sid)
    from app import malware
    monkeypatch.setattr(malware, "waiting_reason", lambda sub: "Waiting for the malware scan")
    assert c.get(f"/admin/shield/review/{sid}/video?g={g}").status_code == 409


def test_an_older_database_gets_the_columns(tmp_path):
    import sqlalchemy as sa
    eng = sa.create_engine(f"sqlite:///{tmp_path}/old.db"); d.Base.metadata.create_all(eng)
    with eng.begin() as x:
        for col in ("override_by", "override_reason", "override_at"): x.execute(sa.text(f"ALTER TABLE screenings DROP COLUMN {col}"))
        x.execute(sa.text("INSERT INTO screenings (submission_id,file_name,media_sha256,status,progress,profile_id,settings_hash,engine_version,report_json,error,audio_file,priority,created_at) VALUES (1,'f','','BLOCKED',1,'','','','','','',0,'2026-01-01')"))
    d._migrate(eng); d._migrate(eng)
    with eng.connect() as x: assert tuple(x.execute(sa.text("SELECT override_by, override_at FROM screenings")).one()) == ("", None)
