"""Google, Apple and Facebook sign-in: submitters only, matched by the provider's id, never by an unconfirmed address."""
import base64, json, os, tempfile, time
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
from urllib.parse import parse_qs, urlparse
import httpx, pytest
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from app import accounts, config, db as d, logmask, main, social
from app.main import app

H = {"origin": "http://localhost:8000"}
KEY = ec.generate_private_key(ec.SECP256R1())
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
ISS = {"google": "https://accounts.google.com", "apple": "https://appleid.apple.com"}
AUD = {"google": "gid", "apple": "com.example.web"}


def b64(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


@pytest.fixture()
def web(monkeypatch):
    for k, v in dict(GOOGLE_CLIENT_ID="gid", GOOGLE_CLIENT_SECRET="gsecret", FACEBOOK_APP_ID="fid", FACEBOOK_APP_SECRET="fsecret",
                     APPLE_CLIENT_ID="com.example.web", APPLE_TEAM_ID="TEAM", APPLE_KEY_ID="KEYID", APPLE_PRIVATE_KEY=PEM,
                     ALLOW_REGISTRATION=True, SMTP_HOST="").items():
        monkeypatch.setattr(config, k, v)
    for lim in (main.login_limiter, main.user_login_limiter, main.social_limiter, main.register_ip_limiter, main.password_limiter):
        lim.hits.clear()
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)):
        s = d.SessionLocal(); s.query(d.SocialIdentity).delete(); s.query(d.User).filter(d.User.username != "admin").delete(); s.commit(); s.close()
        yield Provider(monkeypatch)


class Provider:
    """Stands in for the three services: answers the token request with whatever person is set here."""
    def __init__(self, mp):
        self.calls, self.claims, self.nonce, self.status = [], {}, None, 200
        mp.setattr(httpx, "post", self.post); mp.setattr(httpx, "get", self.get)

    def post(self, url, data=None, **kw):
        self.calls.append((url, data))
        if isinstance(self.status, Exception): raise self.status
        if self.status != 200: return httpx.Response(self.status, json={"error": "invalid_grant"})
        if "facebook" in url: return httpx.Response(200, json={"access_token": "fbtok"})
        p = "apple" if "apple" in url else "google"
        c = {"iss": ISS[p], "aud": AUD[p], "exp": time.time() + 600, "nonce": self.nonce, **self.claims}
        return httpx.Response(200, json={"id_token": "x." + b64(json.dumps(c).encode()) + ".sig"})

    def get(self, url, params=None, headers=None, **kw):
        self.calls.append((url, params)); assert headers["Authorization"] == "Bearer fbtok"
        return httpx.Response(200, json=self.claims)


def browser(ip="203.0.113.50"):
    return TestClient(app, base_url="http://localhost:8000", client=(ip, 51000), follow_redirects=False)


def start(b, p, connect=False):
    r = b.get(f"/auth/{p}" + ("?connect=1" if connect else "")); assert r.status_code == 303, r.text
    return {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}


def signin(b, web, p="google", connect=False, state=None, apple_user="", **claims):
    q = start(b, p, connect); web.nonce, web.claims = q.get("nonce"), claims
    args = {"code": "c0de", "state": state or q["state"]}
    if p == "apple":
        return b.post("/auth/apple/callback", data={**args, "user": apple_user}, headers={"origin": "https://appleid.apple.com"})
    return b.get(f"/auth/{p}/callback", params=args)


def users():
    s = d.SessionLocal(); out = s.query(d.User).filter(d.User.username != "admin").order_by(d.User.id).all(); s.close(); return out


def make(name, role="submitter", **kw):
    s = d.SessionLocal(); u = accounts.create_user(s, name, "a long enough password 99", role)
    for k, v in kw.items(): setattr(u, k, v)
    s.commit(); s.close()


def pw_login(b, name):
    return b.post("/login", data={"username": name, "password": "a long enough password 99"}, headers=H)


ANN = dict(sub="g-1", email="ann@example.com", email_verified=True, name="Ann Lee")


def test_buttons_show_only_for_services_that_are_fully_set_up(web, monkeypatch):
    for page in ("/login", "/register"):
        t = browser().get(page).text
        assert all(f"Continue with {n}" in t for n in ("Google", "Apple", "Facebook"))
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", ""); monkeypatch.setattr(config, "FACEBOOK_APP_ID", "")
    monkeypatch.setattr(config, "FACEBOOK_APP_SECRET", "")
    t = browser().get("/login").text
    assert "Google" not in t.split("Continue with Apple")[0].split("</form>")[-1] and "/auth/facebook" not in t
    assert browser().get("/auth/google").status_code == 404 and browser().get("/auth/nonsense").status_code == 404
    assert social.startup_warnings() == ["Google sign-in is off: GOOGLE_CLIENT_SECRET not set"]
    monkeypatch.setattr(config, "APPLE_PRIVATE_KEY", "junk")
    assert "APPLE_PRIVATE_KEY could not be read" in " ".join(social.startup_warnings())


def test_google_creates_a_submitter_and_recognises_them_next_time_even_with_a_new_address(web):
    b = browser(); r = signin(b, web, **ANN)
    assert r.headers["location"] == "/my?note=welcome" and "ann.lee" in b.get("/my").text
    u, = users(); assert (u.role, u.email, u.email_verified) == ("submitter", "ann@example.com", 1)
    url, data = web.calls[0]
    assert url == "https://oauth2.googleapis.com/token" and data["client_secret"] == "gsecret" and data["code_verifier"]
    assert data["redirect_uri"] == "http://localhost:8000/auth/google/callback"
    r = signin(browser(), web, **{**ANN, "email": "new@example.com"})
    assert r.headers["location"] == "/home" and len(users()) == 1


def test_an_account_with_the_same_confirmed_address_is_reused_but_an_unconfirmed_one_is_not(web):
    make("ann", email="Ann@Example.com", email_verified=1)
    signin(browser(), web, **ANN); assert len(users()) == 1
    make("squatter", email="bob@example.com", email_verified=0)               # anyone can type someone else's address
    signin(browser(), web, sub="g-2", email="bob@example.com", email_verified=True, name="Bob Ray")
    assert [u.username for u in users()] == ["ann", "squatter", "bob.ray"]
    signin(browser(), web, sub="g-3", email="ann@example.com", email_verified=False, name="Eve Ill")
    assert users()[-1].username == "eve.ill" and users()[-1].email_verified == 0


def test_facebook_never_matches_by_address_and_the_address_stays_unconfirmed(web):
    make("ann", email="ann@example.com", email_verified=1)
    signin(browser(), web, "facebook", id="f-1", email="ann@example.com", name="Ann Lee")
    assert len(users()) == 2 and users()[-1].email_verified == 0
    signin(browser(), web, "facebook", id="f-2", name="No Mail")               # people can decline to share it
    assert users()[-1].email == "" and "appsecret_proof" in web.calls[-1][1]


def test_apple_posts_back_from_its_own_site_and_our_request_is_signed(web):
    b = browser()
    r = signin(b, web, "apple", sub="a-1", email="x@privaterelay.appleid.com", email_verified="true",
               apple_user=json.dumps({"name": {"firstName": "Zoë", "lastName": "Quill"}}))
    assert r.status_code == 303 and users()[0].username == "zoe.quill" and users()[0].email_verified == 1
    head, body, sig = web.calls[0][1]["client_secret"].split(".")
    un = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))
    raw = un(sig); assert len(raw) == 64
    KEY.public_key().verify(utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                            f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(un(head)) == {"alg": "ES256", "kid": "KEYID"} and json.loads(un(body))["iss"] == "TEAM"
    assert b.post("/auth/google/callback", headers={"origin": "https://evil.example"}).status_code == 403    # only Apple's is exempt


def test_apples_cookie_survives_a_cross_site_post_on_https_and_others_stay_lax(web, monkeypatch):
    monkeypatch.setattr(config, "BASE_URL", "https://queue.example.org")
    ck = lambda p: browser().get(f"/auth/{p}").headers["set-cookie"].lower()
    assert "samesite=none" in ck("apple") and "secure" in ck("apple") and "httponly" in ck("apple")
    assert "samesite=lax" in ck("google") and "samesite=lax" in ck("facebook")


@pytest.mark.parametrize("bad", [dict(iss="https://evil.example"), dict(aud="someone-else"), dict(exp=1), dict(nonce="replayed"), dict(sub="")])
def test_a_token_that_is_not_for_this_sign_in_is_refused(web, bad):
    b = browser(); r = signin(b, web, **{**ANN, **bad})
    assert r.headers["location"] == "/login?social_note=failed" and users() == [] and b.get("/my").status_code == 303


def test_the_answer_must_come_back_to_the_same_browser_and_attempt(web):
    q = start(browser(), "google"); web.nonce, web.claims = q["nonce"], ANN
    r = browser().get("/auth/google/callback", params={"code": "c", "state": q["state"]})     # a link sent to someone else
    assert r.headers["location"] == "/login?social_note=expired" and web.calls == [] and users() == []
    assert "expired" in signin(browser(), web, state="wrong", **ANN).headers["location"]
    b = browser(); q = start(b, "google")                                       # a Google attempt cannot finish as Facebook
    assert "expired" in b.get("/auth/facebook/callback", params={"code": "c", "state": q["state"]}).headers["location"]


def test_cancelling_and_provider_trouble_are_explained(web):
    b = browser(); q = start(b, "google")
    r = b.get("/auth/google/callback", params={"error": "access_denied", "state": q["state"]})
    assert r.headers["location"] == "/login?social_note=cancelled" and "cancelled" in b.get(r.headers["location"]).text
    web.status = 400; assert "failed" in signin(browser(), web, **ANN).headers["location"]
    web.status = httpx.ConnectError("down"); assert "unreachable" in signin(browser(), web, **ANN).headers["location"]
    assert "<script" not in browser().get("/login?social_note=<script>x").text.split("<main>")[1].split("</main>")[0]


def test_staff_can_never_sign_in_this_way(web):
    make("mod1", "moderator", email="ann@example.com", email_verified=1)
    signin(browser(), web, **ANN); assert [u.role for u in users()] == ["moderator", "submitter"]      # not matched to staff
    s = d.SessionLocal(); s.query(d.User).filter_by(username="ann.lee").one().role = "moderator"; s.commit(); s.close()
    b = browser(); r = signin(b, web, **ANN)                                    # promoted later: password only from then on
    assert r.headers["location"] == "/login?social_note=staff" and b.get("/admin").status_code == 303
    b = browser(); pw_login(b, "mod1")
    assert b.get("/auth/google?connect=1").headers["location"] == "/home" and "/auth/google" not in b.get("/my").text


def test_disabled_accounts_and_closed_sign_up(web, monkeypatch):
    signin(browser(), web, **ANN); monkeypatch.setattr(config, "ALLOW_REGISTRATION", False)
    assert signin(browser(), web, **ANN).headers["location"] == "/home"         # existing people still get in
    assert "closed" in signin(browser(), web, **{**ANN, "sub": "g-9", "email": "z@example.com"}).headers["location"]
    s = d.SessionLocal(); s.query(d.User).filter_by(username="ann.lee").one().active = 0; s.commit(); s.close()
    b = browser(); assert "disabled" in signin(b, web, **ANN).headers["location"] and b.get("/my").status_code == 303


def test_connecting_and_disconnecting_from_my_songs(web):
    make("ann"); b = browser(); pw_login(b, "ann")
    assert "Connect Google" in b.get("/my").text
    assert signin(b, web, connect=True, **ANN).headers["location"] == "/my?note=connected"
    assert "Disconnect Google" in b.get("/my").text and len(users()) == 1
    assert signin(browser(), web, **ANN).headers["location"] == "/home"
    make("bob"); o = browser(); pw_login(o, "bob")
    assert signin(o, web, connect=True, **ANN).headers["location"] == "/my?note=taken"
    assert "second" in signin(b, web, connect=True, **{**ANN, "sub": "g-2"}).headers["location"]
    assert b.post("/my/social/google/disconnect", headers=H).headers["location"] == "/my?note=disconnected"
    assert "Connect Google" in b.get("/my").text


def test_the_only_way_in_cannot_be_removed_until_a_password_is_set(web):
    b = browser(); signin(b, web, **ANN)
    assert b.post("/my/social/google/disconnect", headers=H).headers["location"] == "/my?note=last"
    page = b.get("/account/password").text; assert "Set a password" in page and "Current password" not in page
    for guess in ("", "none$", users()[0].password_hash):
        assert browser("203.0.113.60").post("/login", data={"username": "ann.lee", "password": guess or "x"}, headers=H).status_code == 401
    new = "a long enough password 99"
    b.post("/account/password", data={"new_password": new, "confirm_password": new}, headers=H)
    assert pw_login(browser(), "ann.lee").status_code == 303
    assert b.post("/account/password", data={"new_password": new + "1", "confirm_password": new + "1"}, headers=H).status_code == 400
    assert b.post("/my/social/google/disconnect", headers=H).headers["location"] == "/my?note=disconnected"


def test_deleting_a_user_forgets_their_sign_in(web):
    signin(browser(), web, **ANN); uid = users()[0].id
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50001)) as a:
        a.post("/login", data={"username": "admin", "password": "correct horse battery"}, headers=H)
        assert "Signs in with Google" in a.get("/admin/users").text
        assert "Signed in with Google" in a.get("/admin/logins").text
        a.post(f"/admin/users/{uid}/delete", headers=H)
    make("newcomer")                                                            # may be given the same id
    signin(browser(), web, **ANN); assert [u.username for u in users()] == ["newcomer", "ann.lee"]


def test_same_names_get_different_usernames_and_odd_names_still_work(web):
    for i, name in enumerate(("Ann Lee", "Ann Lee", "李", "", "x" * 90)):
        signin(browser(), web, sub=f"n-{i}", name=name)
    names = [u.username for u in users()]
    assert len(set(names)) == 5 and names[0] == "ann.lee" and names[1].startswith("ann.lee.") and names[2] == "listener"


def test_the_local_address_sends_people_to_the_public_one(web, monkeypatch):
    monkeypatch.setattr(config, "BASE_URL", "https://queue.example.org"); monkeypatch.setattr(config, "EXTRA_ORIGINS", ["http://localhost:8000"])
    assert browser().get("/auth/google").headers["location"] == "https://queue.example.org/login"


def test_the_one_time_code_never_reaches_the_access_log():
    assert logmask.mask("/auth/google/callback?state=abc&code=4/xyz&scope=email") == "/auth/google/callback?state=***&code=***&scope=email"


def test_apple_is_not_mentioned_anywhere_while_it_is_off(web, monkeypatch):
    for k in ("APPLE_CLIENT_ID", "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY"):
        monkeypatch.setattr(config, k, "")
    make("ann"); b = browser()
    pages = [b.get("/login").text, b.get("/register").text]; pw_login(b, "ann"); pages.append(b.get("/my").text)
    for t in pages:
        assert "Google" in t and "Facebook" in t and "Apple" not in t
    assert "Signing in with Google or Facebook is for" in pages[0]
    assert b.get("/auth/apple").status_code == 404 and social.startup_warnings() == []
    assert browser().post("/auth/apple/callback", data={"code": "c", "state": "s"}).status_code == 404


def test_the_privacy_page_is_public_linked_and_has_deletion_instructions(web, monkeypatch):
    monkeypatch.setattr(config, "PRIVACY_CONTACT", "privacy@example.test")
    r = browser().get("/privacy"); assert r.status_code == 200
    assert 'id="delete"' in r.text and "mailto:privacy@example.test" in r.text and "about 6 months" in r.text and "about 12 months" in r.text
    for page in ("/", "/login", "/register", "/queue", "/terms"):
        assert 'href="/privacy"' in browser().get(page).text, page
    monkeypatch.setattr(config, "PRIVACY_CONTACT", ""); monkeypatch.setattr(config, "SMTP_FROM", "Show <show@example.test>")
    assert "mailto:show@example.test" in browser().get("/privacy").text
    monkeypatch.setattr(config, "SMTP_FROM", ""); monkeypatch.setattr(config, "SMTP_USER", "")
    t = browser().get("/privacy").text; assert "mailto:" not in t and "through the show" in t


def test_a_guests_saved_song_is_waiting_after_signing_in(web, monkeypatch):
    monkeypatch.setattr(config, "GUEST_SIGNUP_PROMPT", True)
    song = dict(name="Ann", youtube_username="@ann", title="Mine", source_type="link", url="https://example.com/a", tier="free", agree="yes")
    b = browser("203.0.113.77")
    assert b.post("/submit", data=song, headers={"origin": "http://localhost:8000"}).headers["location"] == "/register"
    assert signin(b, web, **ANN).headers["location"] == "/finish" and "Mine" in b.get("/finish").text
