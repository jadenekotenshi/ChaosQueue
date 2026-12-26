"""Administrators from the internet: their own certificate as well as their password."""
import os
import tempfile

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery", PAYMENT_MODE="mock",
                  BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)

import pytest
from fastapi.testclient import TestClient

from app import accounts, config, db as d, main

KEY, FP, OTHER = "k" * 40, "ab" * 32, "cd" * 32
PW = "correct horse battery"


@pytest.fixture(scope="module")
def up():
    with TestClient(main.app, base_url="http://localhost:8000"):
        s = d.SessionLocal()
        accounts.create_user(s, "second", PW, "administrator"); accounts.create_user(s, "modder", PW, "moderator"); s.commit(); s.close()
        yield


@pytest.fixture
def allowed(up, monkeypatch, tmp_path):
    f = tmp_path / "allowed.txt"; f.write_text(f"# note\n\n{FP} admin laptop 2026-12-25\n{OTHER} second phone 2026-12-25\n")
    monkeypatch.setattr(config, "ADMIN_CERT_PROXY_KEY", KEY); monkeypatch.setattr(config, "ADMIN_CERTS_FILE", str(f))
    main.login_limiter.hits.clear() if hasattr(main, "login_limiter") else None
    main.user_login_limiter.hits.clear()
    return f


def web(fp=FP, key=KEY, **more):
    h = {"Origin": "http://localhost:8000", **more}
    if fp is not None: h["X-Client-Cert"] = fp
    if key is not None: h["X-Cert-Proxy-Key"] = key
    return TestClient(main.app, base_url="http://localhost:8000", headers=h, client=("203.0.113.9", 5000))


def login(c, user="admin", pw=PW): return c.post("/login", data={"username": user, "password": pw}, follow_redirects=False).status_code


def test_right_certificate_and_password(allowed):
    c = web(); assert login(c) == 303
    assert c.get("/admin/users").status_code == 200 and "With their certificate" in c.get("/admin/users").text
    assert login(web(fp=FP.upper())) == 303


def test_the_password_is_still_needed(allowed):
    assert login(web(), pw="wrong wrong wrong") == 401
    assert web().get("/admin/users", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("kw", [dict(fp=None), dict(fp=""), dict(fp="{http.request.tls.client.fingerprint}"), dict(fp="ee" * 32), dict(fp=OTHER), dict(fp=FP[:12]),
                                dict(key=None), dict(key=""), dict(key="k" * 39), {"CF-Ray": "1", "fp": None}])
def test_anything_else_is_refused(allowed, kw):
    assert login(web(**kw)) == 401


def test_a_stolen_cookie_is_useless_without_the_certificate(allowed):
    c = web(); assert login(c) == 303
    thief = web(fp=None); thief.cookies = c.cookies; assert thief.get("/admin/users").status_code == 403
    swapped = web(fp=OTHER); swapped.cookies = c.cookies; assert swapped.get("/admin/users").status_code == 403


def test_removing_the_line_locks_the_device_out_at_once(allowed):
    c = web(); assert login(c) == 303
    allowed.write_text(f"{OTHER} second phone 2026-12-25\n"); assert c.get("/admin/users").status_code == 403
    allowed.unlink(); assert c.get("/admin/users").status_code == 403


def test_off_unless_both_settings_are_there(allowed, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_CERT_PROXY_KEY", ""); assert login(web(key="")) == 401 and login(web()) == 401
    monkeypatch.setattr(config, "ADMIN_CERT_PROXY_KEY", KEY); monkeypatch.setattr(config, "ADMIN_CERTS_FILE", ""); assert login(web()) == 401


def test_everyone_else_is_unaffected(allowed):
    assert login(web(fp=None, key=None), "modder") == 303
    assert web(fp=None).get("/").status_code == 200
    local = TestClient(main.app, base_url="http://localhost:8000", headers={"Origin": "http://localhost:8000"}, client=("127.0.0.1", 5000))
    assert login(local) == 303


def test_short_keys_stop_the_start(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_CERT_PROXY_KEY", "short")
    with pytest.raises(ValueError): accounts.validate_certs()


def test_shutting_the_public_out_keeps_certificate_holders_in(allowed):
    from app import tunnel
    c = web(); assert login(c) == 303
    page = c.get("/admin").text; assert "except administrators with a certificate" in page and "Cloudflare tunnel off" not in page
    try:
        c.post("/admin/public-access", data={"action": "disable", "confirm": "yes"})
        assert web(fp=None).get("/").status_code == 503 and web(fp="ee" * 32).get("/login").status_code == 503
        assert web(key="wrong").get("/").status_code == 503
        page = c.get("/admin"); assert page.status_code == 200 and "click to let everyone back in" in page.text
        c.post("/admin/public-access", data={"action": "enable"}); assert web(fp=None).get("/").status_code == 200
    finally:
        s = d.SessionLocal(); tunnel.set_open(s, True); s.close()
