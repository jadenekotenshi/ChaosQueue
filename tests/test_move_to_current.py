"""Moving a song from a past show into the current show."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app import accounts, config, db as d, queues, shows
from app.main import app, login_limiter, user_login_limiter, submit_limiter

H = {"origin": "http://localhost:8000"}
PW = "correct horse battery"


@pytest.fixture()
def c(monkeypatch):
    login_limiter.hits.clear(); user_login_limiter.hits.clear(); submit_limiter.hits.clear()
    monkeypatch.setattr(config, "SUBMIT_MIN_INTERVAL_S", 0)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal()
        s.query(d.Submission).delete(); s.query(d.Setting).delete(); s.query(d.Show).delete(); s.commit(); s.close()
        s = d.SessionLocal(); shows.current(s); s.close()                               # a fresh first show
        assert c.post("/login", data={"username": "admin", "password": PW}, headers=H, follow_redirects=False).status_code == 303
        yield c


def make(c, title, status="approved", tier="free", pay="none", held_status=""):
    r = c.post("/submit", data=dict(youtube_username="yt_" + title.lower(), name="Ann", email="", title=title, artist="A",
                                    source_type="link", url="https://example.com/x", tier="free", agree="yes"),
               headers=H, follow_redirects=False)
    assert r.status_code == 303
    s = d.SessionLocal()
    row = s.query(d.Submission).order_by(d.Submission.id.desc()).first()
    row.status, row.tier, row.payment_status, row.held_status = status, tier, pay, held_status
    if tier != "free":
        row.price_cents = 700
    if status == "approved":
        row.approved_at = d.utcnow()
    s.commit(); sid = row.id; s.close()
    return sid


def row(sid):
    s = d.SessionLocal(); r = s.get(d.Submission, sid); s.close(); return r


def new_show(c, name="Second show"):
    assert c.post("/admin/shows/new", data={"name": name}, headers=H, follow_redirects=False).status_code == 303


def move(c, sid, back="/admin/shows/1"):
    return c.post(f"/admin/{sid}/move-to-current", data={"back_to": back}, headers=H, follow_redirects=False)


def test_an_approved_song_moves_into_the_current_show_keeping_its_place_and_payment(c):
    a = make(c, "Alpha"); b = make(c, "Bravo", tier="skip", pay="paid")
    old = row(a).show_id
    new_show(c)
    cur = shows.current(d.SessionLocal()).id
    assert row(a).show_id == old != cur
    assert "Alpha" not in c.get("/queue").text                                     # not in tonight's queue yet
    r = move(c, a, f"/admin/shows/{old}")
    assert r.status_code == 303 and r.headers["location"].startswith(f"/admin/shows/{old}?msg=")
    assert move(c, b, f"/admin/shows/{old}").status_code == 303
    ra, rb = row(a), row(b)
    assert ra.show_id == cur and ra.carried_from == old and ra.status == "approved"
    assert rb.show_id == cur and rb.tier == "skip" and rb.payment_status == "paid" and rb.status == "approved"
    q = c.get("/queue").text
    assert "Alpha" in q and "Bravo" in q
    s = d.SessionLocal()
    assert [x.title for x in queues.upcoming(s)][:1] == ["Bravo"]                    # the paid skip still goes first
    s.close()
    assert "carried over" in c.get("/admin").text


def test_other_statuses_come_back_in_the_right_state(c):
    pend = make(c, "Pend", status="pending"); need = make(c, "Need", status="needs_edit")
    held = make(c, "Held", status="held", held_status="approved"); gone = make(c, "Gone", status="removed")
    old = row(pend).show_id
    new_show(c)                                                                      # (starts a new show; the held one carries itself)
    s = d.SessionLocal()
    s.query(d.Submission).filter_by(id=held).update({"status": "held", "held_status": "approved", "show_id": old}); s.commit(); s.close()
    for sid in (pend, need, held, gone):
        assert move(c, sid, f"/admin/shows/{old}").headers["location"].count("msg=") == 1, sid
    assert row(pend).status == "pending" and row(need).status == "needs_edit"
    assert row(held).status == "approved" and row(held).held_status == ""            # back to what it was held from
    assert row(gone).status == "pending" and row(gone).moderator_note == ""        # a removed song goes back to moderation
    cur = shows.current(d.SessionLocal()).id
    assert all(row(x).show_id == cur for x in (pend, need, held, gone))


def test_songs_that_cannot_move_are_refused_with_a_reason(c):
    rej = make(c, "Rejected", status="rejected"); played = make(c, "Played", status="played")
    onair = make(c, "OnAir", status="playing"); unpaid = make(c, "Unpaid", tier="skip", pay="pending")
    refunded = make(c, "Refunded", status="removed", tier="skip", pay="refunded")
    old = row(rej).show_id
    new_show(c)
    for sid, why in ((rej, "rejected"), (played, "rejected"), (onair, "rejected"), (unpaid, "payment"), (refunded, "refunded")):
        r = move(c, sid, f"/admin/shows/{old}")
        assert r.status_code == 303 and "error=" in r.headers["location"], sid
        assert row(sid).show_id == old
    here = make(c, "Here")                                                           # already in the current show
    assert "already%20in%20the%20current%20show" in move(c, here, "/admin").headers["location"]


def test_a_song_cannot_be_moved_into_a_show_that_has_ended(c):
    a = make(c, "Late"); old = row(a).show_id
    new_show(c)
    assert c.post("/admin/settings", data={"action": "end"}, headers=H, follow_redirects=False).status_code == 303
    r = move(c, a, f"/admin/shows/{old}")
    assert "error=" in r.headers["location"] and "has%20ended" in r.headers["location"]
    assert row(a).show_id == old


def test_the_past_show_page_offers_the_button_only_where_it_applies(c):
    a = make(c, "Offer"); rej = make(c, "Nope", status="rejected"); old = row(a).show_id
    assert "Move to current show" not in c.get(f"/admin/shows/{old}").text         # the current show's own page
    new_show(c)
    page = c.get(f"/admin/shows/{old}").text
    assert page.count("Move to current show") >= 1 and f"/admin/{a}/move-to-current" in page
    assert f"/admin/{rej}/move-to-current" not in page
    cur = shows.current(d.SessionLocal()).id
    assert "Move to current show" not in c.get(f"/admin/shows/{cur}").text
    r = c.post(f"/admin/{a}/move-to-current", data={"back_to": f"/admin/shows/{old}"}, headers=H, follow_redirects=True)
    assert "Moved into the current show." in r.text
    assert f"/admin/{a}/move-to-current" not in c.get(f"/admin/shows/{old}").text   # it has moved


def test_who_may_use_it_and_where_it_returns_to(c):
    a = make(c, "Guarded"); old = row(a).show_id; new_show(c)
    anon = TestClient(app, base_url="http://localhost:8000", client=("203.0.113.9", 50000))
    assert anon.post(f"/admin/{a}/move-to-current", headers=H, follow_redirects=False).status_code in (303, 401, 403)
    assert c.post(f"/admin/{a}/move-to-current", headers={"origin": "https://evil.example"}).status_code == 403
    assert row(a).show_id == old
    r = c.post(f"/admin/{a}/move-to-current", data={"back_to": "https://evil.example/x"}, headers=H, follow_redirects=False)
    assert r.headers["location"].startswith("/admin?")                                # never anywhere else
    assert c.post("/admin/99999/move-to-current", headers=H).status_code == 404


def test_skip_totals_follow_the_song_into_the_current_show(c):
    a = make(c, "Paid", tier="skip", pay="paid"); old = row(a).show_id
    new_show(c)
    s = d.SessionLocal(); cur = shows.current(s).id
    assert queues.skip_totals(s, old)["skips"] == 1 and queues.skip_totals(s, cur)["skips"] == 0
    s.close()
    move(c, a, f"/admin/shows/{old}")
    s = d.SessionLocal()
    assert queues.skip_totals(s, old)["skips"] == 0 and queues.skip_totals(s, cur)["skips"] == 1
    s.close()
