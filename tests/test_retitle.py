"""A signed-in submitter changes only the title and artist of their own song."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
from datetime import timedelta
import pytest
from app import db as d, main, queues, shows
from test_submitters import H, admin_client, fresh, guest, register          # noqa: F401

PAID = dict(tier="skip", price_cents=700, payment_status="paid")


@pytest.fixture()
def fan():
    main.retitle_limiter.hits.clear()
    c = guest(); assert register(c).status_code == 303
    return c


def uid(name="fan_one"):
    s = d.SessionLocal(); i = s.query(d.User).filter_by(username=name).one().id; s.close(); return i


def song(status="approved", user=None, **kw):
    s = d.SessionLocal()
    kw.setdefault("title", "Old"); kw.setdefault("show_id", shows.current_id(s))
    x = d.Submission(submitter_name="Fan", youtube_username="f", youtube_key="f", artist="Band", source_type="link", url="https://example.com/x",
                     status=status, user_id=uid() if user is None else user, **kw)
    s.add(x); s.commit(); i = x.id; s.close(); return i


def get(i):
    s = d.SessionLocal(); x = s.get(d.Submission, i); s.close(); return x


def retitle(c, i, title="New", artist="Band"):
    return c.post(f"/my/songs/{i}/title", data={"title": title, "artist": artist}, headers=H, follow_redirects=False)


def order():
    s = d.SessionLocal(); r = [x.id for x in queues.upcoming(s)]; s.close(); return r


def test_a_song_waiting_for_moderation_is_simply_corrected(fan):
    i = song("pending")
    assert f'action="/my/songs/{i}/title"' in fan.get("/my").text
    assert retitle(fan, i, "  New \n name ", "Other").headers["location"].endswith("note=retitled")
    x = get(i)
    assert (x.title, x.artist, x.status, x.retitled_from, x.edit_count, x.url) == ("New name", "Other", "pending", "", 1, "https://example.com/x")


@pytest.mark.parametrize("mode", ["fifo", "random"])
def test_an_approved_song_is_checked_again_and_returns_to_its_place_without_a_second_alert(fan, mode):
    now = d.utcnow()
    ids = [song(title=f"S{n}", approved_at=now - timedelta(hours=5 - n), warning=1, warning_note="strobe", shuffle_key=n / 10) for n in range(3)]
    s = d.SessionLocal(); d.set_setting(s, "free_order", mode); d.set_setting(s, "autostart_hold", "1"); s.commit(); s.close()
    before, was = order(), get(ids[1]).approved_at
    assert retitle(fan, ids[1]).headers["location"].endswith("retitled_review")
    assert ids[1] not in order()                                             # new words are not on stream until someone has read them
    assert "New" not in guest("203.0.113.77").get("/queue").text
    a = admin_client(); page = a.get("/admin").text
    assert "Only the title or artist changed" in page and "S1 / Band" in page
    retitle(fan, ids[1], "Newer")                                            # changed twice: still shows the approved wording
    assert get(ids[1]).retitled_from == "S1 / Band"
    assert a.post(f"/admin/{ids[1]}/approve", headers=H, follow_redirects=False).status_code == 303
    x = get(ids[1])
    assert order() == before and (x.title, x.approved_at, x.retitled_from) == ("Newer", was, "")
    assert (x.warning, x.warning_note) == (1, "strobe")


def test_payment_and_a_hosts_promotion_survive(fan):
    a, b = song(approved_at=d.utcnow(), **PAID), song(approved_at=d.utcnow(), tier="skip", promoted_by="op")
    retitle(fan, a); retitle(fan, b)
    assert (get(a).tier, get(a).payment_status, get(a).price_cents) == ("skip", "paid", 700)
    assert (get(b).tier, get(b).promoted_by) == ("skip", "op")


def test_a_held_song_stays_held_and_comes_back_for_a_check(fan):
    i = song("held", held_status="approved", approved_at=d.utcnow())
    retitle(fan, i)
    assert (get(i).status, get(i).held_status, get(i).title) == ("held", "pending", "New")


@pytest.mark.parametrize("status", ["playing", "played", "rejected", "removed", "needs_edit"])
def test_too_late_once_it_is_on_air_finished_or_turned_down(fan, status):
    i = song(status)
    assert f'action="/my/songs/{i}/title"' not in fan.get("/my").text
    assert retitle(fan, i).headers["location"].endswith("retitle_late") and get(i).title == "Old"


def test_not_after_the_show_has_ended_or_for_an_older_show(fan):
    old, i = song(show_id=9999), song("pending")
    assert retitle(fan, old).headers["location"].endswith("retitle_late")
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "ended"); s.commit(); s.close()
    assert retitle(fan, i).headers["location"].endswith("retitle_late")


def test_only_the_owner_and_only_when_signed_in(fan):
    mine, guests, theirs = song("pending"), song("pending", user=0), song("pending", user=987654)
    assert retitle(fan, guests).status_code == retitle(fan, theirs).status_code == retitle(fan, 10**6).status_code == 404
    assert retitle(guest("203.0.113.78"), mine).status_code in (303, 401, 403)
    assert [get(i).title for i in (mine, guests, theirs)] == ["Old"] * 3


def test_nothing_changed_and_the_audit_trail(fan):
    i = song(approved_at=d.utcnow())
    assert retitle(fan, i, "Old").headers["location"].endswith("retitle_same") and get(i).status == "approved"
    retitle(fan, i)
    s = d.SessionLocal(); e = s.query(d.AuditEntry).filter_by(action="/my/songs/{sub_id}/title").order_by(d.AuditEntry.id.desc()).first(); s.close()
    assert e.username == "fan_one" and "was Old / Band now New / Band" in e.detail


def test_new_media_afterwards_drops_the_only_the_title_changed_note(fan):
    i = song(approved_at=d.utcnow()); retitle(fan, i)
    r = fan.post(f"/s/{get(i).edit_token}/edit", data=dict(title="New", source_type="link", url="https://example.org/other", agree="yes"),
                 headers=H, follow_redirects=False)
    assert r.status_code == 303 and get(i).retitled_from == "" and get(i).approved_at is None
