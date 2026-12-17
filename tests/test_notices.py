"""Send-back email notices, the per-YouTube-username limit, the free-queue order controls, and the moderator-row layout."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app.main import app, login_limiter, user_login_limiter, submit_limiter
from app import accounts, config, db as d, notify, queues

H = {"origin": "http://localhost:8000"}
PW = "correct horse battery"


@pytest.fixture()
def c(monkeypatch):
    login_limiter.hits.clear(); user_login_limiter.hits.clear(); submit_limiter.hits.clear()
    monkeypatch.setattr(config, "SUBMIT_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(config, "USER_SUBMISSION_MAX", 0)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal()
        s.query(d.Submission).delete(); s.query(d.Setting).delete(); s.commit(); s.close()
        assert c.post("/login", data={"username": "admin", "password": PW}, headers=H,
                      follow_redirects=False).status_code == 303
        yield c


def sub(c, **kw):
    data = dict(youtube_username="yt_tester", name="Ann", email="ann@example.com", title="T", artist="A",
                source_type="link", url="https://example.com/x", tier="free", agree="yes")
    data.update(kw)
    return c.post("/submit", data=data, headers=H, follow_redirects=False)


def latest():
    s = d.SessionLocal(); r = s.query(d.Submission).order_by(d.Submission.id.desc()).first(); s.close(); return r


# ------------------------------------------------------------------ send-back email
class FakeSMTP:
    sent, calls = [], []

    def __init__(self, host, port, timeout=None, context=None):
        FakeSMTP.calls.append(("connect", host, port))

    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): FakeSMTP.calls.append(("starttls", context is not None))
    def login(self, u, p): FakeSMTP.calls.append(("login", u))
    def send_message(self, m): FakeSMTP.sent.append(m)


@pytest.fixture()
def mail(monkeypatch):
    FakeSMTP.sent, FakeSMTP.calls = [], []
    monkeypatch.setattr(config, "SMTP_HOST", "mail.example.test")
    monkeypatch.setattr(config, "SMTP_FROM", "queue@example.test")
    monkeypatch.setattr(config, "SMTP_USER", "mailer")
    monkeypatch.setattr(config, "SMTP_PASSWORD", "pw")
    monkeypatch.setattr(config, "SMTP_SECURITY", "starttls")
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


def owned_song(c, email="owner@example.com", verified=1, name="mail_owner"):
    """A song submitted by a signed-in submitter account (made directly in the database: login is tested elsewhere)."""
    s = d.SessionLocal()
    u = s.query(d.User).filter_by(username=name).first()
    if not u:
        u = accounts.create_user(s, name, PW + "!", "submitter")
    u.email, u.email_verified = email, verified
    s.commit(); s.close()
    assert sub(c).status_code == 303
    s = d.SessionLocal(); row = s.query(d.Submission).order_by(d.Submission.id.desc()).first()
    row.user_id = s.query(d.User).filter_by(username=name).one().id
    s.commit(); sid = row.id; s.close()
    return sid


def test_send_back_emails_the_signed_in_owner_with_the_reason_and_a_link_to_my_songs(c, mail):
    sid = owned_song(c)
    r = c.post(f"/admin/{sid}/send-back", data={"reason": "Please add the artist name"}, headers=H, follow_redirects=False)
    assert r.status_code == 303
    assert len(mail.sent) == 1
    m = mail.sent[0]
    assert m["To"] == "owner@example.com" and "queue@example.test" in m["From"]
    body = m.get_content()
    assert "Please add the artist name" in body and f"{config.BASE_URL}/my" in body
    assert "/s/" not in body                                                          # no secret link in an email
    assert ("starttls", True) in mail.calls and ("login", "mailer") in mail.calls       # verified TLS, then login
    assert "changes needed" in m["Subject"]


def test_guests_and_unconfirmed_addresses_are_never_emailed_but_can_still_see_the_request(c, mail, monkeypatch):
    assert sub(c, email="guest@example.com").status_code == 303
    g = latest()
    assert c.post(f"/admin/{g.id}/send-back", data={"reason": "Fix the link"}, headers=H, follow_redirects=False).status_code == 303
    assert mail.sent == []                                                            # a guest has no account to notify
    assert "Fix the link" in c.get(f"/s/{g.edit_token}").text                         # still visible on their status page
    sid = owned_song(c, verified=0, name="unconfirmed")
    c.post(f"/admin/{sid}/send-back", data={"reason": "Nope"}, headers=H, follow_redirects=False)
    assert mail.sent == []
    sid2 = owned_song(c, name="mail_owner2", email="o2@example.com")
    monkeypatch.setattr(config, "SMTP_HOST", "")                                       # email switched off
    assert c.post(f"/admin/{sid2}/send-back", data={"reason": "Nope"}, headers=H, follow_redirects=False).status_code == 303
    assert mail.sent == []


def test_a_broken_mail_server_never_breaks_the_moderators_click(c, mail, monkeypatch):
    def boom(*a, **k): raise OSError("mail server down")
    monkeypatch.setattr(notify.smtplib, "SMTP", boom)
    sid = owned_song(c, name="boom_owner", email="b@example.com")
    r = c.post(f"/admin/{sid}/send-back", data={"reason": "Fix it"}, headers=H, follow_redirects=False)
    assert r.status_code == 303
    s2 = d.SessionLocal().get(d.Submission, sid)
    assert s2.status == "needs_edit"


def test_email_headers_cannot_be_injected():
    for bad in ("a@b.c\r\nBcc: evil@x.test", "a@b.c, d@e.f", "Ann <a@b.c>", "a@b", "", "a b@c.d", "<a@b.c>"):
        assert not notify.valid_address(bad), bad
    assert notify.valid_address("ann@example.com")
    m = notify.build_send_back("ann@example.com", "Show\r\nBcc: x@y.z", "Song\r\nBcc: x@y.z", "reason", "http://l/s/t")
    assert "\r" not in m["Subject"] and "\n" not in m["Subject"] and m["Bcc"] is None
    assert "\n" not in m["From"].replace("\r\n ", "")


def test_submit_page_offers_email_notices_only_when_email_works(c, mail, monkeypatch):
    g = TestClient(app, base_url="http://localhost:8000", client=("203.0.113.50", 50000))     # a guest, not the signed-in admin
    assert "emailed if the moderators" in g.get("/").text
    monkeypatch.setattr(config, "SMTP_HOST", "")
    assert "emailed if the moderators" not in g.get("/").text


# ------------------------------------------------------------------ per-username limit
def set_user_limit(c, n):
    return c.post("/admin/limits", data={"free_max": "", "max_queue": "", "user_max": str(n)}, headers=H, follow_redirects=False)


def test_username_limit_blocks_extra_songs_case_insensitively_and_names_the_limit(c):
    assert set_user_limit(c, 2).status_code == 303
    assert sub(c, youtube_username="@Fan_One").status_code == 303
    assert sub(c, youtube_username="fan_one").status_code == 303
    r = sub(c, youtube_username="FAN_ONE")
    assert r.status_code == 400 and "already have 2 songs" in r.text
    assert sub(c, youtube_username="someone_else").status_code == 303                 # others are unaffected
    s = d.SessionLocal(); n = s.query(d.Submission).filter_by(youtube_key="fan_one").count(); s.close()
    assert n == 2


def test_username_limit_off_by_default_and_zero_means_unlimited(c):
    for _ in range(4):
        assert sub(c, youtube_username="busy").status_code == 303
    set_user_limit(c, 1)
    assert sub(c, youtube_username="busy").status_code == 400
    set_user_limit(c, 0)
    assert sub(c, youtube_username="busy").status_code == 303


def test_rejected_and_removed_songs_free_the_slot(c):
    set_user_limit(c, 1)
    sub(c, youtube_username="once"); first = latest()
    assert sub(c, youtube_username="once").status_code == 400
    assert c.post(f"/admin/{first.id}/reject", data={"reason": "no"}, headers=H, follow_redirects=False).status_code == 303
    assert sub(c, youtube_username="once").status_code == 303
    second = latest()
    c.post(f"/admin/{second.id}/approve", headers=H); 
    assert sub(c, youtube_username="once").status_code == 400
    c.post(f"/operator/{second.id}/remove", headers=H, data={"reason": "left"}, follow_redirects=False) \
        if False else c.post(f"/admin/{second.id}/remove", data={"reason": "left"}, headers=H, follow_redirects=False)
    assert sub(c, youtube_username="once").status_code == 303


def test_username_limit_setting_validation_and_default(c, monkeypatch):
    s = d.SessionLocal()
    assert queues.user_limit(s) == 0
    monkeypatch.setattr(config, "USER_SUBMISSION_MAX", 3)
    assert queues.user_limit(s) == 3                                                  # .env starting value
    s.close()
    r = c.post("/admin/limits", data={"free_max": "", "max_queue": "", "user_max": "abc"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and "error=" in r.headers["location"]
    set_user_limit(c, 5)
    c.post("/admin/limits", data={"free_max": "7", "max_queue": "9"}, headers=H, follow_redirects=False)   # older form: untouched
    s = d.SessionLocal(); assert queues.user_limit(s) == 5; s.close()
    assert 'name="user_max"' in c.get("/operator").text and 'value="5"' in c.get("/operator").text


def test_username_limit_is_per_show(c):
    set_user_limit(c, 1)
    sub(c, youtube_username="monthly")
    assert sub(c, youtube_username="monthly").status_code == 400
    assert c.post("/admin/shows/new", data={"name": "Next show"}, headers=H, follow_redirects=False).status_code == 303
    assert sub(c, youtube_username="monthly").status_code == 303


# ------------------------------------------------------------------ order controls on the moderator console
def login_as(user, ip="192.168.1.20"):
    cl = TestClient(app, base_url="http://localhost:8000", client=(ip, 51000))
    r = cl.post("/login", data={"username": user, "password": PW + "!"}, headers=H, follow_redirects=False)
    assert r.status_code == 303, r.text[:200]
    return cl


@pytest.fixture()
def roles(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_ALLOWED_NETS", ["192.168.1.0/24"])
    s = d.SessionLocal()
    for name, role in (("ordmod", "moderator"), ("ordop", "operator")):
        if not s.query(d.User).filter_by(username=name).first():
            accounts.create_user(s, name, PW + "!", role)
    s.close()


def test_free_queue_order_controls_live_on_the_moderator_console(c, roles):
    m = login_as("ordmod")
    page = m.get("/admin").text
    assert "Free queue: switch to randomize" in page and "Reshuffle free queue" in page and 'id="order"' in page
    assert 'action="/admin/order"' in page
    r = m.post("/admin/order", data={"action": "order_random"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin#order"
    s = d.SessionLocal(); assert queues.show_state(s)["free_order"] == "random"; s.close()
    assert "Free queue: switch to first-come" in m.get("/admin").text
    assert m.post("/admin/shuffle", headers=H, follow_redirects=False).headers["location"] == "/admin#order"
    assert "✓ Free queue reshuffled" in m.get("/admin").text
    assert m.post("/admin/order", data={"action": "order_fifo"}, headers=H, follow_redirects=False).status_code == 303
    assert m.post("/admin/order", data={"action": "end"}, headers=H).status_code == 400   # only the order, nothing else
    assert m.post("/admin/settings", data={"action": "close"}, headers=H).status_code == 403   # still not a queue operator


def test_the_operator_console_no_longer_carries_the_order_controls(c, roles):
    o = login_as("ordop")
    page = o.get("/operator").text
    assert "switch to randomize" not in page and "Reshuffle free queue" not in page
    assert o.post("/admin/order", data={"action": "order_random"}, headers=H, follow_redirects=False).headers["location"] == "/operator#controls"
    assert "Free order: random" in o.get("/operator").text                              # state is still shown
    assert c.post("/admin/order", data={"action": "order_fifo"}, headers=H, follow_redirects=False).headers["location"] == "/admin#order"


def test_order_routes_need_a_login_and_a_matching_origin(c, roles):
    anon = TestClient(app, base_url="http://localhost:8000", client=("203.0.113.9", 51000))
    assert anon.post("/admin/order", data={"action": "order_random"}, headers=H, follow_redirects=False).status_code in (303, 401, 403)
    s = d.SessionLocal(); assert queues.show_state(s)["free_order"] != "random"; s.close()
    m = login_as("ordmod")
    assert m.post("/admin/order", data={"action": "order_random"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert m.post("/admin/shuffle", headers={"origin": "https://evil.example"}).status_code == 403


# ------------------------------------------------------------------ moderator row layout
def test_moderator_row_buttons_wrap_instead_of_overhanging_the_card():
    css = open(os.path.join(os.path.dirname(__file__), "..", "app", "static", "style.css"), encoding="utf-8").read()
    assert ".actions form{display:flex;flex-wrap:wrap;" in css
    assert ".actions input[name=reason]{min-width:0;flex:1 1 100%" in css
