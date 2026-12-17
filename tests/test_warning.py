"""Approve with a flashing-lights warning."""
import os, tempfile
os.environ.update(DATA_DIR=os.environ.get("DATA_DIR") or tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import csv, io
import pytest
from fastapi.testclient import TestClient
from app import config, db as d
from app.main import app, login_limiter, user_login_limiter, submit_limiter

H = {"origin": "http://localhost:8000"}


@pytest.fixture()
def c(monkeypatch):
    login_limiter.hits.clear(); user_login_limiter.hits.clear(); submit_limiter.hits.clear()
    monkeypatch.setattr(config, "SHIELD_ENFORCE", False)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal()
        for m in (d.Submission, d.Setting, d.Screening, d.Show): s.query(m).delete()
        s.commit(); s.close()
        assert c.post("/login", data={"username": "admin", "password": "correct horse battery"}, headers=H,
                      follow_redirects=False).status_code == 303
        yield c


def submit(c, title, tier="free"):
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="Ann", email="a@b.c", title=title, artist="A", source_type="link",
                                    url="https://example.com/" + title, tier=tier, agree="yes"),
               headers=H, follow_redirects=False)
    loc = r.headers["location"]
    if "/mock-pay/" in loc:
        loc = c.post(loc.replace("http://localhost:8000", ""), headers=H, follow_redirects=False).headers["location"]
    s = d.SessionLocal(); x = s.query(d.Submission).filter_by(title=title).one(); out = (x.id, x.edit_token); s.close()
    return out


def row(sid):
    s = d.SessionLocal(); x = s.get(d.Submission, sid); s.close(); return x


def approve(c, sid, **data):
    assert c.post(f"/admin/{sid}/approve", data=data, headers=H, follow_redirects=False).status_code == 303


def test_plain_approve_has_no_warning_even_if_a_note_is_typed(c):
    a, _ = submit(c, "alpha"); approve(c, a, warning_note="ignored")
    assert row(a).status == "approved" and row(a).warning == 0 and row(a).warning_note == ""


def test_approve_with_warning_sets_flag_and_note(c):
    a, _ = submit(c, "alpha"); approve(c, a, warn="1", warning_note="  strobe   at 1:20  ")
    x = row(a); assert x.status == "approved" and x.warning == 1 and x.warning_note == "strobe at 1:20"


def test_note_is_optional_truncated_and_escaped(c):
    a, _ = submit(c, "alpha"); approve(c, a, warn="1", warning_note="<script>alert(1)</script>" + "x" * 400)
    assert len(row(a).warning_note) == 200
    html = c.get("/admin").text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    b, _ = submit(c, "bravo"); approve(c, b, warn="1")
    assert row(b).warning == 1 and row(b).warning_note == ""


def test_operator_sees_warning_on_now_playing_and_next_up_with_confirmation(c):
    a, _ = submit(c, "alpha"); b, _ = submit(c, "bravo")
    approve(c, a, warn="1", warning_note="red strobe"); approve(c, b)
    html = c.get("/operator").text
    assert "NEXT UP HAS A FLASHING LIGHTS WARNING" in html and "red strobe" in html
    assert 'data-confirm="The next song has a FLASHING LIGHTS WARNING' in html
    c.post("/admin/next", headers=H)                                       # alpha goes on air
    html = c.get("/operator").text
    assert "FLASHING LIGHTS WARNING: this song is on now" in html and "Look away" in html
    assert "NEXT UP HAS A FLASHING" not in html and "FLASHING LIGHTS WARNING. Are you ready" not in html


def test_no_confirmation_when_next_song_has_no_warning(c):
    a, _ = submit(c, "alpha"); approve(c, a)
    assert "data-confirm=\"The next song has a FLASHING" not in c.get("/operator").text


def test_public_queue_and_overlay_show_the_warning_without_the_note(c):
    a, _ = submit(c, "alpha"); b, _ = submit(c, "bravo")
    approve(c, a, warn="1", warning_note="private detail"); approve(c, b)
    anon = TestClient(app, base_url="http://localhost:8000", client=("198.51.100.4", 1))
    q = anon.get("/queue").text
    assert "Flashing lights" in q and "private detail" not in q
    data = anon.get("/overlay/data").json()
    assert data["next"][0]["warning"] is True and data["next"][1]["warning"] is False
    assert "private detail" not in anon.get("/overlay/data").text


def test_add_update_and_clear_warning_after_approval(c):
    a, _ = submit(c, "alpha"); approve(c, a)
    assert c.post(f"/admin/{a}/warning", data={"action": "set", "warning_note": "strobe"}, headers=H,
                  follow_redirects=False).status_code == 303
    assert row(a).warning == 1 and row(a).warning_note == "strobe"
    c.post(f"/admin/{a}/warning", data={"action": "set", "warning_note": "strobe at 2:00"}, headers=H)
    assert row(a).warning_note == "strobe at 2:00"
    c.post(f"/admin/{a}/warning", data={"action": "clear"}, headers=H)
    assert row(a).warning == 0 and row(a).warning_note == ""
    assert c.post(f"/admin/{a}/warning", data={"action": "bogus"}, headers=H).status_code == 400


def test_warning_cannot_change_on_finished_or_other_show_submissions(c):
    a, _ = submit(c, "alpha"); approve(c, a); c.post("/admin/next", headers=H); c.post("/admin/next", headers=H)
    assert row(a).status == "played"
    assert c.post(f"/admin/{a}/warning", data={"action": "set"}, headers=H).status_code == 409
    b, _ = submit(c, "bravo")
    c.post("/admin/shows/new", data={"name": "B"}, headers=H)
    assert c.post(f"/admin/{b}/warning", data={"action": "set"}, headers=H).status_code == 409


def test_editing_a_submission_clears_its_warning(c):
    a, tok = submit(c, "alpha"); approve(c, a, warn="1", warning_note="strobe")
    anon = TestClient(app, base_url="http://localhost:8000", client=("198.51.100.4", 1))
    r = anon.post(f"/s/{tok}/edit", data=dict(title="alpha2", source_type="link", url="https://example.com/z",
                                              agree="yes"), headers=H, follow_redirects=False)
    assert r.status_code == 303
    x = row(a); assert x.status == "pending" and x.warning == 0 and x.warning_note == ""


def test_moderators_can_use_it_and_it_is_exported(c):
    from app import accounts
    s = d.SessionLocal()
    if not s.query(d.User).filter_by(username="modw").first():
        accounts.create_user(s, "modw", "moderator password 1", "moderator")
    s.close()
    a, _ = submit(c, "alpha")
    m = TestClient(app, base_url="http://localhost:8000", client=("203.0.113.7", 1))
    assert m.post("/login", data={"username": "modw", "password": "moderator password 1"}, headers=H,
                  follow_redirects=False).status_code == 303
    assert m.post(f"/admin/{a}/approve", data={"warn": "1", "warning_note": "strobe"}, headers=H,
                  follow_redirects=False).status_code == 303
    rows = list(csv.reader(io.StringIO(c.get("/admin/export.csv").content.decode("utf-8-sig"))))
    h = rows[0]; r = rows[1]
    assert r[h.index("Flashing warning")] == "YES" and r[h.index("Warning note")] == "strobe"
