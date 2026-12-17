"""Submitter accounts: self-registration, email confirmation, My songs, owned submissions, and the hard wall between
submitters and every staff page."""
import os, re, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app import accounts, config, db as d, logmask, notify
from app import main
from app.main import app

H = {"origin": "http://localhost:8000"}
PW = "correct horse battery"
SPW = "a long submitter passphrase"
PUBLIC = "203.0.113.9"
CF = {"cf-connecting-ip": PUBLIC, "cf-ray": "abc-LHR"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for lim in (main.login_limiter, main.user_login_limiter, main.submit_limiter, main.register_ip_limiter,
                main.register_all_limiter, main.verify_limiter, main.email_limiter):
        lim.hits.clear()
    monkeypatch.setattr(config, "SUBMIT_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", True)
    monkeypatch.setattr(config, "SMTP_HOST", "")
    with TestClient(app, base_url="http://localhost:8000"):
        s = d.SessionLocal()
        s.query(d.Submission).delete(); s.query(d.Setting).delete()
        s.query(d.User).filter(d.User.username != "admin").delete()
        s.query(d.User).filter_by(username="admin").update({"active": 1, "role": "administrator"})
        s.commit(); s.close()
    yield


def guest(ip=PUBLIC):
    return TestClient(app, base_url="http://localhost:8000", client=(ip, 52000))


def admin_client():
    c = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
    assert c.post("/login", data={"username": "admin", "password": PW}, headers=H, follow_redirects=False).status_code == 303
    return c


def register(c, name="fan_one", email="fan@example.com", pw=SPW, **extra):
    data = dict(username=name, email=email, password=pw, confirm_password=pw)
    data.update(extra)
    return c.post("/register", data=data, headers=H, follow_redirects=False)


def sub(c, **kw):
    data = dict(youtube_username="yt_fan", name="Fan", email="", title="Song", artist="A", source_type="link",
                url="https://example.com/x", tier="free", agree="yes")
    data.update(kw)
    return c.post("/submit", data=data, headers=H, follow_redirects=False)


def user(name):
    s = d.SessionLocal(); u = s.query(d.User).filter_by(username=name).first(); s.close(); return u


def latest():
    s = d.SessionLocal(); r = s.query(d.Submission).order_by(d.Submission.id.desc()).first(); s.close(); return r


# ----------------------------------------------------------------- mail capture
class FakeSMTP:
    sent = []

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, u, p): pass
    def send_message(self, m): FakeSMTP.sent.append(m)


@pytest.fixture()
def mail(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(config, "SMTP_HOST", "mail.example.test")
    monkeypatch.setattr(config, "SMTP_FROM", "queue@example.test")
    monkeypatch.setattr(config, "SMTP_USER", "")
    monkeypatch.setattr(config, "SMTP_SECURITY", "starttls")
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


def verify_link(msg):
    m = re.search(r"http://localhost:8000(/verify/\S+)", msg.get_content())
    assert m, msg.get_content()
    return m.group(1)


# ----------------------------------------------------------------- registration
def test_anyone_can_register_and_is_signed_in_as_a_submitter():
    c = guest()
    assert "Create an account" in c.get("/register").text and 'href="/register"' in c.get("/login").text
    r = register(c)
    assert r.status_code == 303 and r.headers["location"] == "/my?note=welcome"
    u = user("fan_one")
    assert u.role == "submitter" and u.email == "fan@example.com" and u.email_verified == 0 and u.active == 1
    assert c.get("/home", follow_redirects=False).headers["location"] == "/my"
    page = c.get("/my?note=welcome").text
    assert "Your account is ready" in page and "fan@example.com" in page and 'href="/my"' in c.get("/").text


def test_the_role_can_never_be_chosen_by_the_registrant():
    c = guest()
    assert register(c, "sneaky", role="administrator", is_admin="1").status_code == 303
    assert user("sneaky").role == "submitter"
    assert c.get("/admin", follow_redirects=False).status_code == 403


def test_registration_rejects_bad_input_and_changes_nothing():
    c = guest()
    register(c, "taken_name")
    for kw, text in (
            (dict(name="taken_name", email="x@example.com"), "taken"),
            (dict(name="shortpw", pw="short"), "at least"),
            (dict(name="mismatch", confirm_password="different pass phrase"), "match"),
            (dict(name="bademail", email="not an email"), "valid email"),
            (dict(name="a@b", email="x@example.com"), "Usernames are"),
            (dict(name="longpassword1", pw="longpassword1"), "same as your username")):
        kw = dict(kw); name = kw.pop("name")
        r = register(guest(), name, **kw)
        assert r.status_code == 400 and text in r.text, (name, r.text[:300])
        if name != "taken_name":
            assert user(name) is None, name


def test_the_hidden_field_only_bots_fill_creates_nothing():
    r = register(guest(), "botty", website="http://spam.example")
    assert r.status_code == 303 and r.headers["location"] == "/" and user("botty") is None


def test_registration_can_be_closed(monkeypatch):
    monkeypatch.setattr(config, "ALLOW_REGISTRATION", False)
    c = guest()
    assert "Sign-up is closed" in c.get("/register").text
    assert register(c, "latecomer").status_code == 403 and user("latecomer") is None
    assert 'href="/register"' not in c.get("/").text


def test_registration_is_rate_limited_per_address():
    c = guest()
    codes = [register(c, f"rl_user_{i}").status_code for i in range(12)]
    assert codes[:10] == [303] * 10 and codes[10] == 429
    assert user("rl_user_11") is None


def test_submitters_can_sign_in_over_cloudflare_and_log_in_again():
    register(guest(), "cf_fan")
    c = guest()
    r = c.post("/login", data={"username": "cf_fan", "password": SPW}, headers={**H, **CF}, follow_redirects=False)
    assert r.status_code == 303 and c.get("/home", headers=CF, follow_redirects=False).headers["location"] == "/my"
    assert c.get("/my", headers=CF).status_code == 200
    log = admin_client().get("/admin/logins").text
    assert "cf_fan" in log


# ----------------------------------------------------------------- the wall around staff pages
def test_a_submitter_cannot_reach_any_staff_page_or_action():
    c = guest(); register(c, "wall_test")
    tried, offenders = 0, []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not (path.startswith("/admin") or path.startswith("/operator")) or path in ("/admin/login", "/admin/logout"):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            url = re.sub(r"\{[^}]+\}", "1", path)
            if "export." in url:
                url = url.replace("1", "csv")
            r = c.get(url, follow_redirects=False) if method == "GET" else c.request(method, url, data={}, headers=H, follow_redirects=False)
            tried += 1
            if r.status_code != 403:
                offenders.append((method, path, r.status_code))
    assert tried > 40 and offenders == [], offenders


def test_a_submitter_cannot_kill_video_or_use_the_deck_or_overlay_controls():
    c = guest(); register(c, "no_kill")
    assert c.post("/admin/shield/kill", headers=H, follow_redirects=False).status_code == 403
    assert c.get("/admin/shield").status_code == 403
    for path in ("/deck/next", "/deck/previous", "/deck/kill"):
        assert c.post(path, headers=H).status_code in (401, 403, 404)     # 404 = deck not enabled here


def test_the_staff_only_actions_still_work_for_staff():
    a = admin_client()
    assert a.post("/admin/shield/kill", headers=H, follow_redirects=False).status_code == 303
    assert a.get("/admin/shield").status_code == 200


# ----------------------------------------------------------------- owned submissions
def test_submitting_while_signed_in_attaches_the_account_and_prefills_the_form():
    c = guest(); register(c, "owner1", email="owner1@example.com")
    page = c.get("/").text
    assert "Signed in as" in page and "owner1" in page and 'value="owner1@example.com"' in page
    assert sub(c, youtube_username="OwnerYT").status_code == 303
    s = latest(); assert s.user_id == user("owner1").id
    again = c.get("/").text
    assert 'value="OwnerYT"' in again and 'value="Fan"' in again               # remembers who they said they were
    assert sub(guest("198.51.100.7")).status_code == 303 and latest().user_id == 0    # guests stay anonymous


def test_my_songs_lists_only_my_songs_and_lets_me_edit_them():
    a, b = guest(), guest("198.51.100.20")
    register(a, "mine_a"); register(b, "mine_b")
    sub(a, title="Alpha Song"); alpha = latest()
    sub(b, title="Bravo Song")
    mine = a.get("/my").text
    assert "Alpha Song" in mine and "Bravo Song" not in mine
    assert f"/s/{alpha.edit_token}/edit" in mine and "Awaiting moderation" in mine
    assert "Bravo Song" in b.get("/my").text
    assert a.get(f"/s/{alpha.edit_token}/edit").status_code == 200
    r = a.post(f"/s/{alpha.edit_token}/edit", headers=H, follow_redirects=False,
               data=dict(name="Fan", email="", youtube_username="yt_fan", title="Alpha Song v2", artist="A",
                         source_type="link", url="https://example.com/y", agree="yes", terms_version="", note=""))
    assert r.status_code in (303, 400)
    assert guest().get("/my", follow_redirects=False).headers["location"] == "/login"    # needs a login


def test_a_sent_back_song_shows_the_request_on_my_songs():
    c = guest(); register(c, "sentback1"); sub(c, title="Fix Me"); s = latest()
    a = admin_client()
    assert a.post(f"/admin/{s.id}/send-back", data={"reason": "Please use the official link"}, headers=H,
                  follow_redirects=False).status_code == 303
    page = c.get("/my").text
    assert "Changes requested" in page and "Please use the official link" in page and "Fix and resubmit" in page


# ----------------------------------------------------------------- email: confirm first, notices only to signed-in owners
def test_registering_sends_a_confirmation_link_and_it_works_once(mail):
    c = guest(); register(c, "confirm_me", email="confirm@example.com")
    assert len(mail.sent) == 1 and mail.sent[0]["To"] == "confirm@example.com"
    link = verify_link(mail.sent[0])
    token = link.rsplit("/", 1)[1]
    u = user("confirm_me"); assert u.email_verified == 0 and token not in (u.email_token_hash or "") and len(u.email_token_hash) == 64
    r = guest("198.51.100.30").get(link)                  # opened from the inbox: no login needed
    assert r.status_code == 200 and "Email confirmed" in r.text
    assert user("confirm_me").email_verified == 1 and user("confirm_me").email_token_hash == ""
    assert guest("198.51.100.30").get(link).status_code == 400                 # one use only
    assert "confirmed" in c.get("/my").text


def test_a_wrong_or_expired_confirmation_link_does_nothing(mail):
    register(guest(), "late_one")
    link = verify_link(mail.sent[0])
    from datetime import timedelta
    s = d.SessionLocal()
    u = s.query(d.User).filter_by(username="late_one").one()
    u.email_token_at = d.utcnow() - timedelta(days=accounts.EMAIL_TOKEN_DAYS, minutes=1); s.commit(); s.close()
    assert guest().get(link).status_code == 400 and user("late_one").email_verified == 0
    assert guest().get("/verify/not-a-real-token").status_code == 400
    assert guest().get("/verify/" + "x" * 500).status_code == 400


def test_send_back_emails_only_a_signed_in_owner_with_a_confirmed_address(mail):
    c = guest(); register(c, "owner_ok", email="ok@example.com")
    verify_link_ = verify_link(mail.sent[0]); guest().get(verify_link_)
    mail.sent.clear()
    sub(c, title="Notice Me"); s = latest()
    a = admin_client()
    a.post(f"/admin/{s.id}/send-back", data={"reason": "Add the artist name"}, headers=H, follow_redirects=False)
    assert len(mail.sent) == 1 and mail.sent[0]["To"] == "ok@example.com"
    body = mail.sent[0].get_content()
    assert "Add the artist name" in body and "http://localhost:8000/my" in body and s.edit_token not in body   # no secret in the mail

    # not confirmed -> nothing; a guest who typed an email -> nothing
    mail.sent.clear()
    u = guest(); register(u, "unconfirmed", email="un@example.com"); mail.sent.clear()
    sub(u, title="Unconfirmed"); s2 = latest()
    a.post(f"/admin/{s2.id}/send-back", data={"reason": "x"}, headers=H, follow_redirects=False)
    g = guest("198.51.100.44"); sub(g, email="guest@example.com", title="Guest Song"); s3 = latest()
    assert a.post(f"/admin/{s3.id}/send-back", data={"reason": "y"}, headers=H, follow_redirects=False).status_code == 409
    assert mail.sent == []                                                                # a guest song can't be sent back at all


def test_a_disabled_account_gets_no_mail(mail):
    c = guest(); register(c, "gone_user"); guest().get(verify_link(mail.sent[0])); mail.sent.clear()
    sub(c); s = latest()
    st = d.SessionLocal(); st.query(d.User).filter_by(username="gone_user").update({"active": 0}); st.commit(); st.close()
    admin_client().post(f"/admin/{s.id}/send-back", data={"reason": "z"}, headers=H, follow_redirects=False)
    assert mail.sent == []


def test_changing_email_needs_reconfirmation_and_is_limited(mail):
    c = guest(); register(c, "mover", email="old@example.com"); guest().get(verify_link(mail.sent[0])); mail.sent.clear()
    assert c.post("/my/email", data={"email": "nope"}, headers=H, follow_redirects=False).headers["location"] == "/my?note=bademail"
    assert c.post("/my/email", data={"email": "new@example.com"}, headers=H, follow_redirects=False).status_code == 303
    u = user("mover"); assert u.email == "new@example.com" and u.email_verified == 0
    assert len(mail.sent) == 1 and mail.sent[0]["To"] == "new@example.com"
    # asking again straight away is refused, so the form can't be used to mail someone repeatedly
    assert c.post("/my/verify-email", headers=H, follow_redirects=False).headers["location"] == "/my?note=toosoon"
    assert len(mail.sent) == 1
    for _ in range(4):
        c.post("/my/email", data={"email": "new@example.com"}, headers=H, follow_redirects=False)
    assert len(mail.sent) <= 3


def test_without_email_set_up_nothing_is_sent_and_the_page_says_so():
    c = guest(); register(c, "no_mail")
    page = c.get("/my").text
    assert "Email isn't set up" in page
    assert c.post("/my/verify-email", headers=H, follow_redirects=False).headers["location"] == "/my?note=noemail"


def test_confirmation_links_are_masked_in_the_access_log():
    assert logmask.mask('GET /verify/SECRET-TOKEN-123 HTTP/1.1" 200') == 'GET /verify/*** HTTP/1.1" 200'


# ----------------------------------------------------------------- admin page and layout
def test_the_users_page_lists_submitters_separately_and_can_make_one():
    register(guest(), "listed_one")
    a = admin_client()
    page = a.get("/admin/users").text
    assert "Submitter accounts (1)" in page and "listed_one" in page and "<th>Submitter</th>" in page
    assert '<option value="submitter"' in page
    assert a.post("/admin/users/create", data={"username": "made_by_admin", "password": PW + "!", "role": "submitter"},
                  headers=H, follow_redirects=False).status_code == 303
    assert user("made_by_admin").role == "submitter"


def test_a_submitter_can_change_their_own_password_but_cannot_see_staff_links():
    c = guest(); register(c, "pw_user")
    assert "Back to My songs" in c.get("/account/password").text
    r = c.post("/account/password", headers=H, follow_redirects=False,
               data=dict(current_password=SPW, new_password="another long passphrase", confirm_password="another long passphrase"))
    assert r.status_code == 303
    assert "ChaosControl" not in c.get("/").text


def test_send_back_text_field_sits_below_the_buttons():
    c = guest(); register(c, "layout_user"); sub(c, title="Layout Song"); s = latest()
    html = admin_client().get("/admin").text
    row = html[html.index("Layout Song"):]
    assert row.index(f"/admin/{s.id}/send-back") < row.index('name="reason"')
    assert row.index(f"/admin/{s.id}/reject") < row.index('name="reason"')


def test_unapproved_songs_have_no_separate_add_warning_button():
    c = guest(); sub(c, title="Warn Me"); s = latest()
    a = admin_client()
    html = a.get("/admin").text
    row = html[html.index("Warn Me"):html.index("Warn Me") + 6000]
    assert "Approve with warning" in row and "⚠ Add warning" not in row           # approving with a warning covers it
    assert a.post(f"/admin/{s.id}/approve", data={"warn": "1", "warning_note": "strobe at 1:00"}, headers=H,
                  follow_redirects=False).status_code == 303
    html = a.get("/admin").text
    row = html[html.index("Warn Me"):html.index("Warn Me") + 6000]
    assert "Update note" in row and "Clear warning" in row                           # once in the queue it can be changed
    s2 = guest("198.51.100.60"); sub(s2, title="Plain Song"); p = latest()
    a.post(f"/admin/{p.id}/approve", headers=H, follow_redirects=False)
    html = a.get("/admin").text
    assert "⚠ Add warning" in html[html.index("Plain Song"):html.index("Plain Song") + 6000]


# ------------------------------------------------ administrators can see and change any user's email address

def _upd(a, uid, action, value=""):
    return a.post(f"/admin/users/{uid}/update", data={"action": action, "value": value}, headers=H, follow_redirects=False)


def _fresh_user(name="eric_t", role="administrator", email="", verified=0):
    s = d.SessionLocal()
    u = accounts.create_user(s, name, PW + "!", role)
    u.email, u.email_verified = email, verified
    s.commit(); uid = u.id; s.close()
    return uid


def test_the_users_page_shows_each_users_email_and_whether_it_is_confirmed():
    _fresh_user("has_none"); _fresh_user("unconf", email="u@example.com"); _fresh_user("conf", email="c@example.com", verified=1)
    _fresh_user("a_submitter", role="submitter", email="s@example.com", verified=1)         # the submitters table appears once there is one
    page = admin_client().get("/admin/users").text
    assert "<th>Email</th>" in page and page.count("<th>Email</th>") == 2
    assert 'value="u@example.com"' in page and 'value="c@example.com"' in page
    assert "no address: no emails are sent to this user" in page and "not confirmed yet" in page and "✓ confirmed" in page


def test_an_administrator_can_set_change_and_clear_a_users_email_and_it_must_be_confirmed_again():
    uid = _fresh_user("mail_target", email="old@example.com", verified=1)
    a = admin_client()
    assert _upd(a, uid, "email", "new@example.com").status_code == 303
    u = user("mail_target"); assert u.email == "new@example.com" and not u.email_verified      # a new address starts unconfirmed
    assert _upd(a, uid, "email", "").status_code == 303 and user("mail_target").email == ""     # blank clears it
    for bad in ("nope", "a@b", "x@example.com, y@example.com", "x@example.com\nBcc: z@example.com"):
        r = _upd(a, uid, "email", bad)
        assert "/admin/users?error=" in r.headers["location"] and user("mail_target").email == "", bad


def test_an_administrator_can_mark_an_address_confirmed_or_send_a_confirmation_link(mail, monkeypatch):
    uid = _fresh_user("mail_target2", email="t2@example.com")
    a = admin_client()
    r = _upd(a, uid, "email_send")
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert len(mail.sent) == 1 and mail.sent[0]["To"] == "t2@example.com" and "/verify/" in mail.sent[0].get_content()
    link = verify_link(mail.sent[0])
    assert guest().get(link, follow_redirects=False).status_code in (200, 303) and user("mail_target2").email_verified   # the link works
    assert "no unconfirmed" in _upd(a, uid, "email_send").headers["location"].replace("%20", " ")              # nothing to confirm now
    uid2 = _fresh_user("mail_target3", email="t3@example.com")
    assert _upd(a, uid2, "email_confirm").status_code == 303 and user("mail_target3").email_verified            # the administrator vouches
    uid3 = _fresh_user("mail_target4")
    assert "no email address" in _upd(a, uid3, "email_confirm").headers["location"].replace("%20", " ")
    monkeypatch.setattr(config, "SMTP_HOST", "")
    uid4 = _fresh_user("mail_target5", email="t5@example.com")
    assert "isn" in _upd(a, uid4, "email_send").headers["location"] and len(mail.sent) == 1                    # email off: refused, nothing sent


def test_only_administrators_can_change_emails_and_the_audit_trail_never_holds_the_address():
    uid = _fresh_user("mail_target6", email="six@example.com", verified=1)
    reg = guest(); register(reg, "plain_fan"); 
    assert _upd(reg, uid, "email", "evil@example.com").status_code in (303, 401, 403) and user("mail_target6").email == "six@example.com"
    a = admin_client()
    assert a.post(f"/admin/users/{uid}/update", data={"action": "email", "value": "x@example.com"}, follow_redirects=False).status_code == 403   # CSRF
    _upd(a, uid, "email", "private.address@example.com")
    s = d.SessionLocal()
    trail = " ".join(f"{r.detail}" for r in s.query(d.AuditEntry).all()) if hasattr(d, "AuditEntry") else a.get("/admin/audit").text
    s.close()
    assert "private.address@example.com" not in trail and "private.address@example.com" not in a.get("/admin/audit").text
    assert "email changed" in a.get("/admin/audit").text


def test_a_confirmed_email_set_by_an_administrator_gets_send_back_notices(mail):
    uid = _fresh_user("owner_t", role="administrator", email="owner_t@example.com", verified=0)
    a = admin_client()
    _upd(a, uid, "email_confirm")
    s = d.SessionLocal(); owner = s.get(d.User, uid)
    row = d.Submission(submitter_name="x", title="Quicksand", source_type="link", url="https://example.com/q", tier="free",
                       status="pending", price_cents=0, payment_status="none", user_id=uid)
    s.add(row); s.commit(); sid = row.id; s.close()
    r = a.post(f"/admin/{sid}/send-back", data={"reason": "Fix it"}, headers=H, follow_redirects=False)
    assert "is being emailed" in r.headers["location"].replace("%20", " ") and len(mail.sent) == 1 and mail.sent[0]["To"] == "owner_t@example.com"
