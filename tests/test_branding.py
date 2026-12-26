"""Another show's names, artwork and colors on the same code."""
import os
import re
import tempfile
from pathlib import Path

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery", PAYMENT_MODE="mock",
                  BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)

import pytest
from fastapi.testclient import TestClient

from app import branding, config, db as d, main, shows

H = {"Origin": "http://localhost:8000"}
PNG = b"\x89PNG\r\n\x1a\n" + b"mine"


@pytest.fixture(scope="module")
def c():
    with TestClient(main.app, base_url="http://localhost:8000", headers=H, client=("127.0.0.1", 5000)) as x:
        r = x.post("/login", data={"username": "admin", "password": "correct horse battery"}, follow_redirects=False)
        assert r.status_code == 303
        yield x


@pytest.fixture
def radar(monkeypatch, tmp_path):
    (tmp_path / "img").mkdir()
    monkeypatch.setattr(config, "BRAND_WORD", "Radar"); monkeypatch.setattr(config, "BRANDING_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SHIELD_PLAYER_TOKEN", "k" * 32)
    main.templates.env.cache.clear(); yield tmp_path; main.templates.env.cache.clear()


def song(title):
    s = d.SessionLocal(); x = d.Submission(submitter_name="ChaosFan", title=title, source_type="link", url="https://example.com/a",
                                           tier="free", status="approved", show_id=shows.current_id(s))
    s.add(x); s.commit(); s.close()


def test_pages_say_radar_but_songs_keep_their_words(c, radar):
    song("Chaos Reigns")
    for path in ("/", "/queue", "/admin", "/operator", "/operator/lite", "/admin/shield", "/admin/users", "/player?key=" + "k" * 32, "/overlay", "/privacy", "/terms"):
        r = c.get(path); t = r.text; assert r.status_code == 200 and "<title>" in t, path
        left = t.replace("Chaos Reigns", "").replace("ChaosFan", "").replace(config.SHOW_NAME, "").replace("chaos reigns", "")
        assert "Chaos" not in left, (path, re.findall(r".{30}Chaos.{30}", left)[:3])
    t = c.get("/admin").text
    assert "RadarShield" in t and "RadarVault" in t and "Chaos Reigns" in t and "ChaosFan" in t
    assert branding.text("ChaosShield x") == "RadarShield x"


def test_nothing_changes_by_default(c):
    t = c.get("/admin").text
    assert "ChaosShield" in t and "theme.css" not in t and c.get("/theme.css").status_code == 404
    assert c.get("/static/img/logo.png").content == (branding.STATIC / "img/logo.png").read_bytes()


def test_own_artwork_with_fallback(c, radar):
    (radar / "img/logo.png").write_bytes(PNG); (radar / "favicon.ico").write_bytes(b"icon"); (radar / "theme.css").write_text(":root{--acc:#0f0}")
    r = c.get("/static/img/logo.png"); assert r.content == PNG and r.headers["content-type"] == "image/png"
    assert c.get("/static/img/skip.png").content == (branding.STATIC / "img/skip.png").read_bytes()
    assert c.get("/favicon.ico").content == b"icon"
    css = c.get("/theme.css"); assert css.text == ":root{--acc:#0f0}" and css.headers["content-type"].startswith("text/css")
    for path in ("/", "/overlay", "/player?key=" + "k" * 32, "/operator/lite"):
        t = c.get(path).text; assert "/theme.css?v=" in t and t.index("/static/") < t.index("/theme.css")


def test_only_known_still_pictures_inside_the_folder(c, radar, tmp_path_factory, caplog):
    (radar / "img/logo.png").write_bytes(PNG + b"\0\0\0\x08acTL")           # animated
    (radar / "img/extra.png").write_bytes(PNG); (radar / "admin.js").write_text("alert(1)")
    secret = tmp_path_factory.mktemp("o") / "secret.png"; secret.write_bytes(b"secret"); (radar / "img/skip.png").symlink_to(secret)
    assert c.get("/static/img/logo.png").content == (branding.STATIC / "img/logo.png").read_bytes()
    assert c.get("/static/img/extra.png").status_code == 404
    assert c.get("/static/img/skip.png").content != b"secret"
    assert c.get("/static/img/..%2f..%2fadmin.js").status_code == 404 and "alert(1)" not in c.get("/static/admin.js").text
    with caplog.at_level("WARNING", "chaosqueue"):
        branding.check()
    assert "logo.png" in caplog.text and "extra.png" in caplog.text


@pytest.mark.parametrize("word", ["<b>", "Two Words", "{{x}}", "R" * 21])
def test_unusable_names_stop_the_start(monkeypatch, word):
    monkeypatch.setattr(config, "BRAND_WORD", word)
    with pytest.raises(RuntimeError):
        branding.check()


def test_a_banner_on_the_submit_page_only_if_the_show_has_one(c, radar):
    assert "showbanner" not in c.get("/").text and c.get("/static/img/banner.jpg").status_code == 404
    (radar / "img/banner.png").write_bytes(PNG + b"\0\0\0\x08acTL"); assert "showbanner" not in c.get("/").text     # animated
    (radar / "img/banner.png").write_bytes(PNG); assert "/static/img/banner.png?v=" in c.get("/").text
    (radar / "img/banner.jpg").write_bytes(b"\xff\xd8\xffjpg"); t = c.get("/").text
    assert t.count("showbanner") == 1 and "/static/img/banner.jpg?v=" in t and f'alt="{config.SHOW_NAME}"' in t
    r = c.get("/static/img/banner.jpg"); assert r.content.endswith(b"jpg") and r.headers["content-type"] == "image/jpeg"
    assert "showbanner" not in c.get("/queue").text
