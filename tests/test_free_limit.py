"""Free songs per person: a limit on unpaid songs per account, one per YouTube name for guests, shown on the submit page."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import re
import pytest
from app import config, db as d, main, queues
from test_linkfetch import H, MP3, _song_with, c, guest          # noqa: F401  (c is signed in as the administrator)


def limits(client, **kw):
    return client.post("/admin/limits", data={"free_max": "", "max_queue": "", **kw}, headers=H, follow_redirects=False)


def send(client, yt="Fan", tier="free", **kw):
    data = dict(name="F", email="f@example.com", youtube_username=yt, title="T", source_type="link",
                url="https://www.youtube.com/watch?v=abc", tier=tier, agree="yes", **kw)
    return client.post("/submit", data=data, headers=H, follow_redirects=False)


def left(client):
    m = re.search(r"can still send for this show: <strong>(\d+)</strong>", client.get("/").text)
    return int(m.group(1)) if m else None


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    monkeypatch.setattr(main, "throttle_submission", lambda request: "")


def test_off_by_default(c):
    assert left(c) is None and left(guest()) is None
    assert [send(guest()).status_code for _ in range(3)] == [303] * 3


def test_an_account_gets_the_configured_number_and_sees_what_is_left(c):
    assert limits(c, user_free_max="2").status_code == 303
    assert left(c) == 2
    assert send(c, "one").status_code == 303 and left(c) == 1
    assert send(c, "two").status_code == 303 and left(c) == 0             # another YouTube name doesn't help
    r = send(c, "three")
    assert r.status_code == 400 and "used all 2 of your free songs" in r.text.replace("&#39;", "'")
    assert send(c, "three", tier="skip").status_code == 303               # paid songs are still welcome
    page = c.get("/").text
    free = re.search(r'<input type="radio" name="tier" value="free"[^>]*>', page).group(0)
    assert "disabled" in free and "checked" not in free
    assert not re.search(r'name="tier" value="(skip|super)"[^>]*checked', page)   # nobody is steered into paying
    s = d.SessionLocal(); assert s.query(d.Submission).filter_by(tier="free").count() == 2; s.close()


def test_a_guest_gets_one_per_youtube_name_whatever_the_limit(c):
    limits(c, user_free_max="5")
    g = guest()
    assert left(g) == 1 and send(g, "@Fan").status_code == 303
    assert left(g) == 1                                                   # the page can't know who a guest is
    r = send(g, "FAN")
    assert r.status_code == 400 and "already been used for a free song" in r.text and "up to 5" in r.text
    assert send(g, "Other").status_code == 303
    assert send(g, "fan", tier="skip").status_code == 303


def test_a_guest_cannot_use_the_name_of_an_account_that_already_sent_one(c):
    limits(c, user_free_max="2")
    assert send(c, "star").status_code == 303
    assert send(guest(), "star").status_code == 400


def test_what_counts(c):
    limits(c, user_free_max="3")
    s = d.SessionLocal(); key = lambda: queues.free_songs_left(s, 0, "k")
    assert key() == 1
    for kw in (dict(status="rejected"), dict(status="removed"), dict(status="approved", carried_from=99),
               dict(status="approved", tier="skip", price_cents=700, payment_status="paid"),
               dict(status="pending", tier="free", price_cents=700, payment_status="refunded")):
        _song_with(kw.pop("status"), youtube_key="k", **kw); s.expire_all()
        assert key() == 1, kw
    _song_with("approved", youtube_key="k", tier="skip", promoted_by="op"); s.expire_all()
    assert key() == 0                                                     # moved up by the hosts: still their free song
    c.post("/admin/shows/new", data={"name": "Next"}, headers=H)
    s.expire_all(); assert key() == 1                                     # a new show starts afresh
    s.close()


def test_never_promises_more_than_the_overall_limit_allows(c):
    limits(c, user_free_max="5", user_max="2")
    assert left(c) == 2
    send(c, "a", tier="skip")
    s = d.SessionLocal(); s.query(d.Submission).update({"payment_status": "paid"}); s.commit(); s.close()
    assert left(c) == 1


def test_free_only_shows_say_to_come_back(c, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_MODE", "off"); limits(c, user_free_max="1")
    send(c); r = send(c)
    assert r.status_code == 400 and "next show" in r.text and "Skip" not in r.text.split('role="alert"')[1].split("</p>")[0]


def test_a_song_arriving_during_an_upload_counts_and_the_file_is_not_kept(c, monkeypatch):
    limits(c, user_free_max="1")
    real = main.save_upload
    async def slow(audio, db):
        out = await real(audio, db)
        _song_with("pending", youtube_key="fan")
        return out
    monkeypatch.setattr(main, "save_upload", slow)
    before = set(os.listdir(config.UPLOAD_DIR))
    r = \
        guest().post("/submit", data=dict(name="F", youtube_username="fan", source_type="file", tier="free", agree="yes"),
                     files={"audio": ("a.mp3", MP3, "audio/mpeg")}, headers=H, follow_redirects=False)
    assert r.status_code == 400 and "already been used" in r.text
    assert set(os.listdir(config.UPLOAD_DIR)) == before


def test_the_setting_is_validated_audited_and_administrators_only(c, monkeypatch):
    s = d.SessionLocal(); monkeypatch.setattr(config, "USER_FREE_MAX", 4)
    assert queues.user_free_limit(s) == 4                                 # .env starting value
    assert "error=" in limits(c, user_free_max="abc").headers["location"]
    limits(c, user_free_max="3"); limits(c); s.expire_all()               # a form without the field leaves it alone
    assert queues.user_free_limit(s) == 3
    assert any("free per user 3" in (e.detail or "") for e in s.query(d.AuditEntry))
    assert 'name="user_free_max"' in c.get("/operator").text
    s.close()
