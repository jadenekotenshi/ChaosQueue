import io, os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app.main import app, login_limiter, user_login_limiter, submit_limiter
from app import config, db as d, queues

H = {"origin": "http://localhost:8000"}
MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\0" * 100
MP3B = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\1" * 100


@pytest.fixture()
def c():
    login_limiter.hits.clear(); user_login_limiter.hits.clear(); submit_limiter.hits.clear()
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal()
        s.query(d.Submission).delete(); s.query(d.Setting).delete(); s.commit(); s.close()
        yield c


def mod(c):
    assert c.post("/login", data={"username": "admin", "password": "correct horse battery"}, headers=H,
                  follow_redirects=False).status_code == 303


def sub(c, agree="yes", **kw):
    data = dict(youtube_username="yt_tester", name="Ann", email="a@b.c", title="T", artist="A", source_type="link",
                url="https://example.com/x", tier="free", agree=agree)
    data.update(kw)
    return c.post("/submit", data=data, headers=H, follow_redirects=False)


def make(c, pay=True, **kw):
    """Create a submission; return (id, token). Pays (mock) for paid tiers."""
    r = sub(c, **kw)
    assert r.status_code == 303, r.text
    loc = r.headers["location"]
    if "/mock-pay/" in loc:
        r = c.post(loc.replace("http://localhost:8000", ""), headers=H, follow_redirects=False) if pay else r
        loc = r.headers["location"] if pay else None
    if loc is None:
        s = d.SessionLocal(); t = s.query(d.Submission).order_by(d.Submission.id.desc()).first(); s.close()
        return t.id, t.edit_token
    token = loc.split("/s/")[1].split("?")[0]
    s = d.SessionLocal(); row = s.query(d.Submission).filter_by(edit_token=token).one(); s.close()
    return row.id, token


def row(sid):
    s = d.SessionLocal(); r = s.get(d.Submission, sid); s.close(); return r


def approve(c, sid):
    assert c.post(f"/admin/{sid}/approve", headers=H, follow_redirects=False).status_code == 303


# ------------------------------------------------------------ security basics
def test_csrf_origin_required(c):
    assert c.post("/submit", data={}, headers={"origin": "https://evil.test"}).status_code == 403
    assert c.post("/submit", data={}).status_code == 403


def test_admin_requires_login(c):
    for path in ("/admin", "/admin/export.csv", "/admin/file/1"):
        assert c.get(path, follow_redirects=False).status_code == 303
    for path in ("/admin/1/approve", "/admin/next", "/admin/shuffle", "/admin/settings"):
        assert c.post(path, headers=H, follow_redirects=False).status_code == 303


def test_login_rate_limit(c):
    codes = [c.post("/login", data={"username": "admin", "password": "no"}, headers=H).status_code for _ in range(7)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_rejects_bad_urls_and_files(c):
    assert sub(c, url="javascript:alert(1)").status_code == 400
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="A", source_type="file", tier="free", agree="yes"), headers=H,
               files={"audio": ("x.mp3", io.BytesIO(b"<html>not audio"), "audio/mpeg")})
    assert r.status_code == 400
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="A", source_type="file", tier="free", agree="yes"), headers=H,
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


def test_bad_token_404(c):
    assert c.get("/s/doesnotexist-doesnotexist-xx").status_code == 404
    assert c.get("/s/short").status_code == 404


# ------------------------------------------------------------ terms
def test_terms_required_and_recorded(c):
    assert sub(c, agree="").status_code == 400
    assert c.get("/terms").status_code == 200
    sid, _ = make(c)
    r = row(sid)
    assert r.terms_accepted_at is not None and r.terms_version


# ------------------------------------------------------------ queues
def test_full_flow_ordering_and_exports(c):
    free, _ = make(c, tier="free")
    skip_id, _ = make(c, tier="skip")
    sup, _ = make(c, tier="super")
    mod(c)
    unpaid, _ = make(c, tier="skip", pay=False)
    assert c.post(f"/admin/{unpaid}/approve", headers=H).status_code == 409  # unpaid
    for i in (free, skip_id, sup):   # approve free first so ordering isn't FIFO
        approve(c, i)
    s = d.SessionLocal()
    assert [x.tier for x in queues.paid_queue(s)] == ["super", "skip"]
    assert [x.id for x in queues.upcoming(s)] == [sup, skip_id, free]
    s.close()
    for fmt, magic in (("csv", b"\xef\xbb\xbfShow,ID"), ("xlsx", b"PK"), ("ods", b"PK")):
        r = c.get(f"/admin/export.{fmt}")
        assert r.status_code == 200 and r.content.startswith(magic), fmt


def test_now_playing_is_stable_and_next_advances(c):
    a, _ = make(c, tier="free"); b, _ = make(c, tier="free")
    mod(c); approve(c, a); approve(c, b)
    c.post("/admin/next", headers=H)
    assert row(a).status == "playing"
    sup, _ = make(c, tier="super"); approve(c, sup)       # arrives mid-song
    s = d.SessionLocal()
    assert queues.now_playing(s).id == a                   # does not displace current song
    assert queues.upcoming(s)[0].id == sup
    s.close()
    c.post("/admin/next", headers=H)
    assert row(a).status == "played" and row(sup).status == "playing"


def test_free_queue_random_order_and_reshuffle(c):
    ids = [make(c, tier="free")[0] for _ in range(4)]
    mod(c)
    for i in ids: approve(c, i)
    s = d.SessionLocal()
    assert [x.id for x in queues.free_queue(s)] == ids          # first come by default
    s.close()
    assert c.post("/admin/settings", data={"action": "order_random"}, headers=H).status_code in (200, 303)
    s = d.SessionLocal()
    for r, key in zip(ids, (0.9, 0.1, 0.5, 0.3)):               # pin keys: order must follow them
        s.get(d.Submission, r).shuffle_key = key
    s.commit()
    assert [x.id for x in queues.free_queue(s)] == [ids[1], ids[3], ids[2], ids[0]]
    s.close()
    c.post("/admin/shuffle", headers=H)
    s = d.SessionLocal()
    assert sorted(x.id for x in queues.free_queue(s)) == sorted(ids)
    assert {round(s.get(d.Submission, i).shuffle_key, 3) for i in ids} != {0.9, 0.1, 0.5, 0.3}
    s.close()


# ------------------------------------------------------------ show controls
def test_close_open_end_and_paid_only(c):
    mod(c)
    c.post("/admin/settings", data={"action": "close"}, headers=H)
    assert sub(c).status_code == 400 and "closed" in c.get("/").text.lower()
    c.post("/admin/settings", data={"action": "open"}, headers=H)
    c.post("/admin/settings", data={"action": "paid_only_on"}, headers=H)
    assert sub(c, tier="free").status_code == 400
    assert sub(c, tier="skip").status_code == 303                # paid still allowed
    c.post("/admin/settings", data={"action": "paid_only_off"}, headers=H)
    assert sub(c, tier="free").status_code == 303
    c.post("/admin/settings", data={"action": "end"}, headers=H)
    assert sub(c).status_code == 400 and "ended" in c.get("/").text.lower()
    assert c.post("/admin/settings", data={"action": "bogus"}, headers=H).status_code == 400


# ------------------------------------------------------------ edit / send back
def test_user_edit_returns_to_moderation_and_keeps_payment(c):
    sid, tok = make(c, tier="skip", title="Old")
    mod(c); approve(c, sid)
    assert row(sid).status == "approved"
    page = c.get(f"/s/{tok}/edit"); assert page.status_code == 200
    r = c.post(f"/s/{tok}/edit", data=dict(title="New", artist="B", note="", source_type="link",
              url="https://example.com/new", agree="yes"), headers=H, follow_redirects=False)
    assert r.status_code == 303
    x = row(sid)
    assert (x.status, x.title, x.edit_count, x.payment_status, x.tier) == ("pending", "New", 1, "paid", "skip")
    s = d.SessionLocal(); assert sid not in [q.id for q in queues.upcoming(s)]; s.close()
    # must re-attest
    assert c.post(f"/s/{tok}/edit", data=dict(title="X", source_type="link",
           url="https://example.com/new", agree=""), headers=H).status_code == 400


def test_edit_replaces_file_and_cannot_edit_after_played(c):
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="A", source_type="file", tier="free", agree="yes"), headers=H,
               files={"audio": ("a.mp3", io.BytesIO(MP3), "audio/mpeg")}, follow_redirects=False)
    tok = r.headers["location"].split("/s/")[1]
    s = d.SessionLocal(); sid = s.query(d.Submission).filter_by(edit_token=tok).one().id; old = row(sid).file_name; s.close()
    up = os.path.join(str(config.DATA_DIR), "uploads")
    assert old in os.listdir(up)
    # keep the file when none uploaded
    c.post(f"/s/{tok}/edit", data=dict(title="k", source_type="file", agree="yes"), headers=H)
    assert row(sid).file_name == old
    # replace it
    c.post(f"/s/{tok}/edit", data=dict(title="k", source_type="file", agree="yes"), headers=H,
           files={"audio": ("b.mp3", io.BytesIO(MP3B), "audio/mpeg")})
    new = row(sid).file_name
    assert new != old and new in os.listdir(up) and old not in os.listdir(up)
    mod(c); approve(c, sid); c.post("/admin/next", headers=H); c.post("/admin/next", headers=H)
    assert row(sid).status == "played"
    assert c.get(f"/s/{tok}/edit").status_code == 409


def test_send_back_then_user_fixes_then_approve(c):
    sid, tok = make(c, tier="super")
    mod(c)
    assert c.post(f"/admin/{sid}/send-back", data={"reason": "x"}, headers=H).status_code == 409      # a guest has no account to reach
    assert "/send-back" not in c.get("/admin").text                                                    # so the button isn't offered
    s = d.SessionLocal(); s.query(d.Submission).filter_by(id=sid).update({"user_id": 1}); s.commit(); s.close()   # now it has an owner
    assert "/send-back" in c.get("/admin").text
    assert c.post(f"/admin/{sid}/send-back", data={"reason": ""}, headers=H).status_code == 400
    assert c.post(f"/admin/{sid}/send-back", data={"reason": "Contains strobing video"},
                  headers=H, follow_redirects=False).status_code == 303
    assert row(sid).status == "needs_edit"
    page = c.get(f"/s/{tok}").text
    assert "strobing" in page and "Fix and resubmit" in page
    assert row(sid).payment_status == "paid"
    c.post(f"/s/{tok}/edit", data=dict(title="Fixed", source_type="link", url="https://example.com/audio-only",
           agree="yes"), headers=H)
    assert row(sid).status == "pending"
    approve(c, sid); assert row(sid).status == "approved"


def test_reject_is_final_for_users(c):
    sid, tok = make(c)
    mod(c)
    c.post(f"/admin/{sid}/reject", data={"reason": "no"}, headers=H)
    assert c.get(f"/s/{tok}/edit").status_code == 409


# ------------------------------------------------------------ files
def test_file_upload_roundtrip_and_traversal(c):
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="A", source_type="file", tier="free", agree="yes"), headers=H,
               files={"audio": ("../../evil.mp3", io.BytesIO(MP3), "audio/mpeg")}, follow_redirects=False)
    assert r.status_code == 303
    tok = r.headers["location"].split("/s/")[1]
    s = d.SessionLocal(); sid = s.query(d.Submission).filter_by(edit_token=tok).one().id; s.close()
    assert c.get(f"/admin/file/{sid}", follow_redirects=False).status_code == 303   # needs login
    mod(c)
    assert c.get(f"/admin/file/{sid}").status_code == 403                # screening not finished: fail closed
    from app.chaosshield import jobs
    s = d.SessionLocal(); jobs.process_pending(s); s.close()
    # the fake "mp3" is not real media: screening refuses it and nothing is served (fail closed)
    assert c.get(f"/admin/file/{sid}").status_code == 403
    assert not any(".." in f for f in os.listdir(str(config.DATA_DIR) + "/uploads"))


# ------------------------------------------------------------ overlay
def test_overlay_data_popups_and_privacy(c):
    make(c, title="Hidden pending", name="Zed", email="zed@secret.test")
    sup, _ = make(c, tier="super", title="Big Skip", name="Yan", email="yan@secret.test")
    free, _ = make(c, tier="free", title="Plain", name="Xi")
    mod(c)
    assert "Hidden pending" not in c.get("/overlay/data").text
    approve(c, sup); approve(c, free)
    anon = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
    j = anon.get("/overlay/data").json()
    assert j["now"] is None                                  # nothing started yet
    assert [x["title"] for x in j["next"]] == ["Big Skip", "Plain"]
    assert [p["title"] for p in j["popups"]] == ["Big Skip"] and j["popups"][0]["tier"] == "super"
    assert "secret.test" not in str(j) and "example.com" not in str(j)
    c.post("/admin/next", headers=H)
    j = anon.get("/overlay/data").json()
    assert j["now"]["title"] == "Big Skip" and j["show"]["state"] == "open"
    assert anon.get("/overlay").status_code == 200


def test_client_ip_uses_cloudflare_header_only_when_enabled(monkeypatch):
    from starlette.requests import Request
    from app import main
    def req(h): return Request({"type": "http", "headers": [(k.encode(), v.encode()) for k, v in h.items()],
                                "client": ("10.0.0.5", 1234)})
    r = req({"cf-connecting-ip": "203.0.113.9"})
    monkeypatch.setattr(config, "TRUST_CF_CONNECTING_IP", False)
    assert main.client_ip(r) == "10.0.0.5"
    monkeypatch.setattr(config, "TRUST_CF_CONNECTING_IP", True)
    assert main.client_ip(r) == "203.0.113.9" and main.client_ip(req({})) == "10.0.0.5"


def test_mock_payments_are_never_offered_through_cloudflare(c):
    r = c.get("/mock-pay/1", headers={"cf-ray": "x"})
    assert r.status_code == 404
    assert c.post("/mock-pay/1", headers={**H, "cf-connecting-ip": "203.0.113.9"}).status_code == 404


def test_hsts_is_sent_once_by_the_app_and_never_by_the_proxy_configs(monkeypatch):
    import pathlib
    from app import config as cfg
    root = pathlib.Path(__file__).resolve().parent.parent
    for f in ("Caddyfile", "deploy/lan/Caddyfile"):
        lines = [l for l in (root / f).read_text().splitlines() if not l.lstrip().startswith("#")]
        assert not any("strict-transport-security" in l.lower() for l in lines), f   # one source only
    with TestClient(app, base_url="http://localhost:8000") as c:        # start-up checks run with the local URL
        assert "strict-transport-security" not in c.get("/queue").headers
        monkeypatch.setattr(cfg, "BASE_URL", "https://example.test")
        monkeypatch.setattr(cfg, "HSTS_MAX_AGE", 86400)
        assert c.get("/queue").headers.get_list("strict-transport-security") == ["max-age=86400"]


def test_overlay_can_be_split_into_queue_now_and_alerts_views(c):
    assert c.get("/overlay?view=queue&maxItems=3").status_code == 200
    js, css = c.get("/static/overlay.js").text, c.get("/static/overlay.css").text
    for v in ("queue", "now", "alerts"):
        assert f"'{v}'" in js and f"body[data-view={v}]" in css
    assert "maxItems" in js and "nolabel" in css
    assert "calc(100vw - 64px)" in css                               # split views fill their source size
    assert "view === 'all' || view === 'alerts'" in js               # popups only where meant to show


def test_queueoverlay_is_the_short_address_for_the_queue_view(c):
    r = c.get("/queueoverlay?maxItems=10")
    assert r.status_code == 200 and 'data-default-view="queue"' in r.text
    assert 'data-default-view="all"' in c.get("/overlay").text
    js = c.get("/static/overlay.js").text
    assert "q.get('view') || document.body.dataset.defaultView" in js      # ?view= still overrides


def test_now_and_alert_overlays_have_their_own_short_addresses(c):
    assert 'data-default-view="now"' in c.get("/nowoverlay").text
    assert 'data-default-view="alerts"' in c.get("/alertoverlay").text
    css = c.get("/static/overlay.css").text
    assert "body[data-view=alerts] #popup" in css


def test_one_submission_per_five_seconds_per_visitor(c, monkeypatch):
    from app.main import burst_limiter
    from app import config as cfg
    monkeypatch.setattr(cfg, "SUBMIT_MIN_INTERVAL_S", 5)
    burst_limiter.hits.clear()
    assert sub(c, title="first").status_code == 303
    r = sub(c, title="second one")                                    # immediately again: refused, nicely
    assert r.status_code == 429 and "Please wait 5 seconds" in r.text and "second one" in r.text   # entries kept
    assert r.headers["retry-after"] == "5"
    assert len(__import__("app.db", fromlist=["x"]).SessionLocal().query(d.Submission).all()) == 1   # nothing stored
    other = TestClient(app, base_url="http://localhost:8000", client=("203.0.113.77", 50000))
    assert other.post("/submit", data=dict(youtube_username="yt_tester", name="B", email="", title="T", artist="", source_type="link",
                                           url="https://example.com/y", tier="free", agree="yes"),
                      headers=H, follow_redirects=False).status_code == 303          # another visitor is unaffected
    burst_limiter.hits.clear()                                        # five seconds later
    assert sub(c, title="third").status_code == 303
    monkeypatch.setattr(cfg, "SUBMIT_MIN_INTERVAL_S", 0)              # 0 switches the burst limit off
    assert sub(c, title="a").status_code == 303 and sub(c, title="b").status_code == 303
    burst_limiter.hits.clear()



# ------------------------------------------------------------- queue length limits
def set_limits(c, free_max="", max_queue=""):
    return c.post("/admin/limits", data={"free_max": free_max, "max_queue": max_queue}, headers=H, follow_redirects=False)


def test_limits_default_to_unlimited(c):
    from app import queues
    s = d.SessionLocal()
    try:
        assert queues.limits(s) == (0, 0)
        st = queues.show_state(s)
        assert not st["free_full"] and not st["total_full"] and st["paid_only"] is False
    finally:
        s.close()
    for i in range(4):                                  # nothing is ever refused while unlimited
        assert sub(c, title=f"t{i}").status_code == 303


def test_free_queue_full_makes_the_queue_paid_only_and_reopens(c):
    mod(c)
    assert set_limits(c, free_max="2").status_code == 303
    a, _ = make(c, title="one"); b, _ = make(c, title="two")       # both free: 2 of 2 (awaiting moderation counts)
    r = sub(c, title="three")
    assert r.status_code == 400 and "free queue is full" in r.text and "three" in r.text    # entries kept
    s = d.SessionLocal()
    from app import queues
    try:
        st = queues.show_state(s)
        assert st["free_full"] and st["paid_only"] and not st["paid_only_manual"] and st["free_used"] == 2
    finally:
        s.close()
    paid, _ = make(c, tier="skip", title="paid one")                # paid options stay open while free is full
    assert row(paid).status == "pending"
    assert "free queue is full" in c.get("/").text or "Free queue full" in c.get("/").text
    assert c.post(f"/admin/{a}/reject", data={"note": "no"}, headers=H, follow_redirects=False).status_code == 303   # frees a slot
    assert sub(c, title="three").status_code == 303                 # reopened by itself
    assert "FREE QUEUE FULL" not in c.get("/overlay/data").text


def test_total_queue_full_refuses_everything_without_charging(c):
    mod(c)
    set_limits(c, max_queue="2")
    make(c, title="one"); make(c, tier="skip", title="two")
    s = d.SessionLocal(); n = s.query(d.Submission).count(); s.close()
    for tier in ("free", "skip", "super"):
        r = sub(c, tier=tier, title="late", email="a@b.c")
        assert r.status_code == 400 and "queue is full" in r.text, tier
    s = d.SessionLocal(); assert s.query(d.Submission).count() == n; s.close()       # nothing stored, nothing to pay
    assert "total_full" in c.get("/overlay/data").text and '"total_full":true' in c.get("/overlay/data").text.replace(" ", "")


def test_unpaid_checkouts_do_not_fill_the_queue_and_limits_validate(c):
    mod(c)
    set_limits(c, max_queue="1")
    unpaid, _ = make(c, tier="skip", pay=False, title="abandoned")    # created but never paid
    assert row(unpaid).payment_status == "pending"
    assert sub(c, title="real").status_code == 303                     # the unpaid one holds no slot
    r = set_limits(c, free_max="lots")
    assert "error=" in r.headers["location"]
    assert set_limits(c, free_max="20000").headers["location"].startswith("/operator?error=")
    assert set_limits(c, free_max="", max_queue="").status_code == 303   # blank = back to the .env default (unlimited)
    s = d.SessionLocal()
    from app import queues
    try:
        assert queues.limits(s) == (0, 0)
    finally:
        s.close()


def test_env_defaults_and_operator_only(c, monkeypatch):
    from app import config as cfg, queues
    monkeypatch.setattr(cfg, "FREE_QUEUE_MAX", 7); monkeypatch.setattr(cfg, "MAX_QUEUE_LENGTH", 9)
    s = d.SessionLocal()
    try:
        assert queues.limits(s) == (7, 9)                              # blank setting -> .env starting value
    finally:
        s.close()
    assert c.post("/admin/limits", data={"free_max": "1"}, headers=H, follow_redirects=False).status_code in (303, 401, 403)
    s = d.SessionLocal()
    try:
        assert queues.limits(s) == (7, 9)                              # an anonymous visitor changed nothing
    finally:
        s.close()


# ------------------------------------------------------------- free-only mode (PAYMENT_MODE=off)
def test_free_only_mode_offers_only_the_free_queue(c, monkeypatch):
    from app import config as cfg
    monkeypatch.setattr(cfg, "PAYMENT_MODE", "off")
    html = c.get("/").text
    assert 'value="free"' in html and 'value="skip"' not in html and 'value="super"' not in html
    assert "skip.png" not in html and "Email <small>(optional)</small>" in html
    assert "non-refundable" not in html
    r = sub(c, tier="skip", title="wants to skip")                       # a hand-made request for a paid tier
    assert r.status_code == 400 and "not available yet" in r.text
    s = d.SessionLocal(); assert s.query(d.Submission).count() == 0; s.close()   # nothing stored, nothing to pay
    ok = sub(c, tier="free", email="")
    assert ok.status_code == 303 and "/mock-pay/" not in ok.headers["location"]


def test_free_only_mode_full_free_queue_is_just_a_full_queue(c, monkeypatch):
    from app import config as cfg, queues
    monkeypatch.setattr(cfg, "PAYMENT_MODE", "off")
    mod(c)
    set_limits(c, free_max="1")
    assert sub(c, title="one").status_code == 303
    r = sub(c, title="two")
    assert r.status_code == 400 and "queue is full" in r.text and "Skip and Priority Skip are still open" not in r.text
    s = d.SessionLocal()
    try:
        st = queues.show_state(s)
        assert st["total_full"] and not st["paid_only"] and not st["payments_enabled"]
    finally:
        s.close()
    assert "QUEUE FULL" in open("app/static/overlay.js").read()
    # the manual paid-only switch cannot lock everyone out when there is nothing to pay for
    c.post("/admin/settings", data={"action": "paid_only_on"}, headers=H)
    set_limits(c, free_max="0")
    assert sub(c, title="three").status_code == 303


def test_free_only_mode_hides_paid_controls_and_paid_queue(c, monkeypatch):
    from app import config as cfg
    monkeypatch.setattr(cfg, "PAYMENT_MODE", "off")
    mod(c)
    op = c.get("/operator").text
    assert "Free-only mode" in op and "closed_to_paid.png" not in op and "open_to_free.png" not in op
    assert "Free submissions only (paid options off)" in op
    assert "ChaosPass" not in c.get("/queue").text and "Up next" in c.get("/queue").text


def test_free_only_mode_needs_no_payment_keys_on_a_public_host(monkeypatch):
    from app import config as cfg
    monkeypatch.setattr(cfg, "PAYMENT_MODE", "off")
    monkeypatch.setattr(cfg, "BASE_URL", "https://queue.example.test")
    monkeypatch.setattr(cfg, "STRIPE_SECRET_KEY", ""); monkeypatch.setattr(cfg, "STRIPE_WEBHOOK_SECRET", "")
    with TestClient(app, base_url="https://queue.example.test") as cl:       # startup checks pass
        assert cl.get("/queue").status_code == 200
    monkeypatch.setattr(cfg, "PAYMENT_MODE", "mock"); monkeypatch.setattr(cfg, "ALLOW_MOCK_PAYMENTS", False)
    with pytest.raises(RuntimeError):                                        # fake payments are still refused there
        with TestClient(app, base_url="https://queue.example.test"):
            pass
