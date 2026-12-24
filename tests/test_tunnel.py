"""The public-access switch: an administrator shuts the public out (after a confirmation) and lets it back in (one
click); the app itself turns away Cloudflare traffic while it is off; the host helper reads and reports through
token-guarded routes that never work through Cloudflare."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app import config, db as d, tunnel
from app import main
from app.main import app

H = {"origin": "http://localhost:8000"}
PW = "correct horse battery"
CF = {"cf-connecting-ip": "203.0.113.9", "cf-ray": "abc-LHR"}
TOKEN = "t" * 32
AUTH = {"authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def c(monkeypatch):
    for lim in (main.login_limiter, main.user_login_limiter, main.tunnel_bad_token_limiter):
        lim.hits.clear()
    monkeypatch.setattr(config, "TUNNEL_CONTROL_TOKEN", TOKEN)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal(); tunnel.set_open(s, True); s.close()
        assert c.post("/login", data={"username": "admin", "password": PW}, headers=H, follow_redirects=False).status_code == 303
        yield c
        s = d.SessionLocal(); tunnel.set_open(s, True); s.close()


def shut(c, confirm="yes"):
    data = {"action": "disable"}
    if confirm is not None:
        data["confirm"] = confirm
    return c.post("/admin/public-access", data=data, headers=H, follow_redirects=False)


def turn_on(c):
    return c.post("/admin/public-access", data={"action": "enable"}, headers=H, follow_redirects=False)


def test_the_button_and_its_confirmation_dialog_are_on_the_administrator_page(c):
    page = c.get("/admin").text
    assert 'id="pubshut"' in page and "Shut down public access" in page
    assert '<dialog id="pubdialog"' in page and 'name="confirm" value="yes"' in page
    assert page.index('id="pubcancel"') < page.index('class="danger"')            # Cancel comes first and has the focus
    assert "autofocus" in page.split('id="pubcancel"')[1].split(">")[0]
    assert "tells us again later, so it is not lost" in page and "one click, with no confirmation" in page
    js = c.get("/static/admin.js").text
    assert "pubshut" in js and "showModal" in js and "dialog[open]" in js         # no reload under an open confirmation


def test_shutting_down_needs_the_confirmation_and_is_refused_without_it(c):
    r = shut(c, confirm=None)
    assert r.status_code == 303 and "error=" in r.headers["location"] and tunnel.is_open()
    assert shut(c, confirm="no").status_code == 303 and tunnel.is_open()
    r = shut(c)
    assert r.status_code == 303 and "ok=" in r.headers["location"] and not tunnel.is_open()


def test_when_off_the_button_is_red_and_says_so_and_turning_on_needs_no_confirmation(c):
    shut(c)
    page = c.get("/admin").text
    assert "PUBLIC ACCESS DISABLED" in page and "click to activate CloudFlare tunnel" in page
    assert 'id="pubshut"' not in page and 'name="action" value="enable"' in page
    assert ".pubaccess .pubbtn{background:#b3261e" in c.get("/static/style.css").text
    r = turn_on(c)
    assert r.status_code == 303 and tunnel.is_open()
    assert "PUBLIC ACCESS DISABLED" not in c.get("/admin").text


def test_only_administrators_see_or_use_the_switch(c):
    s = d.SessionLocal()
    for name, role in (("mod9", "moderator"), ("op9", "operator")):
        if not s.query(d.User).filter_by(username=name).first():
            from app import accounts
            accounts.create_user(s, name, "a long enough password 99", role)
    s.close()
    for name in ("mod9", "op9"):
        with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50001)) as u:
            assert u.post("/login", data={"username": name, "password": "a long enough password 99"}, headers=H,
                          follow_redirects=False).status_code == 303
            assert shut(u).status_code == 403 and turn_on(u).status_code == 403 and tunnel.is_open()
            assert "pubshut" not in u.get("/admin").text
    anon = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50002))
    assert shut(anon).status_code in (303, 401, 403) and tunnel.is_open()


def test_while_off_everything_that_came_through_cloudflare_gets_a_503_and_local_traffic_is_untouched(c):
    shut(c)
    for path in ("/", "/queue", "/login", "/s/whatever", "/static/style.css"):
        r = c.get(path, headers=CF)
        assert r.status_code == 503 and "Temporarily offline" in r.text and r.headers["retry-after"] == "120", path
        assert r.headers["cache-control"] == "no-store"
    assert c.post("/stripe/webhook", content=b"{}", headers=CF).status_code == 503      # Stripe retries a 503 later
    assert c.post("/submit", data={}, headers={**H, **CF}).status_code == 503
    for path in ("/", "/queue", "/admin"):
        assert c.get(path).status_code == 200                                           # this network is not affected
    turn_on(c)
    assert c.get("/queue", headers=CF).status_code == 200


def test_the_offline_page_has_no_dead_link(c):
    shut(c)
    page = c.get("/", headers=CF).text
    assert "<a class=\"pill\"" not in page and "Nothing you already sent has been lost" in page


def test_the_switch_survives_a_restart_because_it_lives_in_the_database(c):
    shut(c)
    s = d.SessionLocal()
    assert d.get_setting(s, "public_access") == "0"
    tunnel._cache["at"] = -1e9                                  # a fresh process has no cache
    tunnel._cache["on"] = True
    assert tunnel.is_open() is False
    s.close()


def test_the_switch_is_recorded_in_the_audit_trail(c):
    shut(c); turn_on(c)
    trail = c.get("/admin/audit").text
    assert "Turned public access off or on" in trail and "public access off" in trail and "public access on" in trail


def test_the_helper_routes_need_the_token_and_refuse_cloudflare(c, monkeypatch):
    anon = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50003))
    assert anon.get("/tunnel/state").status_code == 401
    assert anon.get("/tunnel/state", headers={"authorization": "Bearer " + "x" * 32}).status_code == 401
    assert anon.get("/tunnel/state", headers={**AUTH, **CF}).status_code == 403          # never through Cloudflare
    r = anon.get("/tunnel/state", headers=AUTH)
    assert r.status_code == 200 and r.json() == {"public_access": True} and r.headers["cache-control"] == "no-store"
    shut(c)
    assert anon.get("/tunnel/state", headers=AUTH).json() == {"public_access": False}
    assert r.text == '{"public_access":true}'                                          # the helper's shell match relies on this
    monkeypatch.setattr(config, "TUNNEL_CONTROL_TOKEN", "")
    assert anon.get("/tunnel/state", headers=AUTH).status_code == 404                  # off when no token is set


def test_bad_tokens_are_rate_limited(c):
    anon = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.9", 50004))
    codes = [anon.get("/tunnel/state", headers={"authorization": "Bearer nope"}).status_code for _ in range(25)]
    assert codes[0] == 401 and 429 in codes


def test_the_helper_reports_what_the_tunnel_is_doing_and_the_page_shows_it(c):
    anon = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50005))
    assert anon.post("/tunnel/ack", json={"running": True}).status_code == 401
    assert anon.post("/tunnel/ack", json={"running": "yes"}, headers=AUTH).status_code == 400
    assert anon.post("/tunnel/ack", content=b"nonsense", headers=AUTH).status_code == 400
    assert anon.post("/tunnel/ack", json={"running": True}, headers=AUTH).status_code == 200
    assert tunnel.helper_state() == "running"
    shut(c)                                                      # a new request forgets the old report
    assert tunnel.helper_state() == "unknown"
    page = c.get("/admin").text
    assert "PUBLIC ACCESS DISABLED" in page and "isn't reporting" in page
    anon.post("/tunnel/ack", json={"running": False}, headers=AUTH)
    assert "The tunnel is stopped" in c.get("/admin").text
    anon.post("/tunnel/ack", json={"running": True}, headers=AUTH)
    assert "still shutting down" in c.get("/admin").text


def test_the_tunnel_token_must_be_long_enough_and_different_from_the_deck_tokens(monkeypatch):
    monkeypatch.setattr(config, "TUNNEL_CONTROL_TOKEN", "short")
    with pytest.raises(RuntimeError, match="TUNNEL_CONTROL_TOKEN"):
        with TestClient(app, base_url="http://localhost:8000"):
            pass
    monkeypatch.setattr(config, "DECK_API_TOKEN", "d" * 30)
    monkeypatch.setattr(config, "TUNNEL_CONTROL_TOKEN", "d" * 30)
    with pytest.raises(RuntimeError, match="differ"):
        with TestClient(app, base_url="http://localhost:8000"):
            pass
