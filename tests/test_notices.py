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
    guest_client = TestClient(app, base_url="http://localhost:8000", client=("198.51.100.91", 50000))   # `c` is signed in, so its songs are owned
    assert sub(guest_client, email="guest@example.com").status_code == 303
    g = latest()
    # a guest has no account to reach, so a guest song can't be sent back at all (and nothing is emailed)
    assert c.post(f"/admin/{g.id}/send-back", data={"reason": "Fix the link"}, headers=H, follow_redirects=False).status_code == 409
    assert mail.sent == [] and d.SessionLocal().get(d.Submission, g.id).status == "pending"
    assert f"/admin/{g.id}/send-back" not in c.get("/admin").text and "Guest submission (no account)" in c.get("/admin").text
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
    assert "get an email when that happens" in g.get("/").text
    monkeypatch.setattr(config, "SMTP_HOST", "")
    assert "get an email when that happens" not in g.get("/").text


# ------------------------------------------------------------------ per-username limit
def set_user_limit(c, n):
    return c.post("/admin/limits", data={"free_max": "", "max_queue": "", "user_max": str(n)}, headers=H, follow_redirects=False)


def test_username_limit_blocks_extra_songs_case_insensitively_and_names_the_limit(c):
    assert set_user_limit(c, 2).status_code == 303
    g = TestClient(app, base_url="http://localhost:8000", client=("198.51.100.90", 50000))    # a guest (the admin would be counted by account)
    assert sub(g, youtube_username="@Fan_One").status_code == 303
    assert sub(g, youtube_username="fan_one").status_code == 303
    r = sub(g, youtube_username="FAN_ONE")
    assert r.status_code == 400 and "already have 2 songs" in r.text
    assert sub(g, youtube_username="someone_else").status_code == 303                 # others are unaffected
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


# ------------------------------------------------------------------ cache-busting asset links
def test_css_and_js_links_carry_a_content_hash_so_deploys_are_picked_up(c, tmp_path, monkeypatch):
    import hashlib, re
    from app import main
    page = c.get("/").text
    m = re.search(r'href="(/static/style\.css\?v=([0-9a-f]{10}))"', page)
    assert m, page[:400]
    css = open(os.path.join(os.path.dirname(__file__), "..", "app", "static", "style.css"), "rb").read()
    assert m.group(2) == hashlib.sha1(css).hexdigest()[:10]                              # the hash is of the file's content
    assert c.get(m.group(1)).status_code == 200                                         # and the versioned URL is served
    assert "/static/" in c.get("/admin").text and "?v=" in c.get("/admin").text
    for name in ("admin.js", "operator.js", "overlay.js", "player.css"):
        assert re.fullmatch(r"/static/" + re.escape(name) + r"\?v=[0-9a-f]{10}", main.asset(name)), name
    # a changed file gets a new URL (browsers and Cloudflare would otherwise keep the old copy for hours)
    monkeypatch.setattr(main, "BASE", tmp_path); (tmp_path / "static").mkdir()
    (tmp_path / "static" / "x.css").write_text("a{}"); main._asset_versions.pop("x.css", None)
    first = main.asset("x.css")
    (tmp_path / "static" / "x.css").write_text("a{color:red}"); main._asset_versions.pop("x.css", None)
    assert main.asset("x.css") != first
    assert main.asset("missing.css").endswith("?v=0")                                    # never an error
    main._asset_versions.pop("x.css", None); main._asset_versions.pop("missing.css", None)


# ------------------------------------------------------------------ per-person limit: admins set it, operators see it
def test_only_administrators_change_the_per_person_limit_and_operators_can_see_it(c, roles):
    set_user_limit(c, 3)
    admin_page = c.get("/operator").text
    assert 'name="user_max"' in admin_page and 'value="3"' in admin_page
    o = login_as("ordop")
    page = o.get("/operator").text
    assert "Songs per person: 3" in page and "set by an administrator" in page
    assert 'name="user_max"' not in page                                              # visible, but no way to edit it
    r = o.post("/admin/limits", data={"free_max": "", "max_queue": "", "user_max": "99"}, headers=H, follow_redirects=False)
    assert r.status_code == 403
    s = d.SessionLocal(); assert queues.user_limit(s) == 3; s.close()
    r = o.post("/admin/limits", data={"free_max": "", "max_queue": "", "user_free_max": "99"}, headers=H, follow_redirects=False)
    assert r.status_code == 403 and "Free songs per person: no limit" in page and 'name="user_free_max"' not in page
    # the operator can still set the queue-length limits (no per-person field in their form)
    r = o.post("/admin/limits", data={"free_max": "7", "max_queue": "9"}, headers=H, follow_redirects=False)
    assert r.status_code == 303
    s = d.SessionLocal(); assert queues.limits(s) == (7, 9) and queues.user_limit(s) == 3; s.close()
    set_user_limit(c, 0)
    assert "Songs per person: no limit" in o.get("/operator").text


def test_a_signed_in_submitter_is_counted_by_account_not_by_the_youtube_name_they_type(c):
    s = d.SessionLocal(); accounts.create_user(s, "acct_cap", PW + "!", "submitter"); s.close()
    set_user_limit(c, 2)
    a = login_as("acct_cap", ip="203.0.113.77")
    assert sub(a, youtube_username="name_one").status_code == 303
    assert sub(a, youtube_username="name_two").status_code == 303
    r = sub(a, youtube_username="name_three")
    assert r.status_code == 400 and "already have 2 songs" in r.text                  # a new YouTube name doesn't help
    g = TestClient(app, base_url="http://localhost:8000", client=("198.51.100.77", 50000))
    assert sub(g, youtube_username="name_one").status_code == 303                     # a guest using a name is counted by name:
    assert sub(g, youtube_username="name_one").status_code == 400                     # the account's own song + this guest's = 2
    assert sub(g, youtube_username="unrelated_name").status_code == 303


def test_guests_are_still_counted_by_youtube_username(c):
    set_user_limit(c, 1)
    g = TestClient(app, base_url="http://localhost:8000", client=("198.51.100.78", 50000))
    assert sub(g, youtube_username="Guest_One").status_code == 303
    assert sub(g, youtube_username="guest_one").status_code == 400


# ------------------------------------------------------------------ administrator's "send a test email"
import smtplib, socket, ssl
from urllib.parse import unquote
from app.main import test_email_limiter


def _test_mail(c, to="me@example.com"):
    return c.post("/admin/users/test-email", data={"to": to}, headers=H, follow_redirects=False)


@pytest.fixture(autouse=True)
def _reset_test_email_limiter():
    test_email_limiter.hits.clear()


def test_the_test_email_goes_to_the_address_typed_and_says_so(c, mail):
    r = _test_mail(c)
    assert r.status_code == 303 and r.headers["location"].startswith("/admin/users?msg=")
    assert len(mail.sent) == 1 and mail.sent[0]["To"] == "me@example.com"
    assert "test email" in mail.sent[0]["Subject"].lower() and "http" not in mail.sent[0].get_content()      # fixed text, no links
    assert "accepted the test message" in c.get(r.headers["location"]).text
    assert ("login", "mailer") in mail.calls and ("starttls", True) in mail.calls


def test_the_sender_may_be_a_bare_address_or_a_name_and_address(monkeypatch, mail):
    for value in ("queue@example.test", "Show Queue <queue@example.test>", ' "Show, Queue" <queue@example.test> '):
        monkeypatch.setattr(config, "SMTP_FROM", value)
        assert notify.from_address() == "queue@example.test" and notify.enabled()
        assert notify.build_test("a@example.com", "Angelwreck Music", "adm")["From"].endswith("<queue@example.test>")
        assert str(notify.build_test("a@example.com", "Angelwreck Music", "adm")["From"]).count("<") == 1     # one well-formed address
    monkeypatch.setattr(config, "SMTP_FROM", "not an address")
    monkeypatch.setattr(config, "SMTP_USER", "")
    assert notify.from_address() == "" and not notify.enabled()
    monkeypatch.setattr(config, "SMTP_USER", "login@example.com")                                         # falls back to the login
    assert notify.from_address() == "login@example.com" and notify.enabled()


def test_the_test_email_says_why_when_email_is_off_or_the_address_is_bad(c, monkeypatch):
    monkeypatch.setattr(config, "SMTP_HOST", "")
    assert "Email is off" in unquote(_test_mail(c).headers["location"])
    monkeypatch.setattr(config, "SMTP_HOST", "mail.example.test"); monkeypatch.setattr(config, "SMTP_FROM", ""); monkeypatch.setattr(config, "SMTP_USER", "")
    assert "SMTP_FROM" in unquote(_test_mail(c).headers["location"])
    monkeypatch.setattr(config, "SMTP_FROM", "queue@example.test")
    test_email_limiter.hits.clear()                                                                       # (six calls would trip the limit)
    for bad in ("nope", "a@b", "x@example.com, y@example.com", "x@example.com\nBcc: z@example.com"):
        r = _test_mail(c, bad)
        assert r.headers["location"].startswith("/admin/users?error=") and "valid email" in unquote(r.headers["location"]), bad


@pytest.mark.parametrize("exc,words", [
    (smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"), "app password"),
    (smtplib.SMTPSenderRefused(553, b"no", "x@y.z"), "From address"),
    (smtplib.SMTPRecipientsRefused({"a@b.c": (550, b"no")}), "recipient"),
    (ssl.SSLError("bad cert"), "SMTP_SECURITY"),
    (socket.gaierror("nodename nor servname"), "SMTP_HOST"),
    (TimeoutError("timed out"), "didn't answer"),
    (ConnectionRefusedError(), "SMTP_PORT"),
    (smtplib.SMTPServerDisconnected("gone"), "hung up"),
    (smtplib.SMTPResponseException(451, b"try later"), "451"),
    (ValueError("weird"), "ValueError"),
])
def test_a_failed_test_email_explains_the_problem_without_leaking_secrets(c, mail, monkeypatch, exc, words):
    monkeypatch.setattr(config, "SMTP_PASSWORD", "s3cret-app-pass")

    class Boom(FakeSMTP):
        def login(self, u, p): raise exc
        def send_message(self, m): raise exc
    monkeypatch.setattr(notify.smtplib, "SMTP", Boom)
    r = _test_mail(c)
    text = unquote(r.headers["location"])
    assert r.status_code == 303 and r.headers["location"].startswith("/admin/users?error=") and words in text
    assert "s3cret-app-pass" not in text and "Username and Password not accepted" not in text           # nothing the server said is echoed


def test_only_administrators_can_send_test_emails_and_it_is_rate_limited(c, mail):
    assert _test_mail(c).status_code == 303
    anon = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50001))
    assert anon.post("/admin/users/test-email", data={"to": "x@example.com"}, headers=H, follow_redirects=False).status_code in (303, 401, 403)
    assert len(mail.sent) == 1                                                                           # the stranger's request sent nothing
    assert c.post("/admin/users/test-email", data={"to": "x@example.com"}, follow_redirects=False).status_code == 403   # CSRF check
    for _ in range(4):
        assert _test_mail(c).status_code == 303
    assert _test_mail(c).status_code == 429 and len(mail.sent) == 5                                      # five an hour, then stop


def test_the_users_page_shows_the_email_status_and_the_button(c, mail, monkeypatch):
    html = c.get("/admin/users").text
    assert "Email is <strong>on</strong>" in html and "queue@example.test" in html and "mail.example.test:587" in html
    assert 'action="/admin/users/test-email"' in html and "pw" not in html.split("Email is")[1].split("</section>")[0].replace("pw=", "")
    monkeypatch.setattr(config, "SMTP_HOST", "")
    assert "Email is <strong>off</strong>" in c.get("/admin/users").text


def test_the_moderator_is_told_whether_an_email_goes_out_when_sending_back(c, mail, monkeypatch):
    emailed = owned_song(c)
    r = c.post(f"/admin/{emailed}/send-back", data={"reason": "Fix it"}, headers=H, follow_redirects=False)
    assert r.headers["location"].startswith("/admin?ok=") and "is being emailed" in unquote(r.headers["location"])
    assert "is being emailed" in c.get(r.headers["location"]).text and len(mail.sent) == 1

    silent = owned_song(c, email="", verified=0, name="no_email_owner")                  # a signed-in account with no confirmed address
    r = c.post(f"/admin/{silent}/send-back", data={"reason": "Fix it"}, headers=H, follow_redirects=False)
    assert "no confirmed email address" in unquote(r.headers["location"]) and "My songs" in unquote(r.headers["location"])
    assert len(mail.sent) == 1                                                            # nothing more was sent

    monkeypatch.setattr(config, "SMTP_HOST", "")
    third = owned_song(c, name="third_owner")
    r = c.post(f"/admin/{third}/send-back", data={"reason": "Fix it"}, headers=H, follow_redirects=False)
    assert "Email isn't set up" in unquote(r.headers["location"])
