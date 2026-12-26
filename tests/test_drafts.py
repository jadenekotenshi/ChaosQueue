"""A guest's song is kept while they log in or sign up (app/drafts.py)."""
import os
import tempfile
from datetime import timedelta

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery", PAYMENT_MODE="mock",
                  BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import accounts, config, db as dbmod, main, payments, queues
from app.db import Draft, Submission, User

PW = "a long enough password"
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 64


@pytest.fixture
def c(monkeypatch):
    monkeypatch.setattr(config, "GUEST_SIGNUP_PROMPT", True)
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", True)
    for v in vars(main).values():
        if isinstance(v, main.RateLimiter):
            v.hits.clear()
    with TestClient(main.app, base_url="http://localhost:8000", headers={"Origin": "http://localhost:8000"}, follow_redirects=False) as cl:
        db = dbmod.SessionLocal()
        for m in (Submission, Draft):
            db.query(m).delete()
        db.query(User).filter(User.role == "submitter").delete()
        db.commit(); db.close()
        for f in config.UPLOAD_DIR.iterdir():
            f.unlink()
        yield cl


def rows(model):
    db = dbmod.SessionLocal()
    try:
        return list(db.scalars(select(model)))
    finally:
        db.close()


def files():
    return sorted(f.name for f in config.UPLOAD_DIR.iterdir())


def send(c, audio=None, **kw):
    f = dict(name="Fan", email="fan@example.com", youtube_username="@fan", title="Song", artist="Me", note="hi",
             source_type="link", url="https://example.com/a", tier="free", agree="yes") | kw
    return c.post("/submit", data=f, files={"audio": audio} if audio else None)


def signup(c, name="fan1"):
    return c.post("/register", data=dict(username=name, email="fan@example.com", password=PW, confirm_password=PW))


def go(c, action="send"):
    return c.post("/finish", data={"action": action})


def test_sign_up_then_one_click_sends_it(c):
    r = send(c, source_type="file", url="", audio=("My song.wav", WAV, "audio/wav"))
    assert r.headers["location"] == "/register" and not rows(Submission) and len(rows(Draft)) == 1 and len(files()) == 1
    t = c.get("/register").text
    assert "hasn't been sent yet" in t and "My song.wav" in t and 'value="fan@example.com"' in t and "Send as a guest" in t
    assert signup(c).headers["location"] == "/finish"
    p = c.get("/finish"); assert "Send my song" in p.text and "Free queue" in p.text and "My song.wav" in p.text and p.headers["cache-control"] == "no-store"
    assert not rows(Submission)                                     # signing up alone sends nothing
    r = go(c); s = rows(Submission)[0]; u = [u for u in rows(User) if u.username == "fan1"][0]
    assert r.headers["location"] == f"/s/{s.edit_token}" and s.user_id == u.id
    assert (s.submitter_name, s.youtube_username, s.title, s.artist, s.note, s.source_type) == ("Fan", "fan", "Song", "Me", "hi", "file")
    assert s.original_filename == "My song.wav" and files() == [s.file_name] and s.terms_version and not rows(Draft)
    assert "Song" in c.get("/my").text
    assert go(c).headers["location"] == "/my" and len(rows(Submission)) == 1                  # a second click


def test_log_in_instead_even_after_a_wrong_password(c):
    signup(c, "old.fan"); c.post("/logout"); send(c)
    bad = c.post("/login", data=dict(username="old.fan", password="nope")); assert bad.status_code == 401 and "hasn't been sent yet" in bad.text
    assert c.post("/login", data=dict(username="old.fan", password=PW)).headers["location"] == "/finish"
    go(c); assert rows(Submission)[0].user_id
    c.post("/logout"); assert c.post("/login", data=dict(username="old.fan", password=PW)).headers["location"] == "/home"


def test_guests_can_still_send_it(c):
    send(c); assert c.get("/finish").headers["location"] == "/register"
    assert go(c).headers["location"].startswith("/s/") and rows(Submission)[0].user_id == 0 and not rows(Draft)


def test_paid_songs_go_on_to_payment_and_survive_a_failed_checkout(c, monkeypatch):
    send(c, tier="skip"); assert "and pay $" in c.get("/register").text
    signup(c); assert "Send my song and pay" in c.get("/finish").text
    real = payments.start_checkout
    monkeypatch.setattr(payments, "start_checkout", lambda sub: 1 / 0)
    assert go(c).status_code == 502 and not rows(Submission) and len(rows(Draft)) == 1
    monkeypatch.setattr(payments, "start_checkout", real)
    assert "mock-pay" in go(c).headers["location"] and rows(Submission)[0].payment_status == "pending"


def test_changing_it_keeps_the_file_unless_replaced(c):
    send(c, source_type="file", url="", audio=("a.wav", WAV, "audio/wav")); first = files()
    t = c.get("/").text; assert "This is your saved song" in t and "Saved file: <strong>a.wav" in t and 'value="Song"' in t
    assert send(c, source_type="file", url="", title="New name").headers["location"] == "/register"
    assert files() == first and len(rows(Draft)) == 1
    send(c, source_type="file", url="", title="New name", audio=("b.wav", WAV, "audio/wav"))
    assert len(files()) == 1 and files() != first
    signup(c); send(c, title="Now a link")                          # signed in: straight in, and the saved one is used up
    s = rows(Submission)[0]; assert (s.title, s.source_type, s.file_name) == ("Now a link", "link", "") and not files() and not rows(Draft)


def test_checked_again_when_sent(c, monkeypatch):
    send(c); monkeypatch.setattr(queues, "available_tiers", lambda db: {})
    r = go(c); assert r.status_code == 400 and "not available" in r.text and 'value="Song"' in r.text and not rows(Submission)
    monkeypatch.undo(); monkeypatch.setattr(config, "GUEST_SIGNUP_PROMPT", True)
    db = dbmod.SessionLocal(); db.query(Draft).update({"terms_version": "older"}); db.commit(); db.close()
    r = go(c); assert r.status_code == 400 and "terms were just updated" in r.text and not rows(Submission)


def test_refused_songs_are_not_saved(c):
    assert send(c, name=" ").status_code == 400 and send(c, agree="").status_code == 400
    assert send(c, source_type="file", url="", audio=("x.wav", b"not audio", "audio/wav")).status_code == 400
    assert not rows(Draft) and not files()


def test_private_to_the_visitor_and_deleted_when_dropped_or_old(c):
    send(c, source_type="file", url="", audio=("a.wav", WAV, "audio/wav"))
    other = TestClient(main.app, base_url="http://localhost:8000", headers={"Origin": "http://localhost:8000"}, follow_redirects=False)
    assert "a.wav" not in other.get("/register").text + other.get("/").text and go(other).headers["location"] == "/" and not rows(Submission)
    assert "Song" not in other.get("/queue").text
    assert go(c, "nonsense").status_code == 400
    assert go(c, "discard").headers["location"] == "/" and not rows(Draft) and not files()
    send(c, source_type="file", url="", audio=("a.wav", WAV, "audio/wav"))
    db = dbmod.SessionLocal(); d = db.query(Draft).one(); d.created_at -= timedelta(hours=13); db.commit(); db.close()
    assert "hasn't been sent" not in c.get("/register").text
    main._prune_drafts(); assert not rows(Draft) and not files()


def test_off_or_sign_up_closed_means_straight_in(c, monkeypatch):
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", False); assert send(c).headers["location"].startswith("/s/")
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", True); monkeypatch.setattr(config, "GUEST_SIGNUP_PROMPT", False)
    assert send(c).headers["location"].startswith("/s/") and "saved" not in c.get("/register").text
