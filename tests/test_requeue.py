"""A played song (e.g. skipped for now) can be put back in the queue at a chosen place."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
from datetime import timedelta
import pytest
from app import config, db as d, queues
from test_linkfetch import H, _song_with, c, guest          # noqa: F401
from test_submitters import register

PAID = dict(price_cents=700, payment_status="paid")


@pytest.fixture(autouse=True)
def nothing_starts_by_itself(monkeypatch):
    monkeypatch.setattr(config, "AUTO_START", False)


def song(status, n=0, **kw):
    kw.setdefault("tier", "free")
    if status == "played":
        kw.setdefault("played_at", d.utcnow()); kw.setdefault("started_at", d.utcnow())
    return _song_with(status, approved_at=d.utcnow() - timedelta(minutes=60 - n), **kw)[0]


def back(client, i, position="", where="own", back_to="/admin"):
    return client.post(f"/admin/{i}/requeue", data={"position": position, "where": where, "back_to": back_to}, headers=H, follow_redirects=False)


def get(i):
    s = d.SessionLocal(); x = s.get(d.Submission, i); s.close(); return x


def order():
    s = d.SessionLocal(); r = [x.id for x in queues.upcoming(s)]; s.close(); return r


@pytest.mark.parametrize("position,index", [("1", 0), ("2", 1), ("3", 2), ("", 3), ("99", 3)])
def test_a_free_song_goes_back_to_any_place(c, position, index):
    v = song("played", 0, warning=1, warning_note="strobe"); q = [song("approved", n) for n in (1, 2, 3)]
    was = get(v).approved_at
    assert f"/admin/{v}/requeue" in c.get("/admin").text
    assert back(c, v, position).headers["location"].startswith("/admin?ok=")
    assert order() == q[:index] + [v] + q[index:]
    x = get(v)
    assert (x.status, x.played_at, x.started_at, x.approved_at, x.warning, x.warning_note) == ("approved", None, None, was, 1, "strobe")


def test_paid_songs_keep_their_payment_and_kind(c):
    sup, a, b = song("approved", 1, tier="super", **PAID), song("approved", 2, tier="skip", **PAID), song("approved", 3, tier="skip", **PAID)
    f, v = song("approved", 4), song("played", 0, tier="skip", **PAID)
    assert "ok=" in back(c, v, "2").headers["location"]
    assert order() == [sup, a, v, b, f]
    assert (get(v).tier, get(v).payment_status, get(v).promoted_by) == ("skip", "paid", "")


def test_a_free_song_can_go_to_the_paid_queue_instead(c, monkeypatch):
    p, f, v = song("approved", 1, tier="skip", **PAID), song("approved", 2), song("played", 0)
    assert "ok=" in back(c, v, "1", "paid").headers["location"]
    assert order() == [v, p, f] and (get(v).promoted_by, get(v).payment_status) == ("admin", "none")
    w = song("played", 0); monkeypatch.setattr(config, "PAYMENT_MODE", "off")
    assert "error=" in back(c, w, "1", "paid").headers["location"] and get(w).status == "played"      # nothing half-done


def test_a_random_free_queue_takes_it_without_a_fixed_place(c):
    s = d.SessionLocal(); d.set_setting(s, "free_order", "random"); s.commit(); s.close()
    q, v = song("approved", 1), song("played", 0)
    assert "random" in back(c, v, "1").headers["location"]
    assert sorted(order()) == sorted([q, v])


def test_no_second_skip_alert(c):
    v = song("played", 0, tier="skip", **PAID); back(c, v)
    assert str(v) not in [str(x.get("id")) for x in c.get("/overlay/data").json().get("recent", [])]


@pytest.mark.parametrize("status", ["pending", "approved", "playing", "held", "rejected", "removed", "needs_edit"])
def test_only_played_songs(c, status):
    i = song(status); assert "error=" in back(c, i).headers["location"] and get(i).status == status


def test_not_from_another_show_nor_erased_nor_a_bad_position(c):
    old, gone, v = song("played", show_id=9999), song("played", erased_at=d.utcnow()), song("played")
    for i, pos in ((old, ""), (gone, ""), (v, "abc")):
        assert "error=" in back(c, i, pos).headers["location"] and get(i).status == "played"


def test_the_operator_console_has_it_too_and_others_do_not(c):
    v = song("played", url="https://example.com/secret-link")
    page = c.get("/operator").text
    assert f"/admin/{v}/requeue" in page and 'data-remember="opvault"' in page and "secret-link" not in page
    assert "requeue" not in guest("203.0.113.91").get("/queue").text
    g = guest("203.0.113.92"); register(g, name="fan_requeue")
    assert back(g, v).status_code in (303, 403) and get(v).status == "played"
    assert back(c, v, back_to="/operator").headers["location"].startswith("/operator?ok=")
    s = d.SessionLocal(); assert s.query(d.AuditEntry).filter_by(action="/admin/{sub_id}/requeue").count(); s.close()


@pytest.mark.parametrize("tier,kw", [("free", {}), ("skip", PAID), ("super", PAID)])
@pytest.mark.parametrize("others", [False, True])
def test_it_is_saved_when_no_song_of_its_kind_is_waiting(c, tier, kw, others):
    if others:                                     # songs of the other kinds only
        for t in {"free", "skip", "super"} - {tier}:
            song("approved", 1, tier=t, **({} if t == "free" else PAID))
    v = song("played", 0, tier=tier, **kw)
    assert "only" in back(c, v, "1").headers["location"]
    assert get(v).status == "approved" and v in order()
    s = d.SessionLocal(); e = s.query(d.AuditEntry).order_by(d.AuditEntry.id.desc()).first(); s.close()
    assert e.action == "/admin/{sub_id}/requeue" and f"(#{v})" in e.target


def test_the_vault_and_queue_pages_show_the_move(c):
    v = song("played", 0, tier="super", title="Deferred song", **PAID)
    back(c, v)
    page = c.get("/admin").text
    assert f"/admin/{v}/requeue" not in page and "Deferred song" in page.split("chaospass.png")[1].split("Free queue (")[0]
