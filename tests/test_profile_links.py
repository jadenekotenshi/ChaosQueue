"""Social media links on a profile: named fields only take their own site, "other" fields refuse the plainly suspect."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import httpx, pytest
from app import db as d, erase, main, profile_links as pl
from test_erase import add, guest, song, user, PW          # noqa: F401
from test_linkfetch import H, c          # noqa: F401


@pytest.fixture(autouse=True)
def fresh(c, monkeypatch):
    main.links_limiter.hits.clear()
    monkeypatch.setattr(pl, "reputation", lambda h: {"bad.example.com": "bad", "gone.example.com": "missing", "slow.example.com": "unknown"}.get(h, "ok"))
    s = d.SessionLocal()
    for t in (d.Submission, d.AuditEntry): s.query(t).delete()
    s.query(d.User).filter(d.User.username != "admin").delete(); s.commit(); s.close()


@pytest.mark.parametrize("key,raw,want", [
    ("facebook", "facebook.com/some.band", "https://facebook.com/some.band"),
    ("facebook", "http://www.facebook.com/profile.php?id=1000123&ref=x", "https://www.facebook.com/profile.php?id=1000123"),
    ("suno", "https://suno.com/@me", "https://suno.com/@me"), ("x", "https://twitter.com/me?s=21", "https://twitter.com/me"),
    ("x", "X.com/me", "https://x.com/me"), ("bandlab", "https://www.bandlab.com/me", "https://www.bandlab.com/me"),
    ("bandcamp", "me.bandcamp.com", "https://me.bandcamp.com/"), ("bandcamp", "https://bandcamp.com/me", "https://bandcamp.com/me"),
    ("soundcloud", "https://on.soundcloud.com/abc", "https://on.soundcloud.com/abc"),
    ("instagram", " https://www.instagram.com/me/?igsh=1#x ", "https://www.instagram.com/me/")])
def test_real_profiles_are_accepted_and_tidied(key, raw, want):
    assert pl.check_site(key, raw) == want


@pytest.mark.parametrize("key,raw", [
    ("facebook", "https://facebook.com.evil.com/me"), ("facebook", "https://evil.com/facebook.com/me"), ("facebook", "https://facebook.com@evil.com/me"),
    ("facebook", "https://facebook.com/l.php?u=https://evil.com"), ("facebook", "https://facebook.com/%6c.php?u=https://evil.com"),
    ("facebook", "https://l.facebook.com/l.php?u=x"), ("facebook", "https://facebook.com"),
    ("facebook", "https://facebook.com/profile.php"), ("facebook", "https://instagram.com/me"), ("x", "https://x.com/i/redirect?url=https://evil.com"),
    ("x", "https://notx.com/me"), ("bandcamp", "https://bandcamp.com"), ("bandcamp", "https://a.b.bandcamp.com"), ("bandcamp", "https://me-bandcamp.com/"),
    ("soundcloud", "https://soundcloud.com:8443/me"), ("instagram", "javascript:alert(1)//instagram.com/me"), ("instagram", "https://inst\u0430gram.com/me"),
    ("instagram", "https://instagram.com\\@evil.com/me"), ("suno", 'https://suno.com/"onx=1'), ("suno", "@me"), ("suno", "https://suno.com/" + "a" * 400)])
def test_anything_else_is_refused(key, raw):
    with pytest.raises(ValueError): pl.check_site(key, raw)


@pytest.mark.parametrize("raw", ["https://example.com", "example.com/me?tab=music", "http://my-band.co.uk/", "https://linktr.ee/me", "https://www.youtube.com/@me",
                                 "https://discordantband.com"])
def test_ordinary_sites_pass_as_other(raw):
    assert pl.check_other(raw).startswith("http")


@pytest.mark.parametrize("raw", [
    "https://bit.ly/abc", "https://93.184.216.34/x", "https://[::1]/", "http://2130706433/", "https://localhost/x", "https://nas.local/x", "https://u:p@example.com/", "https://example.com:8080/",
    "https://example.com/setup.exe", "https://example.com/a.ZIP", "https://example.com/%61.apk", "https://example.com/go?u=https://evil.com",
    "https://example.com/go?u=https%253A%252F%252Fevil.com", "https://paypal-login.example.com", "https://face-book.com/", "https://xn--80ak6aa92e.com/",
    "ftp://example.com/", "data:text/html,x", "javascript:alert(1)", "https://bad.example.com", "https://gone.example.com", "https://slow.example.com"])
def test_plainly_suspect_sites_are_refused_as_other(raw):
    with pytest.raises(ValueError): pl.check_other(raw)


def test_reading_the_reputation_answer(monkeypatch):
    monkeypatch.undo()
    asked = []
    def answer(body, status=200):
        def get(url, params, **kw): asked.append(params); return httpx.Response(status, json=body, request=httpx.Request("GET", url))
        monkeypatch.setattr(pl.httpx, "get", get); return pl.reputation("a.example.com")
    ok = {"Status": 0, "Answer": [{"type": 5, "data": "x."}, {"type": 1, "data": "93.184.216.34"}]}
    assert answer(ok) == "ok" and asked == [{"name": "a.example.com", "type": "A"}]
    assert answer({"Status": 0, "Answer": [{"type": 1, "data": "0.0.0.0"}]}) == "bad"
    assert answer({"Status": 0, "Answer": [{"type": 1, "data": "192.168.1.1"}]}) == "bad"
    assert answer({"Status": 3}) == "missing" and answer({"Status": 2}) == "unknown" and answer({}, 500) == "unknown"
    def down(*a, **k): raise httpx.ConnectError("x")
    monkeypatch.setattr(pl.httpx, "get", down); assert pl.reputation("a.example.com") == "unknown"


def signed_in(guest, **kw):
    uid = user(**kw); guest.post("/login", data={"username": "zebrafish", "password": PW}, headers=H); return uid


def links(uid):
    s = d.SessionLocal(); v = pl.load(s.get(d.User, uid)); s.close(); return v


def test_saving_showing_and_clearing(c, guest):
    uid = signed_in(guest)
    r = guest.post("/my/links", data={"suno": "suno.com/@me", "other1": "https://example.com/me", "other1_label": "My <b>site</b>"}, headers=H)
    assert "Your links were saved" in r.text and links(uid) == {"suno": "https://suno.com/@me", "other1": "https://example.com/me", "other1_label": "My <b>site</b>"}
    song("pending", user_id=uid); page = c.get("/admin").text
    assert 'href="https://suno.com/@me"' in page and "My &lt;b&gt;site&lt;/b&gt; (example.com)" in page and "noopener noreferrer nofollow" in page
    assert "suno.com/@me" in c.get("/admin/users").text
    assert "suno.com/@me" not in guest.get("/queue").text and "suno.com/@me" not in c.get("/operator").text
    c.post(f"/admin/users/{uid}/update", data={"action": "links_clear"}, headers=H); assert links(uid) == {}


def test_one_bad_link_saves_nothing_and_keeps_what_was_typed(guest):
    uid = signed_in(guest)
    guest.post("/my/links", data={"suno": "suno.com/@old"}, headers=H)
    r = guest.post("/my/links", data={"suno": "suno.com/@new", "x": "https://evil.com/me", "other2": "https://bit.ly/a"}, headers=H)
    assert r.status_code == 400 and "suno.com/@new" in r.text and "https://evil.com/me" in r.text
    assert "This link isn&#39;t on X" in r.text and "shortened link" in r.text and links(uid) == {"suno": "https://suno.com/@old"}


def test_needs_a_login_and_only_changes_your_own(guest):
    assert guest.post("/my/links", data={"suno": "suno.com/@me"}, headers=H, follow_redirects=False).status_code == 303
    other = user("otter"); signed_in(guest); guest.post("/my/links", data={"suno": "suno.com/@me"}, headers=H); assert links(other) == {}


def test_erasing_a_person_removes_the_links(guest):
    uid = signed_in(guest); guest.post("/my/links", data={"suno": "suno.com/@me"}, headers=H)
    s = d.SessionLocal(); erase.erase(s, s.get(d.User, uid), []); s.close()
    s = d.SessionLocal(); assert not s.query(d.User).filter(d.User.links_json.contains("suno")).count(); s.close()


def test_lite_view_shows_the_submitters_links_as_text(c, guest):
    uid = signed_in(guest)
    guest.post("/my/links", data={"suno": "suno.com/@me", "facebook": "https://www.facebook.com/me/", "other1": "https://example.com/me", "other1_label": "Rude words"}, headers=H)
    sid = song("playing", user_id=uid); page = c.get("/operator/lite").text
    for text in ("Find the submitter online", "<strong>Suno</strong> suno.com/@me", "<strong>Facebook</strong> facebook.com/me<", "<li>example.com/me</li>"): assert text in page
    assert "Rude words" not in page and 'href="https://' not in page and "by a guest" not in page
    assert "suno.com" not in c.get("/operator/lite?info=0").text
    s = d.SessionLocal(); s.get(d.User, uid).links_json = ""; s.commit(); s.close()
    page = c.get("/operator/lite").text; assert "Now playing" in page and "litelinks" not in page          # an account without links: blank
    s = d.SessionLocal(); s.get(d.Submission, sid).user_id = 0; s.commit(); s.close()
    page = c.get("/operator/lite").text; assert "Submitted by a guest" in page and "Find the submitter" not in page
    assert "guest" not in c.get("/operator/lite?info=0").text


def test_lite_view_says_nothing_about_links_when_nothing_plays(c):
    page = c.get("/operator/lite").text
    assert "litelinks" not in page


def test_guests_are_encouraged_to_make_an_account(guest):
    page = guest.get("/").text
    assert "highly recommend creating an account" in page and "You don't have to" in page and 'href="/register"' in page
    signed_in(guest); assert "highly recommend" not in guest.get("/").text
