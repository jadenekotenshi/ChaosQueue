import io, os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x"*40)
import pytest
from fastapi.testclient import TestClient
from app.main import app, login_limiter, submit_limiter

H = {"origin": "http://localhost:8000"}
MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\0" * 100


@pytest.fixture()
def c():
    login_limiter.hits.clear(); submit_limiter.hits.clear()
    with TestClient(app, base_url="http://localhost:8000") as c:
        yield c


def mod(c):
    assert c.post("/admin/login", data={"password": "correct horse battery"}, headers=H,
                  follow_redirects=False).status_code == 303


def sub(c, **kw):
    d = dict(name="Ann", email="a@b.c", title="T", artist="A", source_type="link",
             url="https://example.com/x", tier="free"); d.update(kw)
    return c.post("/submit", data=d, headers=H, follow_redirects=False)


def test_csrf_origin_required(c):
    assert c.post("/submit", data={}, headers={"origin": "https://evil.test"}).status_code == 403
    assert c.post("/submit", data={}).status_code == 403


def test_admin_requires_login(c):
    assert c.get("/admin", follow_redirects=False).status_code == 303
    assert c.get("/admin/export.csv", follow_redirects=False).status_code == 303
    assert c.get("/admin/file/1", follow_redirects=False).status_code == 303
    assert c.post("/admin/1/approve", headers=H, follow_redirects=False).status_code == 303


def test_login_rate_limit(c):
    codes = [c.post("/admin/login", data={"password": "no"}, headers=H).status_code for _ in range(7)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_rejects_bad_urls_and_files(c):
    assert sub(c, url="javascript:alert(1)").status_code == 400
    r = c.post("/submit", data=dict(name="A", source_type="file", tier="free"), headers=H,
               files={"audio": ("x.mp3", io.BytesIO(b"<html>not audio"), "audio/mpeg")})
    assert r.status_code == 400
    r = c.post("/submit", data=dict(name="A", source_type="file", tier="free"), headers=H,
               files={"audio": ("x.exe", io.BytesIO(MP3), "audio/mpeg")})
    assert r.status_code == 400


def test_headers(c):
    r = c.get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_xss_escaped(c):
    sub(c, title="<script>alert(1)</script>")
    mod(c)
    assert "<script>alert(1)" not in c.get("/admin").text


def test_full_flow_and_ordering_and_exports(c):
    ids = {}
    for tier in ("free", "skip", "super"):
        r = sub(c, tier=tier, title=tier, name=tier)
        loc = r.headers["location"]
        ids[tier] = int(loc.rsplit("/", 1)[1].split("?")[0])
        if tier != "free":
            assert "mock-pay" in loc
    # unpaid paid-tier cannot be approved
    mod(c)
    assert c.post(f"/admin/{ids['skip']}/approve", headers=H).status_code == 409
    for t in ("skip", "super"):
        assert c.post(f"/mock-pay/{ids[t]}", headers=H, follow_redirects=False).status_code == 303
    for t in ("free", "skip", "super"):   # approve free first so ordering isn't just FIFO
        assert c.post(f"/admin/{ids[t]}/approve", headers=H, follow_redirects=False).status_code == 303
    from app import queues, db as d
    s = d.SessionLocal()
    assert [x.tier for x in queues.paid_queue(s)] == ["super", "skip"]
    assert queues.next_up(s).tier == "super"
    s.close()
    for fmt, magic in (("csv", b"\xef\xbb\xbfID"), ("xlsx", b"PK"), ("ods", b"PK")):
        r = c.get(f"/admin/export.{fmt}")
        assert r.status_code == 200 and r.content.startswith(magic), fmt


def test_file_upload_roundtrip(c):
    r = c.post("/submit", data=dict(name="A", source_type="file", tier="free"), headers=H,
               files={"audio": ("../../evil.mp3", io.BytesIO(MP3), "audio/mpeg")}, follow_redirects=False)
    assert r.status_code == 303
    sid = int(r.headers["location"].rsplit("/", 1)[1])
    mod(c)
    assert c.get(f"/admin/file/{sid}").content == MP3
    assert not any(".." in f for f in os.listdir(os.environ["DATA_DIR"] + "/uploads"))


def test_cannot_view_others_submission(c):
    assert c.get("/submitted/1").status_code == 404


def test_overlay_public_and_private_data_not_leaked(c):
    sub(c, title="Hidden pending", name="Zed", email="zed@secret.test")
    assert "Hidden pending" not in c.get("/overlay/data").text   # pending is not shown
    mod(c)
    sid = int(sub(c, title="Shown", name="Yan", email="yan@secret.test").headers["location"].rsplit("/", 1)[1])
    assert c.post(f"/admin/{sid}/approve", headers=H, follow_redirects=False).status_code == 303
    anon = TestClient(app, base_url="http://localhost:8000")
    r = anon.get("/overlay/data")
    d = r.json()
    assert r.status_code == 200 and "Shown" in [x["title"] for x in [d["now"]] + d["next"]]
    assert "Hidden pending" not in r.text
    assert "secret.test" not in r.text and "example.com" not in r.text
    assert anon.get("/overlay").status_code == 200
