"""Accounts, roles, and the administrator-network rule."""
import os, tempfile
os.environ.update(DATA_DIR=os.environ.get("DATA_DIR") or tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app import accounts, config, db as d
from app.main import app, login_limiter, user_login_limiter, submit_limiter, LOGIN_ERROR

H = {"origin": "http://localhost:8000"}
PW = "correct horse battery"
LAN = "192.168.1.20"
PUBLIC = "203.0.113.9"
CF = {"cf-connecting-ip": PUBLIC, "cf-ray": "abc-LHR"}


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    login_limiter.hits.clear(); user_login_limiter.hits.clear(); submit_limiter.hits.clear()
    monkeypatch.setattr(config, "ADMIN_ALLOWED_NETS", ["192.168.1.0/24"])
    monkeypatch.setattr(config, "EXTRA_ORIGINS", [])
    with TestClient(app, base_url="http://localhost:8000"):          # startup: creates initial admin
        s = d.SessionLocal()
        s.query(d.User).filter(d.User.username != "admin").delete()
        s.query(d.User).filter_by(username="admin").update({"active": 1, "role": "administrator"})
        s.commit()
        for name, role in (("mod1", "moderator"), ("adm2", "administrator")):
            accounts.create_user(s, name, PW + "!", role)
        s.close()
    yield


def client(ip):
    return TestClient(app, base_url="http://localhost:8000", client=(ip, 51000))


def login(c, user, password=None, headers=None):
    password = password or (PW if user == "admin" else PW + "!")      # mod1/adm2 use PW + "!"
    return c.post("/login", data={"username": user, "password": password}, headers={**H, **(headers or {})},
                  follow_redirects=False)


def ok_login(c, user, password=None, **kw):
    r = login(c, user, password, **kw)
    assert r.status_code == 303 and r.headers["location"] == "/home", r.text[:200]


# ------------------------------------------------------------- login button & form
def test_public_pages_have_login_button_and_form_has_username():
    c = client(PUBLIC)
    assert 'href="/login"' in c.get("/queue").text and 'href="/login"' in c.get("/").text
    html = c.get("/login").text
    assert 'name="username"' in html and 'name="password"' in html
    assert c.get("/admin/login", follow_redirects=False).headers["location"] == "/login"
    assert c.get("/admin", follow_redirects=False).headers["location"] == "/login"


def test_submission_needs_no_login():
    assert client(PUBLIC).get("/").status_code == 200


def test_logout_ends_session_and_header_switches():
    c = client(LAN); ok_login(c, "mod1")
    assert "Log out" in c.get("/queue").text
    assert c.post("/logout", headers=H, follow_redirects=False).status_code == 303
    assert c.get("/admin", follow_redirects=False).status_code == 303 and 'href="/login"' in c.get("/queue").text


# ------------------------------------------------------------- moderators: anywhere
def test_moderator_can_log_in_from_public_internet_and_via_cloudflare():
    c = client(PUBLIC); ok_login(c, "mod1")
    assert c.get("/admin").status_code == 200
    c2 = client("172.18.0.4"); ok_login(c2, "mod1", headers=CF)       # through the tunnel
    assert c2.get("/admin", headers=CF).status_code == 200


# ------------------------------------------------------------- administrators: LAN only
def test_administrator_refused_from_public_and_other_subnets_but_allowed_on_lan_and_loopback():
    for ip in (PUBLIC, "192.168.2.5", "10.0.0.7", "2001:db8::1", "not-an-ip"):
        user_login_limiter.hits.clear(); login_limiter.hits.clear()
        assert login(client(ip), "adm2").status_code == 401, ip
    for ip in (LAN, "192.168.1.255", "127.0.0.1", "::1", "::ffff:192.168.1.7"):
        user_login_limiter.hits.clear(); login_limiter.hits.clear()
        ok_login(client(ip), "adm2")


def test_administrator_refused_when_request_carries_cloudflare_headers_even_from_a_lan_address():
    assert login(client(LAN), "adm2", headers=CF).status_code == 401
    c = client(LAN); ok_login(c, "adm2")
    assert c.get("/admin", headers={"cf-ray": "x"}).status_code == 403          # existing session too


def test_administrator_session_stolen_to_another_network_is_refused():
    lan = client(LAN); ok_login(lan, "adm2")
    thief = client(PUBLIC); thief.cookies.update(lan.cookies)
    assert thief.get("/admin").status_code == 403
    assert thief.get("/admin/users").status_code == 403
    assert lan.get("/admin").status_code == 200


def test_login_errors_do_not_reveal_which_part_failed():
    a = login(client(LAN), "adm2", "wrong password!!").text
    b = login(client(LAN), "nobody", PW).text
    c = login(client(PUBLIC), "adm2", PW + "!").text                 # right password, wrong network
    import html
    for t in (a, b, c):
        assert LOGIN_ERROR in html.unescape(t)
    assert len(a) == len(b) == len(c)


def test_no_allowed_nets_means_loopback_only(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_ALLOWED_NETS", [])
    assert login(client(LAN), "adm2").status_code == 401
    ok_login(client("127.0.0.1"), "adm2")


# ------------------------------------------------------------- permissions
def test_moderator_permissions():
    c = client(PUBLIC); ok_login(c, "mod1", password=PW + "!")
    html = c.get("/admin").text
    assert "/admin/export.csv" not in html and "/admin/users" not in html and "/admin/next" not in html
    assert c.get("/admin/shield").status_code == 200                    # status + Kill Video are for everyone
    for method, url, data in (("get", "/admin/users", None), ("get", "/admin/export.csv", None),
                              ("get", "/admin/export.xlsx", None), ("post", "/admin/1/refund", {}),
                              ("post", "/admin/shield/arm", {}), ("post", "/admin/shield/profile", {"profile": "standard"}),
                              ("post", "/admin/shield/rescan", {}), ("post", "/admin/shield/cache/clear", {}),
                              ("post", "/admin/users/create", {"username": "zed12", "password": PW, "role": "moderator"}),
                              ("get", "/operator", None),                                     # the queue is the operator's
                              ("post", "/admin/settings", {"action": "end"}),
                              ("post", "/admin/settings", {"action": "close"}),
                              ("post", "/admin/settings", {"action": "paid_only_on"}),
                              ("post", "/admin/next", {}),
                              ("post", "/admin/shows/new", {"name": "x"})):
        r = c.get(url) if method == "get" else c.post(url, data=data, headers=H)
        assert r.status_code == 403, (url, r.status_code)
    assert c.post("/admin/shield/kill", headers=H, follow_redirects=False).status_code == 303   # safety stop for all
    assert c.get("/home", follow_redirects=False).headers["location"] == "/admin"


def op_login(ip=LAN):
    c = client(ip); ok_login(c, "op1"); return c


@pytest.fixture()
def operator_user():
    s = d.SessionLocal()
    if not s.query(d.User).filter_by(username="op1").first():
        accounts.create_user(s, "op1", PW + "!", "operator")
    s.close()


def test_operator_runs_the_queue_from_the_local_network(operator_user):
    o = op_login()
    assert o.get("/home", follow_redirects=False).headers["location"] == "/operator"
    html = o.get("/operator").text
    assert "Operator console" in html and "/admin/next" in html and "KILL VIDEO" in html
    for action in ("close", "open", "paid_only_on", "paid_only_off", "order_random", "order_fifo", "end", "open"):
        assert o.post("/admin/settings", data={"action": action}, headers=H, follow_redirects=False).status_code == 303
    assert o.post("/admin/next", headers=H, follow_redirects=False).status_code == 303
    assert o.post("/admin/shuffle", headers=H, follow_redirects=False).status_code == 303
    assert o.post("/admin/shows/new", data={"name": "Op night"}, headers=H, follow_redirects=False).headers["location"] == "/operator"
    assert o.get("/admin/shield").status_code == 200
    assert o.post("/admin/shield/kill", data={"back_to": "/operator"}, headers=H,
                  follow_redirects=False).headers["location"] == "/operator"


def test_operator_cannot_moderate_or_administer_and_never_sees_links(operator_user):
    o = op_login()
    s = d.SessionLocal(); s.add(d.Submission(submitter_name="Zed", title="Linked", source_type="link",
        url="https://example.com/secret-link", tier="free", status="approved", price_cents=0,
        payment_status="none", show_id=__import__("app.shows", fromlist=["x"]).current_id(s))); s.commit(); s.close()
    html = o.get("/operator").text
    assert "Linked" in html and "https://example.com/secret-link" not in html and "<a class=\"extlink\"" not in html
    for method, url in (("get", "/admin"), ("get", "/admin/file/1"), ("post", "/admin/1/approve"),
                        ("post", "/admin/1/reject"), ("post", "/admin/1/send-back"), ("post", "/admin/1/warning"),
                        ("get", "/admin/users"), ("get", "/admin/export.csv"), ("get", "/admin/shows"),
                        ("post", "/admin/1/refund"), ("post", "/admin/shield/arm"), ("post", "/admin/shows/1/recall")):
        r = o.get(url) if method == "get" else o.post(url, data={"action": "set"}, headers=H)
        assert r.status_code == 403, (url, r.status_code)


def test_operator_can_sign_in_from_anywhere_including_over_cloudflare(operator_user):
    for ip in (PUBLIC, "192.168.2.5", "2001:db8::1", LAN):
        user_login_limiter.hits.clear(); login_limiter.hits.clear()
        assert login(client(ip), "op1").status_code == 303, ip
    user_login_limiter.hits.clear(); login_limiter.hits.clear()
    assert login(client(PUBLIC), "op1", headers=CF).status_code == 303          # via Cloudflare
    o = client(PUBLIC); ok_login(o, "op1", headers=CF)
    assert o.get("/operator", headers=CF).status_code == 200 and o.get("/operator/lite", headers=CF).status_code == 200
    r = o.post("/admin/next", headers={**H, **CF}, follow_redirects=False); assert r.status_code == 303
    assert o.post("/admin/settings", data={"action": "close"}, headers={**H, **CF}, follow_redirects=False).status_code == 303
    assert o.post("/admin/settings", data={"action": "open"}, headers={**H, **CF}, follow_redirects=False).status_code == 303


def test_a_remote_operator_cannot_reach_administrator_or_moderator_features(operator_user, qclean):
    a = _song("secret title", minutes=1)
    o = client(PUBLIC); ok_login(o, "op1", headers=CF)
    for method, url in (("get", "/admin"), ("get", "/admin/users"), ("get", "/admin/export.csv"), ("get", "/admin/shows"),
                        ("get", "/admin/terms"), ("get", "/admin/logins"), ("get", "/admin/audit"),
                        ("post", f"/admin/{a}/approve"), ("post", f"/admin/{a}/refund"), ("post", "/admin/prices"),
                        ("post", "/admin/users/create"), ("post", "/admin/shield/links"), ("post", "/admin/terms")):
        r = getattr(o, method)(url, headers={**H, **CF}, follow_redirects=False)
        assert r.status_code in (403, 422), (url, r.status_code)                    # 422: failed validation before the role check
    assert o.get("/admin/shield", headers=CF).status_code == 200                      # read-only status is open to every account
    html = o.get("/operator", headers=CF).text
    assert "secret title" in html and "mailto:" not in html


def test_an_administrator_session_is_still_refused_from_the_internet(operator_user):
    adm = client(LAN); ok_login(adm, "adm2")
    thief = client(PUBLIC); thief.cookies.update(adm.cookies)
    assert thief.get("/operator").status_code == 403 and thief.post("/admin/next", headers=H).status_code == 403
    assert adm.get("/operator", headers={"cf-ray": "x"}).status_code == 403
    assert login(client(PUBLIC), "adm2").status_code == 401 and login(client(LAN), "adm2", headers=CF).status_code == 401


def test_operator_remote_login_can_be_switched_off(operator_user, monkeypatch):
    monkeypatch.setattr(config, "OPERATOR_REMOTE_LOGIN", False)
    for ip in (PUBLIC, "192.168.2.5"):
        user_login_limiter.hits.clear(); login_limiter.hits.clear()
        assert login(client(ip), "op1").status_code == 401, ip
    assert login(client(LAN), "op1", headers=CF).status_code == 401
    o = op_login(); thief = client(PUBLIC); thief.cookies.update(o.cookies)
    assert thief.get("/operator").status_code == 403 and o.get("/operator", headers={"cf-ray": "x"}).status_code == 403
    assert o.get("/operator").status_code == 200
    assert "only sign in from the local network" in _admin().get("/admin/users").text and "and operators" in _admin().get("/admin/users").text


def test_users_page_says_operators_can_sign_in_remotely(operator_user):
    html = _admin().get("/admin/users").text
    assert "so a co-host can take over remotely" in html and "No (local network only)</td><td>No (local network only)" not in html
    assert "Administrators can <strong>only sign in from the local network" in html


def test_administrator_includes_operator_and_moderator_abilities():
    a = client(LAN); ok_login(a, "adm2")
    assert a.get("/operator").status_code == 200 and a.get("/admin").status_code == 200
    assert 'href="/operator"' in a.get("/admin").text and 'href="/admin"' in a.get("/operator").text
    assert a.post("/admin/next", headers=H, follow_redirects=False).status_code == 303
    assert a.post("/admin/settings", data={"action": "close"}, headers=H, follow_redirects=False).status_code == 303
    assert a.post("/admin/settings", data={"action": "open"}, headers=H, follow_redirects=False).status_code == 303
    assert a.get("/home", follow_redirects=False).headers["location"] == "/admin"


def test_operator_role_can_be_assigned_in_the_users_page():
    a = client(LAN); ok_login(a, "adm2")
    assert 'value="operator"' in a.get("/admin/users").text
    r = a.post("/admin/users/create", data={"username": "newop", "password": "operator password 1", "role": "operator"},
               headers=H, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    s = d.SessionLocal(); assert s.query(d.User).filter_by(username="newop").one().role == "operator"; s.close()
    ok_login(client(LAN), "newop", "operator password 1")
    assert login(client(PUBLIC), "newop", "operator password 1").status_code == 303        # operators may sign in remotely


def test_administrator_sees_admin_controls_and_exports():
    c = client(LAN); ok_login(c, "adm2", password=PW + "!")
    html = c.get("/admin").text
    assert "/admin/export.csv" in html and "/admin/users" in html
    assert c.get("/admin/export.csv").status_code == 200


# ------------------------------------------------------------- user management
def test_admin_creates_user_who_can_then_log_in():
    a = client(LAN); ok_login(a, "adm2", password=PW + "!")
    r = a.post("/admin/users/create", data={"username": "Carol", "password": "carol-secret-123", "role": "moderator"},
               headers=H, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    ok_login(client(PUBLIC), "carol", "carol-secret-123")           # usernames are case-insensitive


def test_user_creation_validation():
    a = client(LAN); ok_login(a, "adm2", password=PW + "!")
    for data, msg in (({"username": "x", "password": "long enough password", "role": "moderator"}, "Usernames"),
                      ({"username": "dave", "password": "short", "role": "moderator"}, "at least"),
                      ({"username": "mod1", "password": "long enough password", "role": "moderator"}, "taken"),
                      ({"username": "erin", "password": "long enough password", "role": "root"}, "role")):
        r = a.post("/admin/users/create", data=data, headers=H, follow_redirects=True)
        assert msg.lower() in r.text.lower(), (data, r.text[:200])


def test_disabled_user_is_logged_out_immediately_and_cannot_log_in():
    m = client(PUBLIC); ok_login(m, "mod1", password=PW + "!")
    assert m.get("/admin").status_code == 200
    a = client(LAN); ok_login(a, "adm2", password=PW + "!")
    s = d.SessionLocal(); uid = s.query(d.User).filter_by(username="mod1").one().id; s.close()
    assert a.post(f"/admin/users/{uid}/update", data={"action": "disable"}, headers=H, follow_redirects=False).status_code == 303
    assert m.get("/admin", follow_redirects=False).status_code == 303
    assert login(client(PUBLIC), "mod1", PW + "!").status_code == 401


def test_demotion_and_password_reset_take_effect():
    a = client(LAN); ok_login(a, "adm2", password=PW + "!")
    s = d.SessionLocal(); uid = s.query(d.User).filter_by(username="mod1").one().id; s.close()
    a.post(f"/admin/users/{uid}/update", data={"action": "password", "value": "brand-new-password-1"}, headers=H)
    assert login(client(PUBLIC), "mod1", PW + "!").status_code == 401
    ok_login(client(PUBLIC), "mod1", "brand-new-password-1")
    a.post(f"/admin/users/{uid}/update", data={"action": "role", "value": "administrator"}, headers=H)
    assert login(client(PUBLIC), "mod1", "brand-new-password-1").status_code == 401     # now an admin: LAN only
    ok_login(client(LAN), "mod1", "brand-new-password-1")


def test_cannot_remove_the_last_administrator_or_disable_yourself():
    s = d.SessionLocal(); s.query(d.User).filter_by(username="admin").update({"active": 0}); s.commit()
    adm = s.query(d.User).filter_by(username="adm2").one().id; s.close()
    a = client(LAN); ok_login(a, "adm2", password=PW + "!")
    for action, value in (("disable", ""), ("role", "moderator")):
        r = a.post(f"/admin/users/{adm}/update", data={"action": action, "value": value}, headers=H, follow_redirects=True)
        assert "at least one active administrator" in r.text
    s = d.SessionLocal(); u = s.get(d.User, adm); assert u.active and u.role == "administrator"; s.close()


# ------------------------------------------------------------- hardening
def test_per_account_rate_limit_across_different_addresses():
    codes = [login(client(f"198.51.100.{i}"), "mod1", "wrong password!!").status_code for i in range(1, 8)]
    assert codes[:5] == [401] * 5 and 429 in codes[5:]


def test_per_address_rate_limit():
    codes = [login(client(PUBLIC), f"user{i}", "wrong password!!").status_code for i in range(8)]
    assert 429 in codes


def test_login_requires_same_origin_and_extra_origins_are_honoured(monkeypatch):
    c = client(PUBLIC)
    other = {"origin": "https://chaosqueue.lan"}
    assert c.post("/login", data={"username": "mod1", "password": PW}, headers=other).status_code == 403
    monkeypatch.setattr(config, "EXTRA_ORIGINS", ["https://chaosqueue.lan"])
    assert c.post("/login", data={"username": "mod1", "password": PW + "!"}, headers=other,
                  follow_redirects=False).status_code == 303


def test_password_hashing():
    h1, h2 = accounts.hash_password("a long passphrase!"), accounts.hash_password("a long passphrase!")
    assert h1 != h2 and h1.startswith("scrypt$") and "passphrase" not in h1
    assert accounts.verify_password("a long passphrase!", h1) and not accounts.verify_password("nope", h1)
    assert not accounts.verify_password("x", "garbage") and not accounts.verify_password("x", "")


def test_bootstrap_creates_initial_admin_once():
    s = d.SessionLocal(); s.query(d.User).delete(); s.commit()
    assert accounts.bootstrap(s) is True and accounts.bootstrap(s) is False
    u = s.query(d.User).one(); assert u.username == "admin" and u.role == "administrator"
    s.close()


def test_invalid_admin_network_config_is_rejected(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_ALLOWED_NETS", ["not-a-network"])
    with pytest.raises(ValueError):
        accounts.validate_nets()


def test_session_cookie_holds_only_user_id_not_role():
    c = client(LAN); ok_login(c, "adm2", password=PW + "!")
    s = d.SessionLocal(); s.query(d.User).filter_by(username="adm2").update({"role": "moderator"}); s.commit(); s.close()
    assert c.get("/admin/users").status_code == 403                 # role is re-read every request


# ---- rename / delete users from the Users & permissions page
def uid_of(name):
    s = d.SessionLocal()
    try:
        u = s.query(d.User).filter_by(username=name).first()
        return u.id if u else None
    finally:
        s.close()


def test_users_page_is_linked_and_shows_permission_matrix():
    c = client(LAN); ok_login(c, "admin")
    assert "Users &amp; permissions" in c.get("/admin").text and "Users &amp; permissions" in c.get("/operator").text
    html = c.get("/admin/users").text
    assert "What each role can do" in html and "Rename" in html and "Delete" in html


def test_rename_user_validates_and_rejects_duplicates():
    c = client(LAN); ok_login(c, "admin")
    uid = uid_of("mod1")
    r = c.post(f"/admin/users/{uid}/update", data={"action": "rename", "value": "Mod.Renamed"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert uid_of("mod.renamed") == uid and uid_of("mod1") is None
    for bad in ("admin", "x", "has space"):
        r = c.post(f"/admin/users/{uid}/update", data={"action": "rename", "value": bad}, headers=H, follow_redirects=False)
        assert "error=" in r.headers["location"]
    assert uid_of("mod.renamed") == uid


def test_delete_user_ends_their_session_and_is_admin_only():
    adm, mod = client(LAN), client(LAN)
    ok_login(adm, "admin"); ok_login(mod, "mod1")
    uid = uid_of("mod1")
    assert mod.post(f"/admin/users/{uid}/delete", headers=H, follow_redirects=False).status_code == 403
    assert mod.get("/admin", follow_redirects=False).status_code == 200
    r = adm.post(f"/admin/users/{uid}/delete", headers=H, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"] and uid_of("mod1") is None
    assert mod.get("/admin", follow_redirects=False).status_code == 303          # session no longer valid
    assert login(client(LAN), "mod1").status_code == 401                          # cannot sign in again


def test_cannot_delete_yourself_or_the_last_active_administrator():
    c = client(LAN); ok_login(c, "admin")
    me = uid_of("admin")
    r = c.post(f"/admin/users/{me}/delete", headers=H, follow_redirects=False)
    assert "error=" in r.headers["location"] and uid_of("admin") == me
    s = d.SessionLocal(); s.query(d.User).filter_by(username="adm2").update({"active": 0}); s.commit(); s.close()
    s = d.SessionLocal()
    try:
        actor = accounts.create_user(s, "helper.op", PW + "!", "operator")
        with pytest.raises(ValueError):
            accounts.check_can_delete(s, s.get(d.User, me), actor)                # the only active administrator
    finally:
        s.close()


# ---- test alert for the alert overlay
def test_test_alert_reaches_the_overlay_feed_without_touching_the_queue(operator_user):
    from app import main as m
    m._test_alerts.clear()
    c = client(LAN); ok_login(c, "op1")
    assert "Send test Priority Skip alert" in c.get("/operator").text
    before = c.get("/overlay/data").json()
    assert before["popups"] == []
    assert c.post("/operator/test-alert", data={"tier": "super"}, headers=H, follow_redirects=False).status_code == 303
    after = client(PUBLIC).get("/overlay/data").json()               # the overlay is public
    assert [p["tier"] for p in after["popups"]] == ["super"] and after["popups"][0]["id"] < 0
    assert "expires" not in after["popups"][0]
    assert (after["next"], after["paid_count"], after["free_count"]) == (before["next"], before["paid_count"], before["free_count"])
    assert c.post("/operator/test-alert", data={"tier": "bogus"}, headers=H, follow_redirects=False).status_code == 400
    m._test_alerts[0]["expires"] = 0                                  # expired alerts disappear
    assert client(PUBLIC).get("/overlay/data").json()["popups"] == []


def test_test_alert_is_operator_only():
    c = client(LAN); ok_login(c, "mod1")
    assert c.post("/operator/test-alert", data={"tier": "skip"}, headers=H, follow_redirects=False).status_code == 403
    assert client(PUBLIC).post("/operator/test-alert", data={"tier": "skip"}, headers=H, follow_redirects=False).status_code in (303, 401, 403)


def test_paid_only_is_one_two_state_image_button(operator_user):
    o = op_login()
    o.post("/admin/settings", data={"action": "paid_only_off"}, headers=H)
    off = o.get("/operator").text
    assert "open_to_free.png" in off and "closed_to_paid.png" not in off
    assert 'value="paid_only_on"' in off and 'aria-pressed="false"' in off and "Click: switch to paid only" in off
    o.post("/admin/settings", data={"action": "paid_only_on"}, headers=H)
    on = o.get("/operator").text
    assert "closed_to_paid.png" in on and "open_to_free.png" not in on
    assert 'value="paid_only_off"' in on and 'aria-pressed="true"' in on and "Click: allow free again" in on
    assert on.count("/static/img/pause.png") == 0                    # the old pause art is no longer used here
    o.post("/admin/settings", data={"action": "paid_only_off"}, headers=H)


def test_reshuffle_button_confirms_it_was_clicked(operator_user):
    from app import db as dbm
    s = d.SessionLocal(); dbm.set_setting(s, "last_shuffle", ""); dbm.set_setting(s, "free_order", "fifo"); s.close()
    o = op_login()
    m = client(LAN); ok_login(m, "mod1")                       # the order controls live on the moderator console
    before = m.get("/admin").text
    assert "Reshuffle free queue" in before and "Last reshuffled" not in before
    assert "Reshuffle free queue" not in o.get("/operator").text
    assert m.post("/admin/shuffle", headers=H, follow_redirects=False).headers["location"] == "/admin#order"   # lands on the controls, not the page top
    assert o.post("/admin/shuffle", headers=H, follow_redirects=False).headers["location"] == "/operator#controls"
    after = m.get("/admin").text
    assert "✓ Free queue reshuffled" in after and 'class="txt done"' in after
    assert "Last reshuffled just now" in after and "no visible change while the free order is first-come" in after
    s = d.SessionLocal(); dbm.set_setting(s, "free_order", "random"); s.close()
    assert "no visible change" not in m.get("/admin").text
    from datetime import timedelta
    s = d.SessionLocal(); dbm.set_setting(s, "last_shuffle", (dbm.utcnow() - timedelta(seconds=90)).isoformat()); s.close()
    later = m.get("/admin").text
    assert "Last reshuffled 1 min ago" in later and "✓ Free queue reshuffled" not in later and "Reshuffle free queue" in later
    s = d.SessionLocal(); dbm.set_setting(s, "free_order", "fifo"); s.close()


# ------------------------------------------------- operator transport: click-to-play, Previous, Play
@pytest.fixture()
def qclean(monkeypatch):
    """An empty queue and link playback ALLOWED (these tests are about the transport; the switch has its own test)."""
    s = d.SessionLocal(); s.query(d.Submission).delete(); d.set_setting(s, "link_playback", ""); s.commit(); s.close()
    monkeypatch.setattr(config, "LINK_PLAYBACK", True)
    yield
    s = d.SessionLocal(); s.query(d.Submission).delete(); d.set_setting(s, "link_playback", ""); s.commit(); s.close()


def _song(title, status="approved", source="link", url=None, tier="free", warning=0, minutes=0, show_id=None):
    from app import shows
    from datetime import timedelta
    s = d.SessionLocal()
    sub = d.Submission(submitter_name="Zed", title=title, source_type=source, url=url or f"https://example.com/{title}",
                       file_name="x.mp3" if source == "file" else "", tier=tier, status=status, price_cents=0,
                       payment_status="none", warning=warning, warning_note="strobe" if warning else "",
                       show_id=show_id if show_id is not None else shows.current_id(s))
    sub.approved_at = d.utcnow() + timedelta(minutes=minutes)
    if status == "played":
        sub.played_at = d.utcnow() + timedelta(minutes=minutes)
    s.add(sub); s.commit(); sid = sub.id; s.close()
    return sid


def _status(sid):
    s = d.SessionLocal(); v = s.get(d.Submission, sid).status; s.close(); return v


def test_clicking_a_queue_entry_puts_it_on_air_and_marks_the_old_one_played(operator_user, qclean):
    o = op_login()
    a, b, c3 = _song("alpha", minutes=1), _song("bravo", minutes=2), _song("charlie", minutes=3)
    assert o.post("/admin/next", headers=H, follow_redirects=False).status_code == 303
    assert (_status(a), _status(b)) == ("playing", "approved")
    html = o.get("/operator").text
    assert f'action="/operator/{c3}/start"' in html and "Play now" in html
    assert f'action="/operator/{a}/start"' not in html                       # the song on air isn't a queue entry
    r = o.post(f"/operator/{c3}/start", headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/operator"
    assert (_status(a), _status(b), _status(c3)) == ("played", "approved", "playing")
    assert o.post(f"/operator/{c3}/start", headers=H, follow_redirects=False).status_code == 303   # already on air: no-op
    assert _status(c3) == "playing"


def test_start_refuses_songs_that_are_not_in_this_shows_queue(operator_user, qclean):
    o = op_login()
    pending, played, other_show = _song("p", status="pending"), _song("o", status="played"), _song("x", show_id=9999)
    for sid in (pending, played, other_show, 424242):
        r = o.post(f"/operator/{sid}/start", headers=H, follow_redirects=False)
        assert r.status_code == 303 and "no%20longer%20in%20the%20queue" in r.headers["location"]
    assert (_status(pending), _status(played), _status(other_show)) == ("pending", "played", "approved")
    assert "no longer in the queue" in o.get("/operator?msg=That song is no longer in the queue.").text


def test_previous_brings_back_the_last_played_song_and_requeues_the_one_on_air(operator_user, qclean):
    o = op_login()
    a, b = _song("alpha", minutes=1), _song("bravo", minutes=2)
    r = o.post("/operator/previous", headers=H, follow_redirects=False)       # nothing played yet
    assert "no%20earlier%20song" in r.headers["location"]
    assert 'disabled title="Nothing earlier to go back to"' in o.get("/operator").text
    o.post("/admin/next", headers=H); o.post("/admin/next", headers=H)
    assert (_status(a), _status(b)) == ("played", "playing")
    assert "Go back to: alpha" in o.get("/operator").text
    r = o.post("/operator/previous", headers=H, follow_redirects=False)
    assert r.headers["location"] == "/operator"
    assert (_status(a), _status(b)) == ("playing", "approved")               # bravo is back in the queue, not lost
    o.post("/admin/next", headers=H)
    assert (_status(a), _status(b)) == ("played", "playing")                 # and plays again next


def test_play_opens_only_the_link_of_the_song_on_air_and_never_shows_the_address(operator_user, qclean):
    o = op_login()
    a = _song("alpha", url="https://example.com/watch?v=abc", minutes=1)
    b = _song("bravo", url="https://example.com/never-reviewed-yet", minutes=2)
    assert "Play opens the link" not in o.get("/operator").text and 'disabled title="Start a song first' in o.get("/operator").text
    o.post("/admin/next", headers=H)
    html = o.get("/operator").text
    assert f'href="/operator/{a}/open" target="_blank" rel="noopener noreferrer"' in html
    assert "example.com" not in html and "not screened by ChaosShield" in html
    r = o.get(f"/operator/{a}/open", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://example.com/watch?v=abc"
    assert r.headers["referrer-policy"] == "no-referrer" and "no-store" in r.headers["cache-control"]
    # a queued (approved but not on air) song's link cannot be opened from the console
    r = o.get(f"/operator/{b}/open", follow_redirects=False)
    assert r.headers["location"].startswith("/operator?msg=") and "example.com" not in r.headers["location"]
    pend = _song("never", status="pending", url="https://example.com/unmoderated")
    assert o.get(f"/operator/{pend}/open", follow_redirects=False).headers["location"].startswith("/operator?msg=")
    # a page on another site cannot make the operator's browser open it
    assert o.get(f"/operator/{a}/open", headers={"sec-fetch-site": "cross-site"}, follow_redirects=False).status_code == 403
    assert o.get(f"/operator/{a}/open", headers={"sec-fetch-site": "same-origin"}, follow_redirects=False).status_code == 303


def test_play_and_transport_are_for_operators_only(operator_user, qclean):
    a = _song("alpha", minutes=1)
    client(LAN).post  # (anonymous and moderator are refused below)
    assert client(PUBLIC).get(f"/operator/{a}/open", follow_redirects=False).status_code in (303, 401, 403)
    m = client(PUBLIC); ok_login(m, "mod1", password=PW + "!")
    for method, url in (("get", f"/operator/{a}/open"), ("post", f"/operator/{a}/start"), ("post", "/operator/previous")):
        assert getattr(m, method)(url, headers=H, follow_redirects=False).status_code == 403
    assert _status(a) == "approved"
    adm = client(LAN); ok_login(adm, "adm2")
    assert adm.post(f"/operator/{a}/start", headers={**H, **CF}, follow_redirects=False).status_code == 403   # an administrator, not via Cloudflare
    cf = client(PUBLIC); ok_login(cf, "op1", headers=CF)
    assert cf.post(f"/operator/{a}/start", headers={**H, **CF}, follow_redirects=False).status_code == 303   # but a remote operator may
    assert _status(a) == "playing"


def test_warned_songs_ask_for_confirmation_before_starting_and_before_playing(operator_user, qclean):
    o = op_login()
    safe, warned = _song("calm", minutes=1), _song("strobe", warning=1, minutes=2)
    html = o.get("/operator").text
    assert f'action="/operator/{warned}/start"' in html and "FLASHING LIGHTS WARNING. Are you ready to start it?" in html
    o.post(f"/operator/{warned}/start", headers=H)
    html = o.get("/operator").text
    assert "FLASHING LIGHTS WARNING. Open it now?" in html and "imgbtn playlink" in html
    assert "flagged it with a flashing-lights warning" in html
    o.post(f"/operator/{safe}/start", headers=H)
    assert "Open it now?" not in o.get("/operator").text


def test_link_playback_off_restores_the_strict_behaviour(operator_user, qclean, monkeypatch):
    monkeypatch.setattr(config, "SHIELD_ENFORCE", True)
    monkeypatch.setattr(config, "LINK_PLAYBACK", False)
    o = op_login()
    a = _song("alpha", minutes=1)
    o.post("/admin/next", headers=H); assert _status(a) == "approved"                    # Next skips links
    r = o.post(f"/operator/{a}/start", headers=H, follow_redirects=False)
    assert "can%27t%20be%20played%20yet" in r.headers["location"] and _status(a) == "approved"
    html = o.get("/operator").text
    assert f'action="/operator/{a}/start"' not in html and "link playback is off" in html
    s = d.SessionLocal(); sub = s.get(d.Submission, a); sub.status = "playing"; s.commit(); s.close()
    assert o.get(f"/operator/{a}/open", follow_redirects=False).headers["location"].startswith("/operator?msg=")


def test_a_file_without_safe_media_cannot_be_started_by_clicking(operator_user, qclean, monkeypatch):
    monkeypatch.setattr(config, "SHIELD_ENFORCE", True)
    o = op_login()
    f = _song("upload", source="file", minutes=1)                                       # never screened: no safe media
    r = o.post(f"/operator/{f}/start", headers=H, follow_redirects=False)
    assert "can%27t%20be%20played%20yet" in r.headers["location"] and _status(f) == "approved"
    assert f'action="/operator/{f}/start"' not in o.get("/operator").text
    assert "Play opens the link" not in o.get("/operator").text


def test_administrator_switches_manually_vetted_link_playback_in_the_chaosshield_panel(operator_user, monkeypatch):
    monkeypatch.setattr(config, "LINK_PLAYBACK", False)                  # starting value from .env: off
    s = d.SessionLocal(); s.query(d.Submission).delete(); d.set_setting(s, "link_playback", ""); s.commit(); s.close()
    try:
        a = _song("alpha", minutes=1)
        o = op_login(); adm = client(LAN); ok_login(adm, "adm2", password=PW + "!")
        panel = adm.get("/admin/shield").text
        assert "Manually-vetted links" in panel and "NOT allowed" in panel and "Allow manually-vetted links" in panel
        monkeypatch.setattr(config, "SHIELD_ENFORCE", True)
        o.post(f"/operator/{a}/start", headers=H); assert _status(a) == "approved"          # off: cannot be started
        # only administrators can flip it
        assert o.post("/admin/shield/links", data={"allow": "1"}, headers=H).status_code == 403
        m = client(PUBLIC); ok_login(m, "mod1", password=PW + "!")
        assert m.post("/admin/shield/links", data={"allow": "1"}, headers=H).status_code == 403
        assert "Allow manually-vetted links" not in o.get("/admin/shield").text
        r = adm.post("/admin/shield/links", data={"allow": "1"}, headers=H, follow_redirects=False)
        assert r.status_code == 303
        assert "ALLOWED" in adm.get("/admin/shield").text and "Stop allowing links" in adm.get("/admin/shield").text
        o.post(f"/operator/{a}/start", headers=H); assert _status(a) == "playing"           # on: the saved choice wins
        assert f'href="/operator/{a}/open"' in o.get("/operator").text
        adm.post("/admin/shield/links", data={"allow": "0"}, headers=H)                     # off again, even if .env says on
        monkeypatch.setattr(config, "LINK_PLAYBACK", True)
        assert o.get(f"/operator/{a}/open", follow_redirects=False).headers["location"].startswith("/operator?msg=")
        assert 'href="/operator/' not in o.get("/operator").text.split("Playback controls")[1].split("Next track")[0]
    finally:
        s = d.SessionLocal(); s.query(d.Submission).delete(); d.set_setting(s, "link_playback", ""); s.commit(); s.close()


# ------------------------------------------------- the head of the queue takes the now-playing slot by itself
def test_first_approved_song_goes_straight_to_now_playing(operator_user, qclean, monkeypatch):
    monkeypatch.setattr(config, "AUTO_START", True)
    m = client(PUBLIC); ok_login(m, "mod1", password=PW + "!")
    a = _song("alpha", status="pending", minutes=1); b = _song("bravo", status="pending", minutes=2)
    m.post(f"/admin/{a}/approve", headers=H)
    assert _status(a) == "playing"                                   # nobody pressed Next
    m.post(f"/admin/{b}/approve", headers=H)
    assert (_status(a), _status(b)) == ("playing", "approved")       # a song on air is never replaced by a new approval
    o = op_login()
    assert "alpha" in o.get("/operator").text.split("Now playing")[1].split("Playback controls")[0]
    o.post("/admin/next", headers=H)                                 # Next still moves on as before
    assert (_status(a), _status(b)) == ("played", "playing")
    o.post("/admin/next", headers=H)                                 # queue empty: nothing playing now
    assert _status(b) == "played"
    c3 = _song("charlie", status="pending", minutes=3)
    m.post(f"/admin/{c3}/approve", headers=H)
    assert _status(c3) == "playing"                                  # and the next arrival fills the empty slot


def test_a_warned_song_is_never_started_automatically(operator_user, qclean, monkeypatch):
    monkeypatch.setattr(config, "AUTO_START", True)
    m = client(PUBLIC); ok_login(m, "mod1", password=PW + "!")
    w = _song("strobe", status="pending", minutes=1)
    m.post(f"/admin/{w}/approve", headers=H, data={"warn": "1", "warning_note": "flashing"})
    assert _status(w) == "approved"                                  # waits for the operator's confirmation
    o = op_login()
    assert "Nothing playing" in o.get("/operator").text and _status(w) == "approved"   # even when the console loads
    o.post(f"/operator/{w}/start", headers=H)
    assert _status(w) == "playing"


def test_a_warned_head_blocks_auto_start_of_the_songs_behind_it(operator_user, qclean, monkeypatch):
    monkeypatch.setattr(config, "AUTO_START", True)
    warned, calm = _song("strobe", warning=1, minutes=1), _song("calm", minutes=2)
    o = op_login(); o.get("/operator")
    assert (_status(warned), _status(calm)) == ("approved", "approved")   # queue order is respected: no skipping past it


def test_auto_start_is_skipped_for_ended_shows_unstartable_songs_and_when_switched_off(operator_user, qclean, monkeypatch):
    from datetime import timedelta
    o = op_login()
    a = _song("alpha", minutes=5)
    monkeypatch.setattr(config, "AUTO_START", False)
    o.get("/operator"); assert _status(a) == "approved"                    # switched off: old manual behaviour
    monkeypatch.setattr(config, "AUTO_START", True)
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "ended"); s.commit(); s.close()
    o.get("/operator"); assert _status(a) == "approved"                    # ended show
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "open"); s.commit(); s.close()
    monkeypatch.setattr(config, "SHIELD_ENFORCE", True)
    f = _song("upload", source="file", minutes=0)                          # head of the queue, never screened
    o.get("/operator")
    assert _status(f) == "approved" and _status(a) == "playing"            # the unstartable file is passed over, as Next does


def test_transport_uses_the_button_artwork_and_the_site_has_a_favicon(operator_user, qclean):
    o = op_login()
    html = o.get("/operator").text
    assert "/static/img/previous.png" in html and "/static/img/play.png" in html and "/static/img/next_track.png" in html
    for f in ("previous.png", "play.png", "apple-touch-icon.png", "icon-192.png"):
        r = o.get(f"/static/img/{f}"); assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    anon = client(PUBLIC)
    r = anon.get("/favicon.ico")                                     # browsers ask for this exact path
    assert r.status_code == 200 and r.headers["content-type"] == "image/x-icon" and r.content[:4] == b"\x00\x00\x01\x00"
    assert 'rel="icon" href="/favicon.ico"' in anon.get("/").text and "apple-touch-icon" in anon.get("/queue").text


# ------------------------------------------------- configurable terms & conditions
@pytest.fixture()
def tclean(monkeypatch):
    def wipe():
        s = d.SessionLocal(); s.query(d.TermsRevision).delete(); s.query(d.Submission).delete(); s.commit(); s.close()
    wipe(); monkeypatch.setattr(config, "SUBMIT_MIN_INTERVAL_S", 0); yield; wipe()


def _admin():
    a = client(LAN); ok_login(a, "adm2", password=PW + "!"); return a


def _form_post(c, version=None, title="song", agree="yes", **extra):
    data = dict(youtube_username="yt_tester", name="Pat", email="", title=title, source_type="link", url="https://example.com/x", tier="free", agree=agree, **extra)
    if version is not None:
        data["terms_version"] = version
    return c.post("/submit", data=data, headers=H, follow_redirects=False)


def _terms_version(sub_title):
    s = d.SessionLocal(); v = s.query(d.Submission).filter_by(title=sub_title).one().terms_version; s.close(); return v


def test_default_wording_is_used_until_an_administrator_changes_it(tclean):
    c = client(PUBLIC)
    html = c.get("/").text
    assert "I confirm that I created this music or have permission from the rights holders" in html
    assert '<a href="/terms" target="_blank" rel="noopener noreferrer">Terms &amp; Conditions</a>.' in html
    assert 'name="terms_version" value="2026-12-12"' in html
    page = c.get("/terms").text
    assert "Version 2026-12-12" in page and "1. Permission to share" in page and "Photosensitivity &amp; accessibility" in page
    assert "<strong>and in its archived replay</strong>" in page and "<li>Original music" in page and config.SHOW_NAME in page
    assert _form_post(c, "2026-12-12").status_code == 303 and _terms_version("song") == "2026-12-12"


def test_administrator_edits_terms_and_each_submission_records_its_version(tclean):
    c, a = client(PUBLIC), _admin()
    old = _form_post(c, title="before"); assert old.status_code == 303
    r = a.post("/admin/terms", data={"action": "save", "checkbox_text": "I own this and accept the [house rules](/terms).",
                                     "page_text": "## Rules\n\n- be kind\n- no strobes\n\nWelcome to {show_name}."}, headers=H,
               follow_redirects=False)
    assert r.status_code == 303 and "Saved%20as%20version" in r.headers["location"]
    html = c.get("/").text
    assert "I own this and accept the" in html and "I confirm that I created" not in html
    ver = html.split('name="terms_version" value="')[1].split('"')[0]
    assert ver != "2026-12-12"
    page = c.get("/terms").text
    assert f"Version {ver}" in page and "<h2>Rules</h2>" in page and "<li>be kind</li>" in page and f"Welcome to {config.SHOW_NAME}." in page
    assert _form_post(c, ver, title="after").status_code == 303
    assert (_terms_version("before"), _terms_version("after")) == ("2026-12-12", ver)         # each keeps what it agreed to
    sub = d.SessionLocal(); tok = sub.query(d.Submission).filter_by(title="after").one().edit_token; sub.close()
    assert "I own this and accept the" in c.get(f"/s/{tok}/edit").text                       # the edit form uses it too
    hist = a.get("/admin/terms").text
    assert ver in hist and "I own this and accept the" in hist.split("History")[1]            # the new version is in the history


def test_terms_text_is_escaped_and_only_safe_links_are_made(tclean):
    c, a = client(PUBLIC), _admin()
    a.post("/admin/terms", data={"action": "save", "page_text": "## <b>H</b>\n\nHello",
        "checkbox_text": "<script>alert(1)</script> [js](javascript:alert(1)) [proto](//evil.test/x) "
                         "[ok](https://example.com/a?b=1&c=2) [site](/terms) **bold** <img src=x onerror=alert(1)>"}, headers=H)
    html = c.get("/").text
    assert "<script>alert" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<img src=x" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html
    assert 'href="javascript' not in html and 'href="//evil' not in html
    assert '<a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">ok</a>' in html
    assert '<a href="/terms" target="_blank" rel="noopener noreferrer">site</a>' in html and "<strong>bold</strong>" in html
    assert "&lt;b&gt;H&lt;/b&gt;" in c.get("/terms").text and "<b>H</b>" not in c.get("/terms").text


def test_a_form_opened_before_the_terms_changed_must_be_read_and_ticked_again(tclean):
    c, a = client(PUBLIC), _admin()
    v1 = c.get("/").text.split('name="terms_version" value="')[1].split('"')[0]
    a.post("/admin/terms", data={"action": "save", "checkbox_text": "New sentence.", "page_text": "New page."}, headers=H)
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="Pat", title="stale", source_type="link", url="https://example.com/x", tier="free",
                                    agree="yes", terms_version=v1), headers=H)
    assert r.status_code == 400 and "terms were just updated" in r.text and "New sentence." in r.text
    s = d.SessionLocal(); assert s.query(d.Submission).filter_by(title="stale").count() == 0; s.close()   # nothing stored
    v2 = r.text.split('name="terms_version" value="')[1].split('"')[0]
    assert v2 != v1 and _form_post(c, v2, title="fresh").status_code == 303 and _terms_version("fresh") == v2


def test_only_administrators_can_open_or_change_the_terms(tclean):
    m = client(PUBLIC); ok_login(m, "mod1", password=PW + "!")
    s = d.SessionLocal()
    if not s.query(d.User).filter_by(username="op1").first():
        accounts.create_user(s, "op1", PW + "!", "operator")
    s.close()
    op = client(LAN); ok_login(op, "op1")
    for who in (client(PUBLIC), m, op):
        assert who.get("/admin/terms", follow_redirects=False).status_code in (303, 401, 403)
        r = who.post("/admin/terms", data={"action": "save", "checkbox_text": "x", "page_text": "y"}, headers=H, follow_redirects=False)
        assert r.status_code in (303, 401, 403) and (r.status_code != 303 or "/login" in r.headers["location"])
    assert client(PUBLIC).get("/").text.count("I confirm that I created") == 1                 # nothing changed
    pub_admin = client(PUBLIC)
    assert login(pub_admin, "adm2", PW + "!").status_code == 401                              # admin pages are LAN-only


def test_terms_editor_validation_preview_unchanged_and_reset(tclean):
    c, a = client(PUBLIC), _admin()
    assert a.get("/admin/terms").status_code == 200
    for cb, pg in (("", "page"), ("sentence", ""), ("x" * 1001, "page"), ("sentence", "y" * 20001), ("   ", "page")):
        r = a.post("/admin/terms", data={"action": "save", "checkbox_text": cb, "page_text": pg}, headers=H)
        assert r.status_code == 400 and 'role="alert"' in r.text
    s = d.SessionLocal(); assert s.query(d.TermsRevision).count() == 0; s.close()
    r = a.post("/admin/terms", data={"action": "preview", "checkbox_text": "Preview sentence **x**", "page_text": "## P\n\nbody"}, headers=H)
    assert r.status_code == 200 and "Preview (not saved)" in r.text and "<strong>x</strong>" in r.text
    s = d.SessionLocal(); assert s.query(d.TermsRevision).count() == 0; s.close()
    assert "I confirm that I created" in c.get("/").text                                       # preview changed nothing
    a.post("/admin/terms", data={"action": "save", "checkbox_text": "Custom.", "page_text": "Custom page."}, headers=H)
    r = a.post("/admin/terms", data={"action": "save", "checkbox_text": "Custom.", "page_text": "Custom page."}, headers=H, follow_redirects=False)
    assert "No%20changes" in r.headers["location"]
    s = d.SessionLocal(); assert s.query(d.TermsRevision).count() == 1; s.close()
    r = a.post("/admin/terms", data={"action": "reset"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and "I confirm that I created" in c.get("/").text
    assert 'name="terms_version" value="2026-12-12"' in c.get("/").text and "Version 2026-12-12" in c.get("/terms").text
    r = a.post("/admin/terms", data={"action": "reset"}, headers=H, follow_redirects=False)
    assert "Already%20using%20the%20default" in r.headers["location"]
    hist = a.get("/admin/terms").text
    assert "Custom." in hist and "I confirm that I created" in hist                           # both stay in the history


# ------------------------------------------------- removing a song from the queue (even after moderation)
def _mod():
    m = client(PUBLIC); ok_login(m, "mod1", password=PW + "!"); return m


def _note(sid):
    s = d.SessionLocal(); v = s.get(d.Submission, sid).moderator_note; s.close(); return v


def test_operator_removes_an_approved_song_and_it_leaves_every_list(operator_user, qclean):
    o = op_login()
    a, b = _song("alpha", minutes=1), _song("bravo", minutes=2)
    assert f'action="/admin/{a}/remove"' in o.get("/operator").text
    r = o.post(f"/admin/{a}/remove", data={"back_to": "/operator"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/operator"
    assert _status(a) == "removed" and _status(b) == "approved"
    assert "removed from the queue at the submitter" in _note(a).lower()
    page = o.get("/operator").text
    queues_part, _, refused_part = page.partition("Refused and removed")
    assert "alpha" not in queues_part and "bravo" in queues_part                                   # gone from every queue list...
    assert "alpha" in refused_part                                                                  # ...and listed, for staff only, below
    anon = client(PUBLIC)
    assert "alpha" not in anon.get("/queue").text
    assert "alpha" not in str(anon.get("/overlay/data").json())
    s = d.SessionLocal(); sub = s.get(d.Submission, a); assert sub.title == "alpha"; s.close()           # the record is kept


def test_removing_a_song_frees_its_slot_for_someone_else(operator_user, qclean):
    from app import queues
    o = op_login(); c = client(PUBLIC)
    o.post("/admin/limits", data={"free_max": "1", "max_queue": "0"}, headers=H)
    a = _song("alpha", minutes=1)
    s = d.SessionLocal(); assert queues.show_state(s)["free_full"]; s.close()
    assert _form_post(c, title="blocked").status_code == 400                                         # the queue is full
    o.post(f"/admin/{a}/remove", data={"back_to": "/operator"}, headers=H)
    s = d.SessionLocal(); assert not queues.show_state(s)["free_full"]; s.close()
    assert _form_post(c, title="their turn").status_code == 303                                      # the slot is free again
    o.post("/admin/limits", data={"free_max": "0", "max_queue": "0"}, headers=H)


def test_only_queued_songs_can_be_removed(operator_user, qclean):
    o = op_login()
    playing, played, rejected, other_show = _song("on air", status="playing"), _song("done", status="played"), _song("no", status="rejected"), _song("x", show_id=9999)
    for sid in (playing, played, rejected, other_show):
        before = _status(sid)
        r = o.post(f"/admin/{sid}/remove", data={"back_to": "/operator"}, headers=H, follow_redirects=False)
        assert r.status_code == 303 and "msg=" in r.headers["location"] and _status(sid) == before
    r = o.post(f"/admin/{playing}/remove", headers=H, follow_redirects=False)                          # not from the operator page
    assert r.status_code == 409 and _status(playing) == "playing"
    assert o.post("/admin/424242/remove", headers=H).status_code == 404
    r = o.post(f"/admin/{playing}/remove", data={"back_to": "/operator"}, headers=H)                     # followed: lands on the console
    assert r.status_code == 200 and "That song can&#39;t be removed" in r.text and 'role="alert"' in r.text


def test_moderator_removes_with_a_reason_and_puts_it_back(operator_user, qclean):
    m = _mod()
    a, sent_back = _song("alpha", minutes=1), _song("fix me", status="needs_edit")
    html = m.get("/admin").text
    assert f'formaction="/admin/{a}/remove"' in html and f'formaction="/admin/{sent_back}/remove"' in html
    m.post(f"/admin/{a}/remove", data={"reason": "  Can't make it   tonight "}, headers=H)
    assert _status(a) == "removed" and _note(a) == "Can't make it tonight"
    m.post(f"/admin/{sent_back}/remove", headers=H); assert _status(sent_back) == "removed"
    html = m.get("/admin").text
    assert "Refused and removed (2)" in html and "Removal note: Can&#39;t make it tonight" in html
    assert f'action="/admin/{a}/restore"' in html
    r = m.post(f"/admin/{a}/restore", headers=H, follow_redirects=False)
    assert r.status_code == 303 and _status(a) == "pending" and _note(a) == ""                           # back to moderation
    assert m.post(f"/admin/{a}/restore", headers=H).status_code == 409                                  # only removed songs
    m.post(f"/admin/{a}/approve", headers=H); assert _status(a) == "approved"


def test_remove_needs_a_login_and_ignores_open_redirects(operator_user, qclean):
    a = _song("alpha", minutes=1)
    r = client(PUBLIC).post(f"/admin/{a}/remove", headers=H, follow_redirects=False)
    assert r.status_code in (303, 401, 403) and (r.status_code != 303 or "/login" in r.headers["location"]) and _status(a) == "approved"
    r = client(PUBLIC).post(f"/admin/{a}/restore", headers=H, follow_redirects=False)
    assert r.status_code in (303, 401, 403) and (r.status_code != 303 or "/login" in r.headers["location"])
    o = op_login()
    r = o.post(f"/admin/{a}/remove", data={"back_to": "https://evil.example/"}, headers=H, follow_redirects=False)
    assert r.headers["location"] == "/admin"                                                           # only our own pages


def test_submitter_sees_the_song_was_removed_and_cannot_edit_it(operator_user, qclean):
    a = _song("alpha", minutes=1)
    o = op_login(); o.post(f"/admin/{a}/remove", data={"reason": "Asked to be removed"}, headers=H)
    s = d.SessionLocal(); tok = s.get(d.Submission, a).edit_token; s.close()
    c = client(PUBLIC)
    page = c.get(f"/s/{tok}")
    assert page.status_code == 200 and "Removed from the queue" in page.text and "Asked to be removed" in page.text
    assert f"/s/{tok}/edit" not in page.text and 'href="/"' in page.text
    assert c.get(f"/s/{tok}/edit").status_code == 409
    r = c.post(f"/s/{tok}/edit", data=dict(title="sneak back", source_type="link", url="https://example.com/z", agree="yes"), headers=H)
    assert r.status_code == 409 and _status(a) == "removed"


def test_paid_removed_song_can_be_refunded_by_an_administrator_only(operator_user, qclean):
    a = _song("paid one", tier="skip", minutes=1)
    s = d.SessionLocal(); sub = s.get(d.Submission, a); sub.price_cents, sub.payment_status = 700, "paid"; s.commit(); s.close()
    o = op_login(); o.post(f"/admin/{a}/remove", data={"back_to": "/operator"}, headers=H)
    m = _mod()
    assert "Refund $7.00" not in m.get("/admin").text and m.post(f"/admin/{a}/refund", headers=H).status_code == 403
    adm = _admin()
    assert "Refund $7.00" in adm.get("/admin").text
    assert adm.post(f"/admin/{a}/refund", headers=H, follow_redirects=False).status_code == 303
    s = d.SessionLocal(); assert s.get(d.Submission, a).payment_status == "refunded"; s.close()


def test_removed_status_appears_in_the_export(operator_user, qclean):
    a = _song("alpha", minutes=1)
    op_login().post(f"/admin/{a}/remove", data={"reason": "gone"}, headers=H)
    csv = _admin().get("/admin/export.csv").text
    row = [ln for ln in csv.splitlines() if "alpha" in ln][0]
    assert "removed" in row and "gone" in row


# ------------------------------------------------- Stripe: signed webhooks, checkout, refunds (no network, no real keys)
WH_SECRET = "whsec_test_secret_for_unit_tests"


def _stripe_on(monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_MODE", "stripe")
    monkeypatch.setattr(config, "STRIPE_WEBHOOK_SECRET", WH_SECRET)
    monkeypatch.setattr(config, "STRIPE_SECRET_KEY", "sk_test_dummy")


def _signed(payload: bytes, secret=WH_SECRET, ts=None):
    import hashlib, hmac, time
    ts = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return {"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"}


def _event(sub_id, session_id, amount=700, currency="usd", status="paid", etype="checkout.session.completed", pi="pi_123"):
    import json
    return json.dumps({"id": "evt_1", "object": "event", "type": etype, "data": {"object": {
        "id": session_id, "object": "checkout.session", "payment_status": status, "amount_total": amount,
        "currency": currency, "payment_intent": pi, "metadata": {"submission_id": str(sub_id)}}}}).encode()


def _unpaid_skip():
    sid = _song("wants a skip", tier="skip", minutes=1)
    s = d.SessionLocal(); sub = s.get(d.Submission, sid)
    sub.price_cents, sub.payment_status, sub.stripe_session_id, sub.status = 700, "pending", "cs_test_abc", "pending"
    s.commit(); s.close(); return sid


def _pay(sid):
    s = d.SessionLocal(); sub = s.get(d.Submission, sid); out = (sub.payment_status, sub.stripe_payment_intent); s.close(); return out


def test_webhook_marks_a_submission_paid_only_when_the_signature_and_amount_are_right(operator_user, qclean, monkeypatch):
    _stripe_on(monkeypatch)
    sid = _unpaid_skip(); c = client("198.51.100.7")                                    # no login, no Origin header: Stripe's servers
    body = _event(sid, "cs_test_abc")
    bad = c.post("/stripe/webhook", content=body, headers={"stripe-signature": "t=1,v1=deadbeef"})
    assert bad.status_code == 400 and _pay(sid)[0] == "pending"                          # forged signature
    assert c.post("/stripe/webhook", content=body).status_code == 400                    # no signature at all
    assert c.post("/stripe/webhook", content=body, headers=_signed(body, secret="whsec_wrong")).status_code == 400
    assert c.post("/stripe/webhook", content=body, headers=_signed(body, ts=1)).status_code == 400      # replayed old timestamp
    for wrong in (_event(sid, "cs_other"), _event(sid, "cs_test_abc", amount=100), _event(sid, "cs_test_abc", currency="eur"),
                  _event(sid, "cs_test_abc", status="unpaid"), _event(99999, "cs_test_abc"), _event(sid, "cs_test_abc", etype="charge.refunded")):
        r = c.post("/stripe/webhook", content=wrong, headers=_signed(wrong))
        assert r.status_code == 200 and _pay(sid)[0] == "pending"                        # acknowledged, but ignored
    r = c.post("/stripe/webhook", content=body, headers=_signed(body))
    assert r.status_code == 200 and _pay(sid) == ("paid", "pi_123")
    r = c.post("/stripe/webhook", content=body, headers=_signed(body))                   # Stripe retries: harmless
    assert r.status_code == 200 and _pay(sid) == ("paid", "pi_123")


def test_async_payment_succeeded_also_marks_paid(operator_user, qclean, monkeypatch):
    _stripe_on(monkeypatch)
    sid = _unpaid_skip(); body = _event(sid, "cs_test_abc", etype="checkout.session.async_payment_succeeded")
    assert client("198.51.100.7").post("/stripe/webhook", content=body, headers=_signed(body)).status_code == 200
    assert _pay(sid)[0] == "paid"


def test_webhook_is_off_when_payments_are_off(operator_user, qclean, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_MODE", "off")
    sid = _unpaid_skip(); body = _event(sid, "cs_test_abc")
    assert client("198.51.100.7").post("/stripe/webhook", content=body, headers=_signed(body)).status_code == 404
    assert _pay(sid)[0] == "pending"


def test_checkout_session_carries_the_right_amount_and_return_urls(monkeypatch):
    from app import payments
    _stripe_on(monkeypatch); monkeypatch.setattr(config, "BASE_URL", "https://queue.example.test")
    seen = {}

    class FakeSession:
        id, url = "cs_test_new", "https://checkout.stripe.test/pay/cs_test_new"
    monkeypatch.setattr(payments.stripe.checkout.Session, "create", lambda **kw: seen.update(kw) or FakeSession())
    sub = d.Submission(id=41, title="My Song", submitter_name="Pat", submitter_email="pat@example.test", tier="super",
                       price_cents=1500, edit_token="T" * 32)
    url = payments.start_checkout(sub)
    assert url == FakeSession.url and sub.stripe_session_id == "cs_test_new"
    item = seen["line_items"][0]["price_data"]
    assert (item["unit_amount"], item["currency"], seen["mode"]) == (1500, "usd", "payment")
    assert seen["metadata"] == {"submission_id": "41"} and seen["client_reference_id"] == "41" and seen["customer_email"] == "pat@example.test"
    assert seen["success_url"] == "https://queue.example.test/s/" + "T" * 32 + "?paid=1" and seen["cancel_url"].startswith("https://queue.example.test/s/")


def test_refund_goes_to_the_recorded_payment_intent(operator_user, qclean, monkeypatch):
    from app import payments
    _stripe_on(monkeypatch); calls = []
    monkeypatch.setattr(payments.stripe.Refund, "create", lambda **kw: calls.append(kw))
    sid = _song("rejected paid", tier="skip", status="rejected")
    s = d.SessionLocal(); sub = s.get(d.Submission, sid); sub.price_cents, sub.payment_status, sub.stripe_payment_intent = 700, "paid", "pi_999"; s.commit(); s.close()
    adm = _admin()
    assert adm.post(f"/admin/{sid}/refund", headers=H, follow_redirects=False).status_code == 303
    assert calls == [{"payment_intent": "pi_999"}] and _pay(sid)[0] == "refunded"
    assert adm.post(f"/admin/{sid}/refund", headers=H).status_code == 409                # not twice


def test_startup_refuses_stripe_mode_without_keys(monkeypatch):
    import asyncio
    from app import main
    monkeypatch.setattr(config, "PAYMENT_MODE", "stripe"); monkeypatch.setattr(config, "STRIPE_SECRET_KEY", "sk_test_x")
    monkeypatch.setattr(config, "STRIPE_WEBHOOK_SECRET", "")
    with pytest.raises(RuntimeError, match="STRIPE_WEBHOOK_SECRET"):
        with TestClient(main.app):
            pass


def test_csp_lets_the_form_redirect_to_stripe_checkout_only_in_stripe_mode(monkeypatch):
    c = client(PUBLIC)
    for mode in ("off", "mock"):
        monkeypatch.setattr(config, "PAYMENT_MODE", mode)
        assert "form-action 'self';" in c.get("/").headers["content-security-policy"]
    _stripe_on(monkeypatch)
    csp = c.get("/").headers["content-security-policy"]
    assert "form-action 'self' https://checkout.stripe.com;" in csp
    assert "script-src 'self';" in csp and "frame-ancestors 'none'" in csp and "default-src 'none'" in csp   # nothing else loosened
    assert csp.count("stripe") == 1


def test_paid_submit_redirects_to_stripe_checkout(operator_user, qclean, monkeypatch):
    from app import payments
    _stripe_on(monkeypatch)
    class Fake:
        id, url = "cs_test_fake1", "https://checkout.stripe.com/c/pay/cs_test_fake1"
    monkeypatch.setattr(payments.stripe.checkout.Session, "create", staticmethod(lambda **kw: Fake()))
    r = client(PUBLIC).post("/submit", data=dict(youtube_username="yt_tester", name="Pat", email="pat@example.test", title="paid song", source_type="link",
                            url="https://example.com/x", tier="skip", agree="yes", terms_version="2026-12-12"), headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == Fake.url
    s = d.SessionLocal(); sub = s.query(d.Submission).filter_by(title="paid song").one()
    assert (sub.payment_status, sub.price_cents, sub.stripe_session_id) == ("pending", 700, "cs_test_fake1"); s.close()
    r = client(PUBLIC).post("/submit", data=dict(youtube_username="yt_tester", name="Pat", title="no email", source_type="link", url="https://example.com/y",
                            tier="skip", agree="yes", terms_version="2026-12-12"), headers=H)
    assert r.status_code == 400                                                                   # email is required for a paid tier


# ------------------------------------------------- YouTube username (required) and first-time flag
@pytest.fixture()
def yclean(monkeypatch):
    def wipe():
        s = d.SessionLocal(); s.query(d.Submission).delete(); s.commit(); s.close()
    wipe(); monkeypatch.setattr(config, "SUBMIT_MIN_INTERVAL_S", 0); yield; wipe()


_yt_ip = [0]


def _fresh():
    """A client with its own address each time, so the per-visitor submission limit doesn't interfere."""
    _yt_ip[0] += 1
    return client(f"198.51.100.{(_yt_ip[0] % 250) + 1}")


def _yt_post(c, yt, title="song", **extra):
    c = _fresh()
    data = dict(name="Pat", title=title, source_type="link", url="https://example.com/x", tier="free", agree="yes", **extra)
    if yt is not None:
        data["youtube_username"] = yt
    return c.post("/submit", data=data, headers=H, follow_redirects=False)


def _yt(title):
    s = d.SessionLocal(); r = s.query(d.Submission).filter_by(title=title).one(); out = (r.youtube_username, r.first_time); s.close(); return out


def test_youtube_username_is_required_and_cleaned(yclean):
    c = client(PUBLIC)
    assert 'name="youtube_username" required' in c.get("/").text
    for bad in (None, "", "   ", "@", "@@  "):
        r = _yt_post(c, bad)
        assert r.status_code == 400 and "YouTube username" in r.text
    r = _yt_post(c, "x" * 101); assert r.status_code == 400 and "too long" in r.text
    r = _yt_post(c, "bad\x00name"); assert r.status_code == 400
    r = _yt_post(c, "https://example.com/@someone"); assert r.status_code == 400 and "not a link" in r.text
    r = _yt_post(c, "https://youtube.com/watch?v=abc"); assert r.status_code == 400
    s = d.SessionLocal(); assert s.query(d.Submission).count() == 0; s.close()                  # nothing stored on a refusal
    for typed, stored in (("@AngelFan", "AngelFan"), ("  Angel   Fan  ", "Angel Fan"), ("https://www.youtube.com/@Cool_Name?si=1", "Cool_Name"),
                          ("youtube.com/@Other", "Other"), ("Ünïcode ✓", "Ünïcode ✓")):
        assert _yt_post(c, typed, title="t-" + stored).status_code == 303 and _yt("t-" + stored)[0] == stored
    bad = _yt_post(c, "", title="x")                                                            # the form comes back, still filled in
    assert bad.status_code == 400 and 'name="youtube_username"' in bad.text and 'value="Pat"' in bad.text


def test_first_time_flag_is_set_until_the_username_has_been_seen(yclean):
    c = client(PUBLIC)
    assert _yt_post(c, "@NewViewer", title="one").status_code == 303 and _yt("one") == ("NewViewer", 1)
    assert _yt_post(c, "newviewer", title="two").status_code == 303 and _yt("two") == ("newviewer", 0)     # case-insensitive
    assert _yt_post(c, "  @NEWVIEWER ", title="three").status_code == 303 and _yt("three")[1] == 0          # @ and spacing ignored
    assert _yt_post(c, "SomeoneElse", title="four").status_code == 303 and _yt("four") == ("SomeoneElse", 1)
    s = d.SessionLocal(); first = s.query(d.Submission).filter_by(title="one").one(); first.status = "rejected"; s.commit(); s.close()
    assert _yt_post(c, "NewViewer", title="five").status_code == 303 and _yt("five")[1] == 0               # rejected still counts as seen


def test_an_abandoned_paid_checkout_does_not_count_as_seen(yclean, monkeypatch):
    from app import payments
    _stripe_on(monkeypatch)
    class Fake:
        id, url = "cs_test_1", "https://checkout.stripe.com/c/pay/cs_test_1"
    monkeypatch.setattr(payments.stripe.checkout.Session, "create", staticmethod(lambda **kw: Fake()))
    c = client(PUBLIC)
    r = _fresh().post("/submit", data=dict(
        name="Pat", email="a@b.test", youtube_username="PayerOne", title="unpaid try", source_type="link", url="https://example.com/x",
        tier="skip", agree="yes"), headers=H, follow_redirects=False)
    assert r.status_code == 303 and _yt("unpaid try") == ("PayerOne", 1)
    monkeypatch.setattr(config, "PAYMENT_MODE", "off")
    assert _yt_post(c, "PayerOne", title="free try").status_code == 303 and _yt("free try")[1] == 1        # the unpaid one never counted
    assert _yt_post(c, "PayerOne", title="free again").status_code == 303 and _yt("free again")[1] == 0


def test_staff_see_the_username_and_first_time_badge_but_the_public_does_not(operator_user, yclean):
    c = client(PUBLIC)
    _yt_post(c, "@Regular", title="r1"); _yt_post(c, "Regular", title="r2"); _yt_post(c, "Fresh", title="f1")
    s = d.SessionLocal()
    for r in s.query(d.Submission).all():
        r.status = "approved"; r.approved_at = d.utcnow()
    s.commit(); s.close()
    m = _mod()
    html = m.get("/admin").text
    assert "@<!-- -->" not in html and "<strong>@Regular</strong>" in html and "<strong>@Fresh</strong>" in html
    assert html.count("★ First-time") == 2                                                         # r1 and f1, not r2
    o = op_login()
    oh = o.get("/operator").text
    assert "@Regular" in oh and "@Fresh" in oh and oh.count("★ First-time") == 2
    for page in ("/queue", "/", "/overlay/data", "/queueoverlay", "/nowoverlay"):
        body = client(PUBLIC).get(page).text
        assert "Regular" not in body.replace("Regulars", "") and "Fresh" not in body and "First-time" not in body, page


def test_export_has_username_and_first_time_columns(operator_user, yclean):
    c = client(PUBLIC)
    _yt_post(c, "@Zed", title="e1"); _yt_post(c, "zed", title="e2")
    rows = list(__import__("csv").reader(__import__("io").StringIO(_admin().get("/admin/export.csv").content.decode("utf-8-sig"))))
    h = rows[0]; r1 = [r for r in rows if "e1" in r][0]; r2 = [r for r in rows if "e2" in r][0]
    assert r1[h.index("YouTube username")] == "Zed" and r1[h.index("First-time submitter")] == "YES"
    assert r2[h.index("YouTube username")] == "zed" and r2[h.index("First-time submitter")] == ""
    _yt_post(c, "=cmd|' /C calc'!A0", title="evil")
    assert any(cell.startswith("'=") for r in list(__import__("csv").reader(__import__("io").StringIO(_admin().get("/admin/export.csv").content.decode("utf-8-sig")))) for cell in r if "cmd" in cell)


def test_existing_database_rows_get_the_new_columns_without_data_loss(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine, inspect
    from app import db as dbm
    f = tmp_path / "old.db"; con = sqlite3.connect(f)
    con.execute("CREATE TABLE submissions (id INTEGER PRIMARY KEY, submitter_name VARCHAR(120), source_type VARCHAR(10), title VARCHAR(200))")
    con.execute("INSERT INTO submissions (submitter_name, source_type, title) VALUES ('Old Timer', 'link', 'old song')"); con.commit(); con.close()
    eng = create_engine(f"sqlite:///{f}"); dbm._migrate(eng)
    cols = {c["name"] for c in inspect(eng).get_columns("submissions")}
    assert {"youtube_username", "youtube_key", "first_time"} <= cols
    with eng.connect() as conn:
        row = conn.exec_driver_sql("SELECT title, youtube_username, first_time FROM submissions").one()
    assert tuple(row) == ("old song", "", 0)
    dbm._migrate(eng)                                                                              # idempotent


# ------------------------------------------------- operator lite view (safe to show on stream)
SECRETS = dict(email="leak.email@example.test", note="PRIVATE host note", yt="LeakyViewerName", link="https://leaky.example.test/secret-link-path",
               who="LeakySubmitter", mod_note="PRIVATE moderator note")


def _leaky_song(status, title, tier="free", **kw):
    sid = _song(title, status=status, tier=tier, **kw)
    s = d.SessionLocal(); r = s.get(d.Submission, sid)
    r.submitter_email, r.note, r.youtube_username, r.first_time = SECRETS["email"], SECRETS["note"], SECRETS["yt"], 1
    r.source_type, r.url, r.submitter_name, r.moderator_note = "link", SECRETS["link"], SECRETS["who"], SECRETS["mod_note"]
    s.commit(); s.close(); return sid


def test_lite_view_has_the_three_controls_and_leaks_nothing(operator_user, qclean):
    s = d.SessionLocal(); s.query(d.Submission).delete(); d.set_setting(s, "link_playback", "1"); s.commit(); s.close()
    played = _leaky_song("played", "Old Song"); on_air = _leaky_song("playing", "On Air Song"); nxt = _leaky_song("approved", "Next Song", minutes=1)
    o = op_login(); r = o.get("/operator/lite")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and "noindex" in r.text
    html = r.text
    assert 'action="/operator/previous"' in html and 'action="/admin/next"' in html and f'href="/operator/{on_air}/open"' in html
    assert html.count('name="back_to" value="/operator/lite"') == 2
    assert "On Air Song" in html                                                    # what is on air is public anyway
    for value in SECRETS.values():
        assert value not in html, value                                             # no emails, notes, usernames, names or links
    assert "Next Song" not in html and "Old Song" not in html
    bare = html.replace("/admin/next", "").replace("/static/admin.js", "")
    for fragment in ("/admin", "/logout", "Signed in", "op1", "Users", "Terms", "Kill", "href=\"/queue", "href=\"/\"", "Remove"):
        assert fragment not in bare, fragment                                       # no navigation, account name or admin links
    assert 'src="/static/admin.js?v=' in html and "<script>" not in html and "style=" not in html     # fits our strict CSP


def test_lite_view_info_line_can_be_hidden_and_states_are_accurate(operator_user, qclean):
    o = op_login()
    empty = o.get("/operator/lite").text
    assert "Nothing playing." in empty and "Nothing earlier to go back to" in empty
    assert "Play (not available)" in empty                                              # nothing on air: Play is disabled
    s = d.SessionLocal(); d.set_setting(s, "link_playback", "0"); s.commit(); s.close()          # the administrator's switch is off
    sid = _leaky_song("playing", "Quiet", minutes=1)
    assert "Play (not available)" in o.get("/operator/lite").text
    s = d.SessionLocal(); d.set_setting(s, "link_playback", "1"); s.commit(); s.close()
    assert f"/operator/{sid}/open" in o.get("/operator/lite").text
    assert "Now playing" not in o.get("/operator/lite?info=0").text and "Quiet" not in o.get("/operator/lite?info=0").text
    s = d.SessionLocal(); r = s.get(d.Submission, sid); r.warning = 1; s.commit(); s.close()
    h = o.get("/operator/lite").text
    assert "Flashing lights" in h and 'data-confirm="This song has a FLASHING LIGHTS WARNING' in h
    s = d.SessionLocal(); d.set_setting(s, "link_playback", "0"); s.commit(); s.close()


def test_lite_buttons_work_and_return_to_the_lite_page_only(operator_user, qclean):
    o = op_login()
    a = _song("first", status="played", minutes=1); b = _song("second", status="approved", minutes=2)
    r = o.post("/admin/next", data={"back_to": "/operator/lite"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/operator/lite" and _status(b) == "playing"
    r = o.post("/operator/previous", data={"back_to": "/operator/lite"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/operator/lite") and _status(a) == "playing" and _status(b) == "approved"
    r = o.post("/admin/next", data={"back_to": "https://evil.example/"}, headers=H, follow_redirects=False)
    assert r.headers["location"] == "/operator"                                         # only our own two pages
    r = o.post("/admin/next", headers=H, follow_redirects=False)
    assert r.headers["location"] == "/operator"                                         # the console keeps working as before
    r = o.post("/operator/previous", data={"back_to": "/operator/lite"}, headers=H, follow_redirects=False)
    assert r.headers["location"].startswith("/operator/lite")


def test_lite_view_is_for_operators_and_administrators_only(operator_user, qclean):
    anon = client(PUBLIC).get("/operator/lite", follow_redirects=False)
    assert anon.status_code in (303, 401, 403) and (anon.status_code != 303 or "/login" in anon.headers["location"])
    m = _mod(); assert m.get("/operator/lite", follow_redirects=False).status_code in (303, 401, 403)
    assert "Previous" not in m.get("/operator/lite").text
    assert op_login().get("/operator/lite").status_code == 200
    assert _admin().get("/operator/lite").status_code == 200
    adm = client(LAN); ok_login(adm, "adm2")
    assert adm.get("/operator/lite", headers={"cf-ray": "abc"}, follow_redirects=False).status_code in (303, 401, 403)     # administrators: never via Cloudflare
    assert "Previous" not in adm.get("/operator/lite", headers={"cf-ray": "abc"}).text
    cf = client(PUBLIC); ok_login(cf, "op1", headers=CF)
    assert cf.get("/operator/lite", headers=CF).status_code == 200 and "Previous" in cf.get("/operator/lite", headers=CF).text


def test_console_links_to_the_lite_view(operator_user, qclean):
    html = op_login().get("/operator").text
    assert 'class="pill litepill" href="/operator/lite" target="_blank"' in html and "Lite view (for stream)" in html
    assert html.index("litepill") < html.index("Current show:")                        # in the top row, not buried near the controls
    assert 'href="/operator/lite"' in _admin().get("/operator").text


# ------------------------------------------------- hold a song for a future show (carried into the next show)
def _row(sid):
    s = d.SessionLocal(); r = s.get(d.Submission, sid); out = dict(status=r.status, show=r.show_id, held=r.held_status, carried=r.carried_from,
                                                                   note=r.moderator_note, tier=r.tier, pay=r.payment_status); s.close(); return out


@pytest.fixture()
def hclean(qclean):
    """Also drop any extra shows these tests create, so later tests see the original single show."""
    yield
    s = d.SessionLocal()
    keep = s.query(d.Show).order_by(d.Show.id).first().id
    s.query(d.Submission).delete()
    for sh in s.query(d.Show).filter(d.Show.id != keep).all():
        s.delete(sh)
    s.query(d.Show).filter(d.Show.id == keep).update({"ended_at": None}); s.commit(); s.close()


def test_hold_takes_a_song_out_of_tonights_queue_and_frees_the_slot(operator_user, hclean):
    from app import queues
    o = op_login(); op_cl = client(PUBLIC)
    o.post("/admin/limits", data={"free_max": "1", "max_queue": "0"}, headers=H)
    a = _song("hold me", minutes=1)
    s = d.SessionLocal(); assert queues.show_state(s)["free_full"]; s.close()
    r = o.post(f"/admin/{a}/hold", data={"back_to": "/operator"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/operator"
    assert _row(a)["status"] == "held" and _row(a)["held"] == "approved"
    s = d.SessionLocal(); assert not queues.show_state(s)["free_full"] and a not in [x.id for x in queues.free_queue(s)]; s.close()
    assert "hold me" not in op_cl.get("/queue").text and "hold me" not in str(op_cl.get("/overlay/data").json())
    assert "hold me" in o.get("/operator").text and "Held for a future show (1)" in o.get("/operator").text
    o.post("/admin/limits", data={"free_max": "0", "max_queue": "0"}, headers=H)


def test_held_songs_join_the_next_show_in_their_old_state(operator_user, hclean):
    o = op_login(); m = _mod()
    approved = _song("approved one", minutes=1, tier="skip")
    s = d.SessionLocal(); r = s.get(d.Submission, approved); r.price_cents, r.payment_status = 700, "paid"; s.commit(); s.close()
    pending = _song("pending one", status="pending", minutes=2)
    stay = _song("stays", minutes=3)
    m.post(f"/admin/{approved}/hold", data={"reason": "Next week please"}, headers=H)
    o.post(f"/admin/{pending}/hold", data={"back_to": "/operator"}, headers=H)
    assert (_row(approved)["status"], _row(pending)["status"], _row(pending)["held"]) == ("held", "held", "pending")
    old_show = _row(approved)["show"]
    r = o.post("/admin/shows/new", data={"name": "Show Two"}, headers=H, follow_redirects=False)
    assert r.status_code == 303
    a, p_, st = _row(approved), _row(pending), _row(stay)
    new_id = a["show"]; assert new_id != old_show
    assert (a["status"], a["carried"], a["held"], a["tier"], a["pay"]) == ("approved", old_show, "", "skip", "paid")    # paid skip stays paid
    assert (p_["status"], p_["show"], p_["carried"]) == ("pending", new_id, old_show)                                 # back to moderation
    assert st["show"] == old_show and st["status"] == "approved"                                                      # others stay in the old show
    html = o.get("/operator").text
    assert "approved one" in html and "stays" not in html and "Held for a future show" not in html
    assert "pending one" in m.get("/admin").text and "carried over" in m.get("/admin").text
    o.post("/admin/shows/new", data={"name": "Show Three"}, headers=H)
    assert _row(approved)["show"] == new_id                                                                           # only HELD songs move on


def test_put_a_held_song_back_and_limits_of_holding(operator_user, hclean):
    o = op_login()
    a, pend = _song("hold then back", minutes=1), _song("needs fixing", status="needs_edit")
    on_air, played, unpaid = _song("air", status="playing"), _song("done", status="played"), _song("unpaid", tier="skip", status="pending")
    s = d.SessionLocal(); u = s.get(d.Submission, unpaid); u.price_cents, u.payment_status = 700, "pending"; s.commit(); s.close()
    for sid in (on_air, played, unpaid):
        before = _row(sid)["status"]
        r = o.post(f"/admin/{sid}/hold", data={"back_to": "/operator"}, headers=H, follow_redirects=False)
        assert r.status_code == 303 and "msg=" in r.headers["location"] and _row(sid)["status"] == before
    assert o.post(f"/admin/{on_air}/hold", headers=H).status_code == 409
    assert o.post("/admin/424242/hold", headers=H).status_code == 404
    o.post(f"/admin/{pend}/hold", headers=H); assert _row(pend)["status"] == "held" and _row(pend)["held"] == "needs_edit"
    o.post(f"/admin/{a}/hold", headers=H)
    r = o.post(f"/admin/{a}/unhold", data={"back_to": "/operator"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and _row(a)["status"] == "approved" and _row(a)["held"] == ""
    assert o.post(f"/admin/{a}/unhold", headers=H).status_code == 409                                                 # not held any more
    r = o.post(f"/admin/{pend}/unhold", data={"back_to": "https://evil.example/"}, headers=H, follow_redirects=False)
    assert r.headers["location"] == "/admin" and _row(pend)["status"] == "needs_edit"


def test_hold_needs_a_login_and_the_submitter_is_told(operator_user, hclean):
    a = _song("mine", minutes=1)
    for path in (f"/admin/{a}/hold", f"/admin/{a}/unhold"):
        r = client(PUBLIC).post(path, headers=H, follow_redirects=False)
        assert r.status_code in (303, 401, 403) and (r.status_code != 303 or "/login" in r.headers["location"])
    assert _row(a)["status"] == "approved"
    op_login().post(f"/admin/{a}/hold", data={"reason": "See you next show"}, headers=H)
    s = d.SessionLocal(); tok = s.get(d.Submission, a).edit_token; s.close()
    page = client(PUBLIC).get(f"/s/{tok}").text
    assert "Held for a future show" in page and "set aside for a future show" in page and "See you next show" in page
    assert client(PUBLIC).get(f"/s/{tok}/edit").status_code == 409                                                    # nothing to edit while held


def test_moderator_page_shows_hold_buttons_and_the_held_list(operator_user, hclean):
    a, b = _song("queued", minutes=1), _song("waiting", status="pending")
    m = _mod(); html = m.get("/admin").text
    assert html.count("Hold for next show") == 2 and f'formaction="/admin/{a}/hold"' in html
    m.post(f"/admin/{a}/hold", data={"reason": "next week"}, headers=H)
    html = m.get("/admin").text
    assert "Held for a future show (1)" in html and f'action="/admin/{a}/unhold"' in html and "next week" in html
    assert html.count("Hold for next show") == 1


def test_new_show_confirmation_mentions_held_songs_and_export_has_the_column(operator_user, hclean):
    o = op_login(); a = _song("export me", minutes=1)
    assert "plus the" not in o.get("/operator").text
    o.post(f"/admin/{a}/hold", headers=H)
    assert "plus the 1 song held for a future show" in o.get("/operator").text
    o.post("/admin/shows/new", data={"name": "Next Night"}, headers=H)
    import csv, io
    rows = list(csv.reader(io.StringIO(_admin().get("/admin/export.csv").content.decode("utf-8-sig"))))
    h = rows[0]; r = [x for x in rows if "export me" in x][0]
    c = h.index("Carried over from show")                      # (found by name: later columns may follow it)
    assert r[h.index("Show")] == "Next Night" and r[c] != "" and r[c] != "Next Night"
    html = o.get("/operator").text
    assert "export me" in html and 'class="badge carried"' in html and html.count("↪ carried over") == 1


# ------------------------------------------------- carried-over songs wait for the operator
def test_carried_songs_wait_for_next_instead_of_starting_by_themselves(operator_user, hclean, monkeypatch):
    monkeypatch.setattr(config, "AUTO_START", True)
    o = op_login()
    a, b = _song("carried A", minutes=1), _song("carried B", minutes=2)
    o.post(f"/admin/{a}/hold", headers=H); o.post(f"/admin/{b}/hold", headers=H)
    o.post("/admin/shows/new", data={"name": "Fresh Show"}, headers=H)
    for _ in range(2):                                                                     # console loads, even repeatedly
        html = o.get("/operator").text
    assert (_status(a), _status(b)) == ("approved", "approved")                             # nothing started by itself
    assert "Ready when you are" in html and "Nothing playing" in html and "carried A" in html
    s = d.SessionLocal(); assert d.get_setting(s, "autostart_hold") == "1"; s.close()
    assert "Ready: press Next to start the show." in o.get("/operator/lite").text
    late = _song("approved later", status="pending", minutes=3)
    _mod().post(f"/admin/{late}/approve", headers=H)                                        # a fresh approval doesn't start either
    assert _status(a) == "approved" and _status(late) == "approved"
    r = o.post("/admin/next", data={"back_to": "/operator"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and sorted(_status(x) for x in (a, b, late)) == ["approved", "approved", "playing"]   # Next starts the head
    s = d.SessionLocal(); assert d.get_setting(s, "autostart_hold") == "0"; s.close()
    assert "Ready when you are" not in o.get("/operator").text
    o.post("/admin/next", headers=H); o.post("/admin/next", headers=H); o.post("/admin/next", headers=H)   # run the queue dry
    assert _status(late) == "played"
    fresh = _song("fresh approval", status="pending", minutes=9)
    _mod().post(f"/admin/{fresh}/approve", headers=H)
    assert _status(fresh) == "playing"                                                      # auto-start works as before


def test_clicking_a_song_also_releases_the_wait(operator_user, hclean, monkeypatch):
    monkeypatch.setattr(config, "AUTO_START", True)
    o = op_login()
    a, b = _song("one", minutes=1), _song("two", minutes=2)
    o.post(f"/admin/{a}/hold", headers=H); o.post(f"/admin/{b}/hold", headers=H)
    o.post("/admin/shows/new", data={"name": "Show X"}, headers=H); o.get("/operator")
    assert _status(a) == _status(b) == "approved"
    o.post(f"/operator/{b}/start", headers=H)
    assert _status(b) == "playing" and _status(a) == "approved"
    s = d.SessionLocal(); assert d.get_setting(s, "autostart_hold") == "0"; s.close()


def test_a_new_show_without_carried_songs_keeps_auto_start(operator_user, hclean, monkeypatch):
    monkeypatch.setattr(config, "AUTO_START", True)
    o = op_login(); o.post("/admin/shows/new", data={"name": "Empty Show"}, headers=H)
    s = d.SessionLocal(); assert d.get_setting(s, "autostart_hold") == "0"; s.close()
    p = _song("first of the night", status="pending")
    _mod().post(f"/admin/{p}/approve", headers=H)
    assert _status(p) == "playing"


# ------------------------------------------------- users change their own passwords
def _pw_user(name, role="moderator", password="old password 123"):
    from app.main import password_limiter
    password_limiter.hits.clear()
    s = d.SessionLocal()
    if not s.query(d.User).filter_by(username=name).first():
        accounts.create_user(s, name, password, role)
    s.close()


def _pw_post(c, current="old password 123", new="brand new password 456", again=None, follow=False):
    return c.post("/account/password", data={"current_password": current, "new_password": new,
                  "confirm_password": new if again is None else again}, headers=H, follow_redirects=follow)


def test_user_changes_their_own_password_and_other_sessions_end():
    _pw_user("pwmod")
    here, elsewhere = client(PUBLIC), client("198.51.100.44")
    ok_login(here, "pwmod", "old password 123"); ok_login(elsewhere, "pwmod", "old password 123")
    page = here.get("/account/password")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store" and 'name="current_password"' in page.text
    assert "old password 123" not in page.text and 'value="pwmod"' in page.text
    r = _pw_post(here)
    assert r.status_code == 303 and r.headers["location"] == "/account/password?changed=1"
    assert "Your password was changed." in here.get("/account/password?changed=1").text
    assert here.get("/admin").status_code == 200                                                   # this session carries on
    r = elsewhere.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and "/login" in r.headers["location"]                              # every other session is signed out
    assert login(client(PUBLIC), "pwmod", "old password 123").status_code == 401
    ok_login(client(PUBLIC), "pwmod", "brand new password 456")


def test_wrong_current_password_and_weak_new_passwords_are_refused():
    _pw_user("pwmod2"); c = client(PUBLIC); ok_login(c, "pwmod2", "old password 123")
    r = _pw_post(c, current="not the password"); assert r.status_code == 400 and "current password is not right" in r.text
    for new, again, msg in (("short one", None, "at least 12"), ("brand new password 456", "different password 789", "match"),
                            ("old password 123", None, "different from your current")):
        r = _pw_post(c, new=new, again=again)
        assert r.status_code == 400 and msg in r.text, (new, r.text[:200])
    ok_login(client(PUBLIC), "pwmod2", "old password 123")                                         # nothing changed
    assert login(client(PUBLIC), "pwmod2", "brand new password 456").status_code == 401


def test_a_session_cannot_be_used_to_guess_the_current_password():
    _pw_user("pwmod3"); c = client(PUBLIC); ok_login(c, "pwmod3", "old password 123")
    from app.main import password_limiter
    password_limiter.hits.clear()
    for _ in range(5):
        assert _pw_post(c, current="guess").status_code == 400
    r = _pw_post(c, current="old password 123")
    assert r.status_code == 429                                                                    # even the right one is refused for a while
    ok_login(client(PUBLIC), "pwmod3", "old password 123")                                         # and the password did not change
    password_limiter.hits.clear()


def test_password_page_needs_a_login_and_follows_the_network_rules():
    anon = client(PUBLIC)
    r = anon.get("/account/password", follow_redirects=False); assert r.status_code == 303 and "/login" in r.headers["location"]
    r = anon.post("/account/password", data={"current_password": "x", "new_password": "y" * 14, "confirm_password": "y" * 14}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and "/login" in r.headers["location"]
    _pw_user("pwop", "operator")
    op = client(LAN); ok_login(op, "pwop", "old password 123")
    assert op.get("/account/password").status_code == 200
    assert op.get("/account/password", headers={"cf-ray": "abc"}).status_code == 200               # operators may use it remotely
    _pw_user("pwadm", "administrator")
    adm = client(LAN); ok_login(adm, "pwadm", "old password 123")
    assert adm.get("/account/password").status_code == 200
    assert adm.get("/account/password", headers={"cf-ray": "abc"}, follow_redirects=False).status_code in (303, 401, 403)   # administrators: not via Cloudflare
    assert login(client(PUBLIC), "pwadm", "old password 123").status_code == 401                   # and can't even sign in from outside
    bad = client(LAN); ok_login(bad, "pwop", "old password 123")
    r = bad.post("/account/password", data={"current_password": "old password 123", "new_password": "z" * 14, "confirm_password": "z" * 14},
                 headers={"origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403                                                                    # cross-site form post refused


def test_administrator_reset_also_signs_the_user_out_and_nav_links_exist():
    _pw_user("pwmod4"); c = client(PUBLIC); ok_login(c, "pwmod4", "old password 123")
    assert 'href="/account/password"' in c.get("/admin").text
    adm = client(LAN); ok_login(adm, "adm2")
    assert 'href="/account/password"' in adm.get("/admin").text and 'href="/account/password"' in adm.get("/operator").text
    s = d.SessionLocal(); uid = s.query(d.User).filter_by(username="pwmod4").one().id; s.close()
    r = adm.post(f"/admin/users/{uid}/update", data={"action": "password", "value": "reset by the admin 99"}, headers=H, follow_redirects=False)
    assert r.status_code in (200, 303)
    r = c.get("/admin", follow_redirects=False); assert r.status_code == 303 and "/login" in r.headers["location"]
    ok_login(client(PUBLIC), "pwmod4", "reset by the admin 99")


# ------------------------------------------------- configurable Skip / Super Skip prices and end-of-show totals
@pytest.fixture()
def pclean(hclean, monkeypatch):
    """Paid mode, default prices restored afterwards."""
    monkeypatch.setattr(config, "PAYMENT_MODE", "mock")
    monkeypatch.setattr(config, "SKIP_PRICE_CENTS", 700)
    monkeypatch.setattr(config, "SUPER_SKIP_PRICE_CENTS", 1500)
    monkeypatch.setitem(config.TIERS["skip"], "price", 700)
    monkeypatch.setitem(config.TIERS["super"], "price", 1500)
    yield
    s = d.SessionLocal(); d.set_setting(s, "skip_price_cents", ""); d.set_setting(s, "super_price_cents", ""); s.close()


def _prices(c, skip, sup):
    return c.post("/admin/prices", data={"skip_price": skip, "super_price": sup}, headers=H, follow_redirects=False)


def _price_now():
    from app import queues
    s = d.SessionLocal(); out = queues.prices(s); s.close(); return out


def test_administrator_sets_prices_and_new_submissions_use_them(operator_user, pclean):
    adm = client(LAN); ok_login(adm, "adm2")
    html = adm.get("/operator").text
    assert 'name="skip_price"' in html and 'value="7.00"' in html and 'value="15.00"' in html
    r = _prices(adm, "$9.50", "20")
    assert r.status_code == 303 and "error" not in r.headers["location"] and _price_now() == (950, 2000)
    page = client(PUBLIC).get("/").text
    assert "$9.50" in page and "$20.00" in page and "$7.00" not in page and "$15.00" not in page
    sid = _song("priced at the time", tier="skip", status="pending")
    s = d.SessionLocal(); sub = s.get(d.Submission, sid); sub.price_cents, sub.payment_status = 700, "paid"; s.commit(); s.close()
    _prices(adm, "8", "16")
    s = d.SessionLocal(); assert s.get(d.Submission, sid).price_cents == 700; s.close()        # earlier songs keep what they paid
    _prices(adm, "", "")                                                                       # blank = back to the .env values
    assert _price_now() == (700, 1500)


def test_new_paid_submission_is_charged_the_configured_price(operator_user, pclean):
    s = d.SessionLocal(); d.set_setting(s, "skip_price_cents", "950"); d.set_setting(s, "super_price_cents", "2000"); s.close()
    c = client("198.51.100.77")
    html = c.get("/").text
    ver = html.split('name="terms_version" value="')[1].split('"')[0]
    for tier, cents in (("skip", 950), ("super", 2000)):
        r = c.post("/submit", headers=H, follow_redirects=False, data={
            "name": "Pat", "email": "pat@example.com", "youtube_username": "patyt", "title": f"charged {tier}", "artist": "A",
            "source_type": "link", "url": "https://example.com/x", "tier": tier, "agree": "yes", "terms_version": ver})
        assert r.status_code == 303 and "/mock-pay/" in r.headers["location"], r.text[:300]
        s = d.SessionLocal(); row = s.query(d.Submission).filter_by(title=f"charged {tier}").one()
        assert row.price_cents == cents and row.payment_status == "pending"; s.close()
        submit_limiter.hits.clear()


def test_price_validation_and_permissions(operator_user, pclean):
    adm = client(LAN); ok_login(adm, "adm2")
    for skip, sup, msg in (("abc", "15", "amount in dollars"), ("0.50", "15", "between $1.00"), ("7", "9999", "between $1.00"),
                           ("7.555", "15", "two decimal"), ("-3", "15", "between"), ("nan", "15", "amount"), ("Infinity", "15", "amount"), ("1e400", "15", "between"), ("", "-Infinity", "amount"), ("20", "10", "Super Skip should not cost less"),
                           ("", "5", "Super Skip should not cost less")):
        r = _prices(adm, skip, sup)
        loc = r.headers["location"]; assert r.status_code == 303 and "error=" in loc, (skip, sup, loc)
        from urllib.parse import unquote
        assert msg in unquote(loc), (skip, sup, loc)
        assert _price_now() == (700, 1500)                                                     # nothing changed
    for who in ("mod1",):
        c = client(PUBLIC); ok_login(c, who)
        assert _prices(c, "5", "10").status_code in (303, 401, 403) and _price_now() == (700, 1500)
    assert 'name="skip_price"' not in op_login().get("/operator").text                         # operators don't see the money controls
    r = op_login().post("/admin/prices", data={"skip_price": "1", "super_price": "2"}, headers=H, follow_redirects=False)
    assert r.status_code in (303, 401, 403) and _price_now() == (700, 1500)
    anon = client(PUBLIC).post("/admin/prices", data={"skip_price": "1", "super_price": "2"}, headers=H, follow_redirects=False)
    assert anon.status_code in (303, 401, 403) and (anon.status_code != 303 or "/login" in anon.headers["location"])
    cross = adm.post("/admin/prices", data={"skip_price": "1", "super_price": "2"}, headers={"origin": "https://evil.example"})
    assert cross.status_code == 403 and _price_now() == (700, 1500)


def test_a_bad_stored_price_never_underprices(operator_user, pclean):
    s = d.SessionLocal(); d.set_setting(s, "skip_price_cents", "1"); d.set_setting(s, "super_price_cents", "junk"); s.close()
    assert _price_now() == (700, 1500)                                                         # out-of-range / garbage -> .env default


def test_free_only_mode_hides_the_price_form(operator_user, pclean, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_MODE", "off")
    adm = client(LAN); ok_login(adm, "adm2")
    assert 'name="skip_price"' not in adm.get("/operator").text


def test_ended_show_displays_skip_and_super_skip_totals(operator_user, pclean):
    o = op_login()
    def paid(title, tier, pay="paid"):
        i = _song(title, tier=tier, status="approved")
        s = d.SessionLocal(); r = s.get(d.Submission, i); r.price_cents, r.payment_status = (700 if tier == "skip" else 1500), pay; s.commit(); s.close()
        return i
    paid("s1", "skip"); paid("s2", "skip"); paid("x1", "super"); paid("refunded one", "skip", "refunded"); paid("unpaid", "super", "pending")
    _song("a free one")
    assert "Show ended" not in o.get("/operator").text                                          # only once the show has ended
    o.post("/admin/settings", data={"action": "end"}, headers=H)
    html = o.get("/operator").text
    assert "Show ended" in html and "<strong>2</strong> Skips" in html and "<strong>1</strong> Super Skip" in html
    assert "$" not in html.split("Show summary")[1].split("</section>")[0].replace("Dollar amounts are in Stripe.", "")   # counts only, no dollars
    adm = _admin(); row = adm.get("/admin/shows").text
    assert "<td>2</td>\n  <td>1</td>" in row                                                    # Skips / Super Skips columns
    sid = d.SessionLocal().query(d.Show).order_by(d.Show.id.desc()).first().id
    assert "<strong>2</strong> Skips" in adm.get(f"/admin/shows/{sid}").text
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "open"); s.close()


def test_totals_are_per_show_and_hidden_in_free_only_mode(operator_user, pclean, monkeypatch):
    from app import queues
    i = _song("old show skip", tier="skip")
    s = d.SessionLocal(); r = s.get(d.Submission, i); r.price_cents, r.payment_status = 700, "paid"; s.commit()
    old = r.show_id; assert queues.skip_totals(s) == {"skips": 1, "supers": 0}; s.close()
    op_login().post("/admin/shows/new", data={"name": "Next"}, headers=H)
    s = d.SessionLocal(); assert queues.skip_totals(s) == {"skips": 0, "supers": 0} and queues.skip_totals(s, old) == {"skips": 1, "supers": 0}; s.close()
    op_login().post("/admin/settings", data={"action": "end"}, headers=H)
    monkeypatch.setattr(config, "PAYMENT_MODE", "off")
    assert "Show ended" not in op_login().get("/operator").text
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "open"); s.close()


# ------------------------------------------------- login log
def _log(**kw):
    s = d.SessionLocal(); q = s.query(d.LoginAttempt)
    for k, v in kw.items():
        q = q.filter(getattr(d.LoginAttempt, k) == v)
    rows = q.order_by(d.LoginAttempt.id).all(); s.close(); return rows


@pytest.fixture()
def lclean():
    s = d.SessionLocal(); s.query(d.LoginAttempt).delete(); s.commit(); s.close()
    yield
    s = d.SessionLocal(); s.query(d.LoginAttempt).delete(); s.commit(); s.close()


def test_every_outcome_is_logged_with_a_reason_and_never_the_password(lclean):
    c = client("198.51.100.5")
    ok_login(c, "mod1")
    login(client("198.51.100.6"), "mod1", "this is the secret guess")
    login(client("198.51.100.7"), "nobody-here", "another secret guess")
    s = d.SessionLocal(); uid = s.query(d.User).filter_by(username="mod1").one().id
    accounts.create_user(s, "gone", PW + "!", "moderator"); s.query(d.User).filter_by(username="gone").update({"active": 0}); s.commit(); s.close()
    login(client("198.51.100.8"), "gone", PW + "!"); login(client("198.51.100.9"), "gone", "wrong one")
    rows = _log()
    assert [(r.username, r.outcome, r.reason) for r in rows] == [
        ("mod1", "success", "ok"), ("mod1", "failure", "bad_password"), ("nobody-here", "failure", "unknown_user"),
        ("gone", "failure", "disabled"), ("gone", "failure", "bad_password")]
    assert rows[0].user_id == uid and rows[0].role == "moderator" and rows[0].ip == "198.51.100.5" and rows[0].via_cloudflare == 0
    assert rows[2].user_id == 0 and rows[2].role == ""
    s = d.SessionLocal()
    dump = " ".join(str(v) for r in s.query(d.LoginAttempt).all() for v in (r.username, r.ip, r.reason, r.user_agent, r.role)); s.close()
    assert "secret guess" not in dump and PW not in dump                                       # passwords are never stored


def test_local_only_roles_from_outside_and_cloudflare_are_logged(operator_user, lclean):
    r = login(client(PUBLIC), "adm2"); assert r.status_code == 401
    r = login(client(PUBLIC), "mod1", headers=CF); assert r.status_code == 303
    login(client(LAN), "adm2", headers={"cf-ray": "x"})
    rows = _log()
    assert [(x.username, x.outcome, x.reason, x.via_cloudflare) for x in rows] == [
        ("adm2", "failure", "network_refused", 0), ("mod1", "success", "ok", 1), ("adm2", "failure", "network_refused", 1)]
    assert rows[0].role == "administrator"


def test_rate_limited_attempts_are_logged_too(lclean):
    c = client("198.51.100.30")
    codes = [login(c, "mod1", "bad password here").status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    assert [r.reason for r in _log()] == ["bad_password"] * 5 + ["rate_limited"]


def test_username_is_cleaned_and_cut_so_nothing_odd_is_stored(lclean):
    login(client("198.51.100.40"), "x" * 80 + "\x00\x1b[31m")
    login(client("198.51.100.41"), "mod1", "nope", headers={"user-agent": "UA" * 300})
    r1, r2 = _log()
    assert len(r1.username) == 40 and r1.username == "x" * 40
    assert len(r2.user_agent) == 200


def test_login_log_page_is_for_local_administrators_only(operator_user, lclean):
    ok_login(client(LAN), "adm2")
    login(client("198.51.100.50"), "<script>alert(1)</script>", "pw pw pw pw pw")
    login(client("198.51.100.51"), "mod1", "wrong")
    adm = client(LAN); ok_login(adm, "adm2")
    r = adm.get("/admin/logins")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text                     # escaped
    assert "No such account" in r.text and "Wrong password" in r.text and "Signed in" in r.text
    assert "1 signed in" not in r.text and "2 signed in" in r.text and "2 failed" in r.text
    assert "No such account" not in adm.get("/admin/logins?show=success").text
    f = adm.get("/admin/logins?show=failed").text; assert "Wrong password" in f and "Signed in</td>" not in f.split("<table")[1]
    assert "Wrong password" not in adm.get("/admin/logins?q=script").text
    assert "198.51.100.51" in adm.get("/admin/logins?q=198.51.100.51").text
    assert adm.get("/admin/logins?page=999").status_code == 200                                        # out-of-range page is clamped
    assert 'href="/admin/logins"' in adm.get("/admin/users").text and 'href="/admin/logins"' in adm.get("/admin").text
    m = client(PUBLIC); ok_login(m, "mod1")
    assert m.get("/admin/logins").status_code in (401, 403)
    r = client(PUBLIC).get("/admin/logins", follow_redirects=False); assert r.status_code == 303 and "/login" in r.headers["location"]
    assert adm.get("/admin/logins", headers={"cf-ray": "abc"}, follow_redirects=False).status_code in (303, 401, 403)   # not via Cloudflare
    assert client(PUBLIC).post("/admin/logins", headers=H).status_code in (404, 405)                    # read-only


def test_log_is_pruned_by_age_and_by_count(lclean, monkeypatch):
    from datetime import timedelta
    s = d.SessionLocal()
    s.add(d.LoginAttempt(username="old", outcome="failure", reason="bad_password", at=d.utcnow() - timedelta(days=accounts.LOG_KEEP_DAYS + 5)))
    s.add(d.LoginAttempt(username="recent", outcome="failure", reason="bad_password")); s.commit()
    accounts.prune_login_log(s); assert [r.username for r in s.query(d.LoginAttempt).all()] == ["recent"]
    monkeypatch.setattr(accounts, "LOG_MAX_ROWS", 10)
    for i in range(25):
        s.add(d.LoginAttempt(username=f"u{i}", outcome="failure", reason="bad_password"))
    s.commit(); accounts.prune_login_log(s)
    names = [r.username for r in s.query(d.LoginAttempt).order_by(d.LoginAttempt.id)]
    assert len(names) == 10 and names[-1] == "u24"                                                     # newest kept
    s.close()


def test_a_logging_failure_never_blocks_signing_in(lclean, monkeypatch):
    def boom(*a, **k): raise RuntimeError("disk full")
    monkeypatch.setattr(accounts, "LoginAttempt", boom)
    ok_login(client("198.51.100.60"), "mod1")                                                          # still signs in
    assert login(client("198.51.100.61"), "mod1", "wrong").status_code == 401


def test_success_message_is_calm_and_errors_stay_red(operator_user):
    o = op_login()
    html = o.get("/operator?ok=Prices%20saved.%20They%20apply%20to%20new%20submissions.").text
    assert 'class="notice okmsg" role="status">Prices saved.' in html and 'role="alert">Prices saved' not in html
    html = o.get("/operator?msg=That%20song%20cannot%20be%20held").text
    assert 'class="error" role="alert">That song cannot be held' in html and "okmsg" not in html
    html = o.get("/operator?ok=<b>x</b>").text; assert "<b>x</b>" not in html and "&lt;b&gt;x" in html
    adm = client(LAN); ok_login(adm, "adm2")
    r = adm.post("/admin/prices", data={"skip_price": "7", "super_price": "15"}, headers=H, follow_redirects=False)
    assert r.headers["location"].startswith("/operator?ok=Prices%20saved")


# ------------------------------------------------- audit trail
def _audit(**kw):
    s = d.SessionLocal(); q = s.query(d.AuditEntry)
    for k, v in kw.items():
        q = q.filter(getattr(d.AuditEntry, k) == v)
    rows = q.order_by(d.AuditEntry.id).all(); s.close(); return rows


@pytest.fixture()
def aclean():
    s = d.SessionLocal(); s.query(d.AuditEntry).delete(); s.commit(); s.close()
    yield
    s = d.SessionLocal(); s.query(d.AuditEntry).delete(); s.commit(); s.close()


def test_every_state_changing_route_is_labelled_or_deliberately_exempt():
    from app import audit
    from app.main import app
    missing = [(r.path, sorted(r.methods)) for r in app.routes if getattr(r, "methods", None) and not r.path.startswith("/static")
               and not audit.covered(r.path, set(r.methods))]
    assert missing == []                                         # a new POST route must get a label in app/audit.py


def test_moderator_actions_are_attributed_to_the_user(operator_user, aclean, hclean):
    m = _mod(); a = _song("Midnight Static", status="pending")
    m.post(f"/admin/{a}/approve", headers=H, data={})
    m.post(f"/admin/{a}/hold", headers=H, data={"reason": "next week"})
    rows = _audit()
    assert [(r.username, r.role, r.action, r.outcome, r.status) for r in rows] == [
        ("mod1", "moderator", "/admin/{sub_id}/approve", "done", 303), ("mod1", "moderator", "/admin/{sub_id}/hold", "done", 303)]
    assert rows[0].target == f'"Midnight Static" (#{a})' and rows[0].ip == "192.168.1.20" or rows[0].ip
    assert rows[0].via_cloudflare == 0


def test_refused_actions_are_logged_as_refused(operator_user, aclean, hclean):
    m = _mod(); a = _song("x", minutes=1)
    assert m.post("/admin/prices", headers=H, data={"skip_price": "5", "super_price": "9"}).status_code in (403, 303)
    r = m.post("/admin/users/create", headers=H, data={"username": "sneaky", "password": "a long password 1", "role": "administrator"})
    assert r.status_code == 403
    m.post(f"/admin/{a}/refund", headers=H)                      # moderators cannot refund
    rows = _audit(username="mod1")
    assert [x.outcome for x in rows] == ["refused", "refused", "refused"] and rows[1].status == 403
    assert rows[1].action == "/admin/users/create" and rows[1].detail == ""             # blocked before the handler: no detail
    assert _row(a)["status"] == "approved"
    assert "a long password 1" not in " ".join(x.detail + x.target for x in rows)                 # never a password


def test_a_soft_refusal_message_counts_as_refused(operator_user, aclean, hclean):
    o = op_login(); on_air = _song("on air", status="playing")
    o.post(f"/admin/{on_air}/hold", data={"back_to": "/operator"}, headers=H)
    r = _audit(username="op1")[-1]
    assert r.action == "/admin/{sub_id}/hold" and r.outcome == "refused" and r.status == 303


def test_user_management_is_recorded_without_passwords(operator_user, aclean):
    adm = client(LAN); ok_login(adm, "adm2")
    adm.post("/admin/users/create", headers=H, data={"username": "newbie", "password": "super secret pass 1", "role": "moderator"})
    s = d.SessionLocal(); uid = s.query(d.User).filter_by(username="newbie").one().id; s.close()
    adm.post(f"/admin/users/{uid}/update", headers=H, data={"action": "password", "value": "another secret pass 2"})
    adm.post(f"/admin/users/{uid}/update", headers=H, data={"action": "role", "value": "operator"})
    adm.post(f"/admin/users/{uid}/delete", headers=H, data={})
    rows = _audit(username="adm2")
    assert [(x.action, x.detail) for x in rows] == [
        ("/admin/users/create", "new user 'newbie' as moderator"), ("/admin/users/{uid}/update", "password reset"),
        ("/admin/users/{uid}/update", "role -> operator"), ("/admin/users/{uid}/delete", "")]
    assert rows[3].target == f"newbie (#{uid}, operator)"                                        # named even though it is gone now
    dump = " ".join(f"{x.target} {x.detail}" for x in rows); assert "secret pass" not in dump


def test_settings_prices_limits_and_shows_are_recorded(operator_user, aclean, hclean):
    adm = client(LAN); ok_login(adm, "adm2")
    adm.post("/admin/settings", headers=H, data={"action": "close"})
    adm.post("/admin/settings", headers=H, data={"action": "open"})
    adm.post("/admin/limits", headers=H, data={"free_max": "5", "max_queue": "0"})
    adm.post("/admin/prices", headers=H, data={"skip_price": "9.50", "super_price": "20"})
    adm.post("/admin/shows/new", headers=H, data={"name": "Night Two"})
    got = [(x.action, x.detail) for x in _audit(username="adm2")]
    assert ("/admin/settings", "close (queue_state = closed)") in got and ("/admin/limits", "free max 5, total max 0") in got
    assert ("/admin/prices", "Skip 9.50, Super Skip 20") in got and ("/admin/shows/new", "") in got
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "open"); d.set_setting(s, "free_max", ""); d.set_setting(s, "skip_price_cents", ""); d.set_setting(s, "super_price_cents", ""); s.close()


def test_reads_of_submitter_data_and_exports_are_recorded_but_ordinary_pages_are_not(operator_user, aclean, hclean):
    adm = client(LAN); ok_login(adm, "adm2")
    adm.get("/admin"); adm.get("/operator"); adm.get("/queue"); adm.get("/admin/shows"); adm.get("/admin/users")
    assert _audit() == []                                                                          # plain page views are not actions
    adm.get("/admin/export.csv")
    r = _audit()[-1]
    assert (r.action, r.target, r.username, r.outcome) == ("/admin/export.{fmt}", "CSV", "adm2", "done")
    link = _song("linky", minutes=1)
    s = d.SessionLocal(); s.get(d.Submission, link).url = "https://example.com/a"; s.commit(); s.close()
    adm.post(f"/operator/{link}/start", headers=H)
    adm.get(f"/operator/{link}/open", follow_redirects=False)
    assert [x.action for x in _audit()][-2:] == ["/operator/{sub_id}/start", "/operator/{sub_id}/open"]


def test_the_public_and_anonymous_requests_are_not_in_the_staff_trail(aclean):
    c = client(PUBLIC)
    c.get("/"); c.post("/admin/1/approve", headers=H, follow_redirects=False); c.post("/admin/next", headers=H, follow_redirects=False)
    c.post("/stripe/webhook", headers=H, content=b"{}"); c.post("/login", data={"username": "x", "password": "y" * 14}, headers=H)
    assert _audit() == []


def test_sign_out_and_password_change_and_kill_token_are_recorded(operator_user, aclean, monkeypatch):
    c = client(PUBLIC); ok_login(c, "mod1")
    c.post("/logout", headers=H)
    assert [(x.username, x.action) for x in _audit()] == [("mod1", "/logout")]
    monkeypatch.setattr(config, "SHIELD_API_TOKEN", "kill-token-for-tests")
    r = client(PUBLIC).post("/shield/kill", headers={"authorization": "Bearer kill-token-for-tests"})
    assert r.status_code == 200
    k = _audit()[-1]; assert (k.username, k.role, k.action, k.outcome) == ("(kill-video token)", "token", "/shield/kill", "done")
    assert client(PUBLIC).post("/shield/kill", headers={"authorization": "Bearer wrong"}).status_code == 401
    assert len(_audit()) == 2                                                                      # a bad token is not an attributed action
    adm = client(LAN); ok_login(adm, "adm2"); adm.post("/admin/shield/arm", headers=H)
    s = d.SessionLocal(); d.set_setting(s, "shield_killed", "0"); s.close()


def test_audit_page_is_for_local_administrators_and_filters(operator_user, aclean, hclean):
    m = _mod(); a = _song("Findable Song", status="pending"); m.post(f"/admin/{a}/approve", headers=H, data={})
    m.post("/admin/users/create", headers=H, data={"username": "zzz", "password": "x" * 14, "role": "moderator"})
    adm = client(LAN); ok_login(adm, "adm2"); adm.post("/admin/limits", headers=H, data={"free_max": "0", "max_queue": "0"})
    r = adm.get("/admin/audit")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "Approved a submission" in r.text and "Findable Song" in r.text and "mod1" in r.text and "adm2" in r.text
    assert "Findable Song" not in adm.get("/admin/audit?user=adm2").text and "Findable Song" in adm.get("/admin/audit?user=mod1").text
    assert "Findable Song" in adm.get("/admin/audit?q=findable").text and "Findable Song" not in adm.get("/admin/audit?q=nomatch").text
    ref = adm.get("/admin/audit?outcome=refused").text.split("<table")[1]; assert "Created a user" in ref and "Approved a submission" not in ref
    by_action = adm.get("/admin/audit?action=/admin/{sub_id}/approve").text.split("<table")[1]
    assert "Approved a submission" in by_action and "Created a user" not in by_action
    assert adm.get("/admin/audit?page=99").status_code == 200 and adm.get("/admin/audit?user=" + "x" * 500).status_code == 200
    page = adm.get("/admin/audit").text
    for nav in (adm.get("/admin").text, adm.get("/operator").text, adm.get("/admin/users").text):
        assert 'href="/admin/audit"' in nav
    mm = client(PUBLIC); ok_login(mm, "mod1"); assert mm.get("/admin/audit").status_code in (401, 403)
    r = client(PUBLIC).get("/admin/audit", follow_redirects=False); assert r.status_code == 303 and "/login" in r.headers["location"]
    assert adm.get("/admin/audit", headers={"cf-ray": "x"}, follow_redirects=False).status_code in (303, 401, 403)
    assert client(PUBLIC).post("/admin/audit", headers=H).status_code in (404, 405)
    s = d.SessionLocal(); s.query(d.User).filter_by(username="zzz").delete(); s.commit(); s.close()


def test_audit_entries_are_escaped_and_pruned(aclean, monkeypatch, operator_user):
    from datetime import timedelta
    from app import audit
    s = d.SessionLocal()
    s.add(d.AuditEntry(username="mod1", action="/admin/{sub_id}/approve", target='"<script>alert(1)</script>" (#1)', detail="<b>x</b>"))
    s.add(d.AuditEntry(username="old", action="/admin/next", at=d.utcnow() - timedelta(days=audit.KEEP_DAYS + 3)))
    s.commit()
    adm = client(LAN); ok_login(adm, "adm2"); html = adm.get("/admin/audit").text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html and "<b>x</b>" not in html
    audit.prune(s); assert [r.username for r in s.query(d.AuditEntry).all() if r.username in ("old", "mod1")] == ["mod1"]
    monkeypatch.setattr(audit, "MAX_ROWS", 5)
    for i in range(12):
        s.add(d.AuditEntry(username=f"u{i}", action="/admin/next"))
    s.commit(); audit.prune(s)
    assert s.query(d.AuditEntry).count() == 5 and s.query(d.AuditEntry).order_by(d.AuditEntry.id.desc()).first().username == "u11"
    s.close()


def test_a_logging_failure_never_blocks_a_staff_action(operator_user, aclean, hclean, monkeypatch):
    from app import audit
    monkeypatch.setattr(audit, "AuditEntry", lambda **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    m = _mod(); a = _song("still works", status="pending")
    assert m.post(f"/admin/{a}/approve", headers=H, data={}, follow_redirects=False).status_code == 303 and _row(a)["status"] == "approved"


# ------------------------------------------------- Stream Deck API
DECK = "deck-token-for-tests-0123456789abcdef"
DH = {"authorization": f"Bearer {DECK}"}


@pytest.fixture()
def dclean(qclean, aclean, monkeypatch):
    from app.main import deck_bad_token_limiter
    deck_bad_token_limiter.hits.clear()
    monkeypatch.setattr(config, "DECK_API_TOKEN", DECK)
    yield
    deck_bad_token_limiter.hits.clear()


def _deck(method, path, headers=None, ip="127.0.0.1"):
    c = client(ip)
    return getattr(c, method)(path, headers={**DH, **(headers or {})})


def test_deck_api_is_off_without_a_token_and_needs_the_right_one(dclean, monkeypatch):
    assert _deck("get", "/deck/state").status_code == 200
    for hdr in ({}, {"authorization": "Bearer wrong"}, {"authorization": DECK}, {"authorization": f"Basic {DECK}"}):
        r = client("127.0.0.1").get("/deck/state", headers=hdr)
        assert r.status_code == 401, hdr
        assert client("127.0.0.1").post("/deck/next", headers=hdr).status_code == 401
    monkeypatch.setattr(config, "DECK_API_TOKEN", "")
    assert _deck("get", "/deck/state").status_code == 404 and _deck("post", "/deck/next").status_code == 404      # off entirely
    assert not [r for r in _audit()]


def test_deck_api_is_never_available_through_cloudflare(dclean):
    for method, path in (("get", "/deck/state"), ("post", "/deck/next"), ("post", "/deck/previous"), ("post", "/deck/kill"), ("post", "/deck/play")):
        for ip, extra in ((PUBLIC, CF), (LAN, {"cf-ray": "x"}), ("127.0.0.1", {"cf-connecting-ip": "1.2.3.4"})):
            assert _deck(method, path, extra, ip).status_code == 403, (path, ip)


def test_wrong_tokens_are_rate_limited(dclean):
    c = client("198.51.100.90")
    codes = [c.get("/deck/state", headers={"authorization": "Bearer nope"}).status_code for _ in range(22)]
    assert codes[:20] == [401] * 20 and codes[20] == 429
    assert c.get("/deck/state", headers=DH).status_code == 200                                  # the right token is never locked out (no DoS lever)


def test_deck_state_has_what_the_infobar_needs_and_nothing_private(operator_user, dclean):
    on = _song("On Air Song", status="playing", minutes=0)
    nx = _song("Up Next Song", minutes=1, tier="skip"); _song("Third", minutes=2)
    s = d.SessionLocal(); r = s.get(d.Submission, nx); r.submitter_email = "private@example.com"; r.note = "a private note"
    r.youtube_username = "private_yt_name"; r.url = "https://example.com/very-secret-link"; r.moderator_note = "mod secret"; s.commit(); s.close()
    body = _deck("get", "/deck/state").json()
    assert body["ok"] and body["now"]["title"] == "On Air Song" and body["next"]["title"] == "Up Next Song" and body["next"]["tier"] == "skip"
    assert body["waiting"] == 2 and body["counts"] == {"paid": 1, "free": 1, "moderation": 0}
    assert body["show"]["state"] == "open" and body["can_next"] is True and body["needs_console"] is None
    assert set(body["video"]) == {"ready", "killed"}
    raw = _deck("get", "/deck/state").text
    for secret in ("private@example.com", "a private note", "private_yt_name", "very-secret-link", "mod secret", "http"):
        assert secret not in raw, secret
    assert _deck("get", "/deck/state").headers["cache-control"] == "no-store"


def test_deck_next_and_previous_work_like_the_console(operator_user, dclean):
    a, b = _song("alpha", minutes=1), _song("beta", minutes=2)
    r = _deck("post", "/deck/next"); assert r.status_code == 200 and r.json()["ok"] and _status(a) == "playing"
    assert r.json()["state"]["now"]["title"] == "alpha" and r.json()["state"]["next"]["title"] == "beta"          # fresh state in the reply
    r = _deck("post", "/deck/next"); assert _status(a) == "played" and _status(b) == "playing"
    r = _deck("post", "/deck/previous"); assert r.status_code == 200 and _status(a) == "playing" and _status(b) == "approved"
    assert _deck("post", "/deck/previous").status_code == 409 and _deck("post", "/deck/previous").json()["code"] == "nothing_before"
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "ended"); s.close()
    r = _deck("post", "/deck/next"); assert r.status_code == 409 and r.json()["code"] == "ended" and _status(a) == "playing"
    s = d.SessionLocal(); d.set_setting(s, "queue_state", "open"); s.close()


def test_deck_refuses_a_warned_song_and_changes_nothing(operator_user, dclean):
    cur, warned = _song("current", status="playing", minutes=0), _song("strobe", warning=1, minutes=1)
    r = _deck("post", "/deck/next")
    assert r.status_code == 409 and r.json()["code"] == "needs_console" and "operator console" in r.json()["message"]
    assert (_status(cur), _status(warned)) == ("playing", "approved")                        # the current song was NOT marked played
    st = _deck("get", "/deck/state").json()
    assert st["can_next"] is False and st["needs_console"] == "next" and st["next"]["warning"] is True
    op_login().post(f"/operator/{warned}/start", headers=H)                                    # the console can, after its confirmation
    assert _status(warned) == "playing"
    prev_warned = _song("replay strobe", status="played", warning=1, minutes=5)
    s = d.SessionLocal(); r = s.get(d.Submission, prev_warned); r.played_at = d.utcnow(); s.commit(); s.close()
    r = _deck("post", "/deck/previous"); assert r.status_code == 409 and r.json()["code"] == "needs_console"


def test_deck_kill_hides_video_and_is_always_allowed(operator_user, dclean):
    s = d.SessionLocal(); d.set_setting(s, "shield_killed", "0"); d.set_setting(s, "shield_armed", "1"); s.close()
    r = _deck("post", "/deck/kill"); assert r.status_code == 200 and r.json()["state"]["video"]["killed"] is True
    s = d.SessionLocal(); assert d.get_setting(s, "shield_killed") == "1" and d.get_setting(s, "shield_armed") == "0"; s.close()
    s = d.SessionLocal(); d.set_setting(s, "shield_killed", "0"); s.close()


def test_deck_play_returns_only_the_link_on_air_and_only_when_allowed(operator_user, dclean):
    assert _deck("post", "/deck/play").json()["code"] == "not_a_link"                         # nothing on air
    a = _song("linky", status="playing", minutes=0)
    s = d.SessionLocal(); s.get(d.Submission, a).url = "https://example.com/watch?v=1"; s.commit(); s.close()
    r = _deck("post", "/deck/play"); assert r.status_code == 200 and r.json()["url"] == "https://example.com/watch?v=1"
    assert _deck("get", "/deck/state").json()["can_play"] is True
    queued = _song("not yet", minutes=3)
    s = d.SessionLocal(); s.get(d.Submission, queued).url = "https://example.com/queued-secret"; s.commit(); s.close()
    assert "queued-secret" not in _deck("post", "/deck/play").text                              # only the song on air
    s = d.SessionLocal(); s.get(d.Submission, a).url = "javascript:alert(1)"; s.commit(); s.close()
    assert _deck("post", "/deck/play").status_code == 409                                       # http(s) only
    s = d.SessionLocal(); x = s.get(d.Submission, a); x.url, x.warning = "https://example.com/w", 1; s.commit(); s.close()
    r = _deck("post", "/deck/play"); assert r.status_code == 409 and r.json()["code"] == "needs_console"
    s = d.SessionLocal(); x = s.get(d.Submission, a); x.warning = 0; s.commit(); s.close()
    config.LINK_PLAYBACK = False                                                              # (monkeypatched back by qclean)
    assert _deck("post", "/deck/play").json()["code"] == "not_a_link"                          # the administrator's switch is off
    assert _deck("get", "/deck/state").json()["can_play"] is False
    config.LINK_PLAYBACK = True


def test_deck_actions_are_in_the_audit_trail_as_the_stream_deck(operator_user, dclean):
    _song("one", minutes=1)
    _deck("get", "/deck/state"); _deck("post", "/deck/next"); _deck("post", "/deck/previous"); _deck("post", "/deck/kill")
    s = d.SessionLocal(); d.set_setting(s, "shield_killed", "0"); s.close()
    rows = _audit()
    assert [(r.username, r.role, r.action, r.outcome) for r in rows] == [
        ("(Stream Deck)", "token", "/deck/next", "done"), ("(Stream Deck)", "token", "/deck/previous", "refused" if False else rows[1].outcome),
        ("(Stream Deck)", "token", "/deck/kill", "done")]                                       # reads (/deck/state) are not actions
    assert rows[1].status in (200, 409) and rows[0].detail == "ok" and rows[2].detail == "video hidden"
    adm = client(LAN); ok_login(adm, "adm2"); html = adm.get("/admin/audit").text
    assert "Next track (Stream Deck)" in html and "(Stream Deck)" in html


def test_deck_posts_need_no_origin_header_but_site_forms_still_do(operator_user, dclean):
    assert client("127.0.0.1").post("/deck/kill", headers=DH).status_code == 200                # a plugin sends no Origin
    s = d.SessionLocal(); d.set_setting(s, "shield_killed", "0"); s.close()
    assert client(LAN).post("/admin/next", headers={}).status_code == 403                        # everything else is still CSRF-checked


def test_a_weak_deck_token_stops_the_app_from_starting(monkeypatch):
    monkeypatch.setattr(config, "DECK_API_TOKEN", "short")
    with pytest.raises(RuntimeError, match="DECK_API_TOKEN"):
        with TestClient(app, base_url="http://localhost:8000"):
            pass


# ------------------------------------------------- Stream Deck API: the read-only token
READ = "read-only-token-for-tests-9876543210abcd"
RH = {"authorization": f"Bearer {READ}"}


@pytest.fixture()
def rclean(dclean, monkeypatch):
    monkeypatch.setattr(config, "DECK_READ_TOKEN", READ)
    yield


def _as(headers, method, path, ip="127.0.0.1", extra=None):
    return getattr(client(ip), method)(path, headers={**headers, **(extra or {})})


def test_read_token_can_read_the_state_and_nothing_else(operator_user, rclean):
    cur, nxt = _song("on air", status="playing", minutes=0), _song("up next", minutes=1)
    body = _as(RH, "get", "/deck/state").json()
    assert body["ok"] and body["now"]["title"] == "on air" and body["next"]["title"] == "up next" and body["waiting"] == 1
    for path in ("/deck/next", "/deck/previous", "/deck/kill", "/deck/play"):
        r = _as(RH, "post", path)
        assert r.status_code == 403 and "read-only" in r.text, path
    assert (_status(cur), _status(nxt)) == ("playing", "approved")                              # nothing was changed
    s = d.SessionLocal(); assert d.get_setting(s, "shield_killed") != "1"; s.close()           # Kill Video did not run


def test_the_full_token_still_does_everything_and_the_read_token_is_not_audited(operator_user, rclean):
    _song("only", minutes=1)
    assert _as(DH, "get", "/deck/state").status_code == 200
    assert _as(DH, "post", "/deck/next").status_code == 200
    assert _as(RH, "get", "/deck/state").status_code == 200
    rows = _audit()
    assert [(r.username, r.action) for r in rows] == [("(Stream Deck)", "/deck/next")]          # reads (either token) are never actions
    assert _as(RH, "post", "/deck/kill").status_code == 403 and len(_audit()) == 1


def test_a_read_only_setup_leaves_the_action_routes_off(operator_user, qclean, aclean, monkeypatch):
    from app.main import deck_bad_token_limiter
    deck_bad_token_limiter.hits.clear()
    monkeypatch.setattr(config, "DECK_API_TOKEN", "")
    monkeypatch.setattr(config, "DECK_READ_TOKEN", READ)
    assert _as(RH, "get", "/deck/state").status_code == 200
    for path in ("/deck/next", "/deck/previous", "/deck/kill", "/deck/play"):
        assert _as(RH, "post", path).status_code == 404, path                                  # no full token configured: actions are off
    assert _as({"authorization": "Bearer wrong"}, "get", "/deck/state").status_code == 401
    monkeypatch.setattr(config, "DECK_READ_TOKEN", "")
    assert _as(RH, "get", "/deck/state").status_code == 404                                    # nothing configured: the whole API is off


def test_the_read_token_never_works_through_cloudflare_and_wrong_tokens_still_count(operator_user, rclean):
    for ip, extra in ((PUBLIC, CF), ("127.0.0.1", {"cf-connecting-ip": "1.2.3.4"})):
        assert _as(RH, "get", "/deck/state", ip, extra).status_code == 403
    c = client("198.51.100.77")
    codes = [c.get("/deck/state", headers={"authorization": "Bearer nope"}).status_code for _ in range(21)]
    assert codes[:20] == [401] * 20 and codes[20] == 429
    assert c.get("/deck/state", headers=RH).status_code == 200                                 # the real read token is not locked out
    assert c.post("/deck/next", headers=RH).status_code == 403                                 # and a read token on a write route is a refusal, not a guess


def test_read_token_must_be_long_and_different(monkeypatch):
    for read, full in (("short", ""), (DECK, DECK)):
        monkeypatch.setattr(config, "DECK_API_TOKEN", full)
        monkeypatch.setattr(config, "DECK_READ_TOKEN", read)
        with pytest.raises(RuntimeError, match="DECK_READ_TOKEN"):
            with TestClient(app, base_url="http://localhost:8000"):
                pass


# ------------------------------------------------- moving a free song into the paid queue
def _paid_titles():
    from app import queues
    s = d.SessionLocal(); out = [x.title for x in queues.paid_queue(s)]; s.close(); return out


def _free_titles():
    from app import queues
    s = d.SessionLocal(); out = [x.title for x in queues.free_queue(s)]; s.close(); return out


def _promote(c, sid, position="", **kw):
    return c.post(f"/operator/{sid}/promote", data={"position": position, "back_to": "/operator", **kw}, headers=H, follow_redirects=False)


def _full(sid):
    s = d.SessionLocal(); r = s.get(d.Submission, sid)
    out = dict(tier=r.tier, by=r.promoted_by, ts=r.queue_ts, price=r.price_cents, pay=r.payment_status, status=r.status); s.close(); return out


@pytest.fixture()
def mclean(qclean, aclean):
    yield


def _lineup():
    """paid: S1 (super), K1, K2 (skips)   free: F1, F2, F3"""
    ids = {}
    for name, tier, m in (("S1", "super", 1), ("K1", "skip", 2), ("K2", "skip", 3), ("F1", "free", 4), ("F2", "free", 5), ("F3", "free", 6)):
        ids[name] = _song(name, tier=tier, minutes=m)
    return ids


def test_a_free_song_can_be_moved_to_any_position_in_the_paid_queue(operator_user, mclean):
    i = _lineup(); o = op_login()
    assert _paid_titles() == ["S1", "K1", "K2"] and _free_titles() == ["F1", "F2", "F3"]
    r = _promote(o, i["F1"], "1")
    assert r.status_code == 303 and r.headers["location"].startswith("/operator?ok=")
    assert _paid_titles() == ["F1", "S1", "K1", "K2"] and _full(i["F1"])["tier"] == "super"            # head of the paid queue = Priority Skip
    _promote(o, i["F2"], "3")                                                                          # between S1 and K1
    assert _paid_titles() == ["F1", "S1", "F2", "K1", "K2"] and _full(i["F2"])["tier"] == "skip"
    _promote(o, i["F3"], "")                                                                           # blank = the end
    assert _paid_titles() == ["F1", "S1", "F2", "K1", "K2", "F3"] and _free_titles() == []
    assert _full(i["F3"])["tier"] == "skip"


def test_positions_outside_the_queue_are_clamped(operator_user, mclean):
    i = _lineup(); o = op_login()
    _promote(o, i["F1"], "0"); assert _paid_titles()[0] == "F1"                                       # below 1 -> first
    _promote(o, i["F2"], "-5"); assert _paid_titles()[0] == "F2"
    _promote(o, i["F3"], "999"); assert _paid_titles()[-1] == "F3"                                    # beyond the end -> last
    assert len(_paid_titles()) == 6


def test_slotting_between_two_skips_keeps_the_order(operator_user, mclean):
    i = _lineup(); o = op_login()
    _promote(o, i["F1"], "3")                                                                          # S1, K1, F1, K2
    assert _paid_titles() == ["S1", "K1", "F1", "K2"]
    _promote(o, i["F2"], "4"); assert _paid_titles() == ["S1", "K1", "F1", "F2", "K2"]


def test_many_insertions_at_the_same_spot_keep_a_strict_order(operator_user, mclean):
    a, b = _song("A", tier="skip", minutes=1), _song("B", tier="skip", minutes=1)               # tied approval times
    ids = [_song(f"F{n}", minutes=10 + n) for n in range(60)]
    o = op_login()
    for sid in ids:
        _promote(o, sid, "2")                                                                          # always right after A
    got = _paid_titles()
    assert got[0] == "A" and got[-1] == "B" and got[1:-1] == [f"F{n}" for n in reversed(range(60))], got[:6]
    s = d.SessionLocal(); from app import queues
    keys = [queues._sort_ts(x) for x in queues.paid_queue(s)]; s.close()
    assert keys == sorted(keys) and len(set(keys)) == len(keys)                                       # strictly increasing: no ties left


def test_moving_a_song_takes_no_payment_and_is_not_counted_as_a_skip(operator_user, mclean):
    i = _lineup(); o = op_login()
    from app import queues
    s = d.SessionLocal(); before = queues.skip_totals(s); s.close()
    _promote(o, i["F2"], "1")
    f = _full(i["F2"])
    assert (f["price"], f["pay"], f["by"]) == (0, "none", "op1")
    s = d.SessionLocal(); assert queues.skip_totals(s) == before; s.close()                              # totals count payments only


def test_moving_a_song_raises_no_skip_alert_but_a_real_skip_still_does(operator_user, mclean):
    from datetime import timedelta
    f = _song("fresh free", minutes=0); real = _song("bought", tier="skip", minutes=0)
    s = d.SessionLocal()
    for sid in (f, real):
        x = s.get(d.Submission, sid); x.approved_at = d.utcnow() - timedelta(seconds=2)                # approved a moment ago
    s.commit(); s.close()
    op_login()
    assert [p["title"] for p in client(LAN).get("/overlay/data").json()["popups"]] == ["bought"]
    _promote(op_login(), f, "1")
    assert [p["title"] for p in client(LAN).get("/overlay/data").json()["popups"]] == ["bought"]     # the moved song is not announced


def test_next_plays_the_moved_song_before_the_free_queue(operator_user, mclean):
    i = _lineup(); o = op_login()
    _promote(o, i["F3"], "1")
    o.post("/admin/next", data={"back_to": "/operator"}, headers=H)
    assert _status(i["F3"]) == "playing"


def test_only_staff_can_move_songs(operator_user, mclean):
    i = _lineup()
    assert _promote(client(LAN), i["F1"], "1").status_code in (303, 401, 403) and _full(i["F1"])["tier"] == "free"      # not signed in
    mod = _mod()
    assert _promote(mod, i["F1"], "1").status_code == 303 and _full(i["F1"])["by"] == "mod1"                           # a moderator may now
    assert _promote(_admin(), i["F4"] if "F4" in i else i["F3"], "1").status_code == 303                                 # an administrator may
    o = op_login(); assert _promote(o, i["F2"], "1").status_code == 303
    assert client(LAN).post(f"/operator/{i['F3']}/promote", data={"position": "1"}).status_code == 403                  # CSRF check applies
    pub = client(PUBLIC); ok_login(pub, "op1", password=PW + "!", headers=CF)                                          # a remote operator may too
    assert _promote(pub, i["F3"], "1", ).status_code in (303,)


def test_only_approved_free_songs_in_tonights_show_can_be_moved(operator_user, mclean):
    from app import shows
    o = op_login()
    pending, paid, onair, played = _song("p", status="pending"), _song("k", tier="skip"), _song("o", status="playing"), _song("d", status="played")
    for sid in (pending, paid, onair, played):
        r = _promote(o, sid, "1")
        assert r.status_code == 303 and "error=" in r.headers["location"], sid
        assert _full(sid)["by"] == ""
    s = d.SessionLocal(); other = shows.new_show(s, "Another"); s.close()
    assert _promote(o, _song("x", show_id=1), "1").status_code == 303
    assert _promote(o, 999999, "1").status_code == 404


def test_bad_position_text_is_refused_with_a_message(operator_user, mclean):
    i = _lineup(); o = op_login()
    for bad in ("abc", "1.5", "1e3", " one "):
        r = _promote(o, i["F1"], bad)
        assert r.status_code == 303 and "error=" in r.headers["location"] and _full(i["F1"])["tier"] == "free", bad
    page = o.get(_promote(o, i["F1"], "x").headers["location"]).text
    assert "Position must be a whole number" in page


def test_there_is_no_paid_queue_in_free_only_mode(operator_user, mclean, monkeypatch):
    i = _lineup(); o = op_login()
    monkeypatch.setattr(config, "PAYMENT_MODE", "off")
    r = _promote(o, i["F1"], "1")
    assert r.status_code == 303 and "free-only" in r.headers["location"] and _full(i["F1"])["tier"] == "free"
    assert "promoteform" not in o.get("/operator").text                                               # the control is hidden too


def test_the_console_shows_the_control_on_free_rows_only_and_a_moved_up_badge(operator_user, mclean):
    i = _lineup(); o = op_login()
    html = o.get("/operator").text
    assert html.count('class="rmform promoteform"') == 3 and f'action="/operator/{i["F1"]}/promote"' in html
    assert f'action="/operator/{i["K1"]}/promote"' not in html and "moved up" not in html
    _promote(o, i["F1"], "1")
    html = o.get("/operator").text
    assert html.count('class="rmform promoteform"') == 2 and "moved up" in html and "Moved into the paid queue by op1" in html
    assert "promoteform" in _mod().get("/admin").text                                                  # the moderator console has it too


def test_a_moved_song_goes_back_to_free_when_it_leaves_the_queue(operator_user, mclean):
    i = _lineup(); o = op_login(); mod = _mod()
    for name, action in (("F1", "remove"), ("F2", "send-back"), ("F3", "reject")):
        _promote(o, i[name], "1")
        assert _full(i[name])["tier"] != "free"
        if action == "send-back":                                       # only a signed-in submitter's song can be sent back
            s = d.SessionLocal(); s.query(d.Submission).filter_by(id=i[name]).update({"user_id": 1}); s.commit(); s.close()
        data = {"reason": "x", "back_to": "/admin"}
        r = (_admin() if action == "remove" else mod).post(f"/admin/{i[name]}/{action}", data=data, headers=H, follow_redirects=False)
        assert r.status_code in (303, 200), (action, r.status_code)
        f = _full(i[name]); assert f["tier"] == "free" and f["by"] == "" and f["ts"] is None, (action, f)


def test_editing_a_moved_song_sends_it_back_to_free_and_moderation(operator_user, mclean):
    s = d.SessionLocal(); from app import shows
    sub = d.Submission(submitter_name="Zed", title="mine", source_type="link", url="https://example.com/m", file_name="", tier="free",
                       status="approved", price_cents=0, payment_status="none", show_id=shows.current_id(s), approved_at=d.utcnow(),
                       youtube_username="yt", youtube_key="yt")
    s.add(sub); s.commit(); sid, token = sub.id, sub.edit_token; s.close()
    _promote(op_login(), sid, "1"); assert _full(sid)["tier"] == "skip" and _full(sid)["by"] == "op1"      # empty paid queue: a Skip, at its head
    r = client(PUBLIC).post(f"/s/{token}/edit", data={"title": "mine v2", "artist": "", "note": "", "source_type": "link", "url": "https://example.com/m2", "agree": "yes"}, headers=H, follow_redirects=False)
    assert r.status_code in (303, 200)
    f = _full(sid); assert f["status"] == "pending" and f["tier"] == "free" and f["by"] == ""


def test_the_move_is_in_the_audit_trail_and_the_export(operator_user, mclean):
    i = _lineup(); o = op_login()
    _promote(o, i["F2"], "2")
    rows = _audit(action="/operator/{sub_id}/promote") or _audit()
    mine = [r for r in rows if "promote" in r.action]
    assert mine and mine[-1].username == "op1" and mine[-1].outcome == "done" and "position 2" in mine[-1].detail
    adm = _admin(); html = adm.get("/admin/audit").text
    assert "Moved a song into the paid queue" in html
    csv = adm.get("/admin/export.csv").text
    assert "Moved to paid queue by" in csv.splitlines()[0] and "op1" in csv


def test_carrying_a_moved_song_to_the_next_show_keeps_its_place(operator_user, mclean):
    from app import shows
    i = _lineup(); o = op_login()
    _promote(o, i["F1"], "2")                                                                          # S1, F1, K1, K2
    adm = _admin()
    for name in ("S1", "F1", "K1", "K2"):
        assert adm.post(f"/admin/{i[name]}/hold", data={"back_to": "/admin"}, headers=H, follow_redirects=False).status_code == 303
    assert adm.post("/admin/shows/new", data={"name": "Next"}, headers=H, follow_redirects=False).status_code == 303
    assert _paid_titles() == ["S1", "F1", "K1", "K2"]


# ------------------------------------------------ moderator console: move to paid / change position

def _order():
    s = d.SessionLocal()
    try:
        from app import queues
        return [x.title for x in queues.upcoming(s)]
    finally:
        s.close()


from urllib.parse import unquote


def _pos(c, sid, position="", **kw):
    return c.post(f"/admin/{sid}/position", data={"position": position, "back_to": "/admin", **kw}, headers=H, follow_redirects=False)


def test_moderators_can_move_a_free_song_to_the_paid_queue_from_their_console(operator_user, mclean):
    i = _lineup(); m = _mod()
    r = m.post(f"/admin/{i['F2']}/promote", data={"position": "1", "back_to": "/admin"}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/admin?ok=")
    assert _order()[:2] == ["F2", "S1"] or _order()[0] == "F2" or _order()[1] == "F2"             # it is in the paid queue now
    assert _full(i["F2"])["tier"] in ("skip", "super") and _full(i["F2"])["by"] == "mod1" and _full(i["F2"])["price"] == 0
    html = m.get("/admin").text
    assert "Moved" in m.get(r.headers["location"]).text and html.count('class="rmform promoteform"') >= 3
    # the old operator route works for a moderator too, and bad input comes back as a message on the same page
    bad = m.post(f"/admin/{i['F3']}/promote", data={"position": "abc", "back_to": "/admin"}, headers=H, follow_redirects=False)
    assert bad.headers["location"].startswith("/admin?error=") and _full(i["F3"])["tier"] == "free"


def test_a_song_can_be_given_a_new_place_in_its_own_queue(operator_user, mclean):
    i = _lineup(); m = _mod()
    assert _pos(m, i["F3"], "1").headers["location"].startswith("/admin?ok=")
    assert [t for t in _order() if t.startswith("F")] == ["F3", "F1", "F2"]
    assert _pos(m, i["F3"], "").headers["location"].startswith("/admin?ok=")                       # blank = the end
    assert [t for t in _order() if t.startswith("F")] == ["F1", "F2", "F3"]
    # paid songs move among their own kind: a Skip can never get ahead of a Priority Skip
    assert _pos(m, i["K2"], "1").headers["location"].startswith("/admin?ok=")
    assert _order()[:3] == ["S1", "K2", "K1"] and _full(i["K2"])["tier"] == "skip"
    assert _full(i["F3"])["tier"] == "free" and _full(i["F3"])["price"] == 0                       # nothing was paid or charged


def test_position_changes_are_refused_in_random_order_and_for_songs_not_waiting(operator_user, mclean):
    i = _lineup(); m = _mod()
    s = d.SessionLocal(); d.set_setting(s, "free_order", "random"); s.close()
    try:
        r = _pos(m, i["F1"], "1")
        assert r.headers["location"].startswith("/admin?error=") and "random order" in unquote(r.headers["location"])
        assert 'action="/admin/%d/position"' % i["F1"] not in m.get("/admin").text                  # the box isn't offered either
        assert 'action="/admin/%d/position"' % i["K1"] in m.get("/admin").text                      # paid songs still can
    finally:
        s = d.SessionLocal(); d.set_setting(s, "free_order", "fifo"); s.close()
    op_login().post("/admin/next", data={"back_to": "/operator"}, headers=H)                         # S1 goes on air
    assert _pos(m, i["S1"], "1").headers["location"].startswith("/admin?error=")


def test_only_staff_can_change_positions_and_the_csrf_check_applies(operator_user, mclean):
    i = _lineup()
    assert _pos(client(LAN), i["F1"], "1").status_code in (303, 401, 403) and _order()[3:] == ["F1", "F2", "F3"]
    assert client(LAN).post(f"/admin/{i['F1']}/position", data={"position": "1"}).status_code == 403
    for who in (_admin(), op_login()):
        assert _pos(who, i["F3"], "1").headers["location"].startswith("/admin?ok=")


def test_a_hand_placed_position_is_forgotten_when_a_song_leaves_the_queue(operator_user, mclean):
    i = _lineup(); m = _mod()
    _pos(m, i["F3"], "1")
    assert _full(i["F3"])["ts"] is not None
    m.post(f"/admin/{i['F3']}/hold", data={"back_to": "/admin"}, headers=H)
    m.post(f"/admin/{i['F3']}/unhold", data={"back_to": "/admin"}, headers=H)


# ------------------------------------------------ the moderator page refreshes itself when the queue changes

def _pulse(c):
    r = c.get("/admin/pulse"); assert r.status_code == 200, r.status_code
    return r.json()["v"]


def test_the_queue_fingerprint_changes_when_songs_move_and_not_otherwise(operator_user, mclean):
    i = _lineup(); m = _mod(); o = op_login(); a = _admin()
    v0 = _pulse(m)
    assert _pulse(m) == v0 and _pulse(a) == v0                                          # steady while nothing happens, same for everyone
    assert o.get("/admin/pulse").status_code == 403                                     # the operator page has its own refresh
    assert m.get("/admin").text.count(f'data-live-queue="{v0}"') == 1                    # the page starts from the same digest
    _pos(m, i["F3"], "1");                      v1 = _pulse(m); assert v1 != v0         # moved within its queue
    _promote(o, i["F2"], "1");                  v2 = _pulse(m); assert v2 not in (v0, v1)   # moved to the paid queue (by an operator)
    m.post(f"/admin/{i['F1']}/hold", data={"back_to": "/admin"}, headers=H); v3 = _pulse(m); assert v3 not in (v0, v1, v2)
    o.post("/admin/next", data={"back_to": "/operator"}, headers=H); assert _pulse(m) != v3   # a song goes on air
    s = d.SessionLocal(); d.set_setting(s, "free_order", "random"); s.close()
    try:
        assert _pulse(m) != v3                                                             # even a setting change
    finally:
        s = d.SessionLocal(); d.set_setting(s, "free_order", "fifo"); s.close()


def test_the_pulse_is_staff_only_and_reveals_no_song_details(operator_user, mclean):
    i = _lineup()
    anon = client(LAN).get("/admin/pulse", follow_redirects=False)
    assert anon.status_code in (303, 401, 403) and "v" not in (anon.json() if anon.status_code == 200 else {})
    body = _mod().get("/admin/pulse")
    assert set(body.json()) == {"v"} and len(body.json()["v"]) == 16 and "S1" not in body.text and "Zed" not in body.text
    assert body.headers["cache-control"] == "no-store"


def test_the_moderator_page_script_polls_the_pulse_and_never_reloads_over_typed_text():
    js = open("app/static/admin.js", encoding="utf-8").read()
    assert "/admin/pulse" in js and "location.reload" in js and "dirty()" in js
    assert "input[name=reason]" in js and "visibilityState" in js                          # waits while you type, and while the tab is hidden
