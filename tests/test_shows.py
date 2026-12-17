"""Multiple shows: new show, saved queues, recall, per-show exports."""
import os, tempfile
os.environ.update(DATA_DIR=os.environ.get("DATA_DIR") or tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import csv, io
import pytest
from fastapi.testclient import TestClient
from app import config, db as d, queues, shows
from app.main import app, login_limiter, user_login_limiter, submit_limiter

H = {"origin": "http://localhost:8000"}
PW = "correct horse battery"


@pytest.fixture()
def c(monkeypatch):
    login_limiter.hits.clear(); user_login_limiter.hits.clear(); submit_limiter.hits.clear()
    monkeypatch.setattr(config, "SHIELD_ENFORCE", False)
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal()
        for m in (d.Submission, d.Setting, d.Screening, d.Show): s.query(m).delete()
        s.commit(); s.close()
        assert c.post("/login", data={"username": "admin", "password": PW}, headers=H,
                      follow_redirects=False).status_code == 303
        yield c


def submit(c, title, tier="free"):
    r = c.post("/submit", data=dict(youtube_username="yt_tester", name="Ann", email="a@b.c", title=title, artist="A", source_type="link",
                                    url="https://example.com/" + title, tier=tier, agree="yes"),
               headers=H, follow_redirects=False)
    assert r.status_code == 303, r.text[:200]
    loc = r.headers["location"]
    if "/mock-pay/" in loc:
        loc = c.post(loc.replace("http://localhost:8000", ""), headers=H, follow_redirects=False).headers["location"]
    s = d.SessionLocal(); sub = s.query(d.Submission).filter_by(title=title).one(); out = (sub.id, sub.edit_token); s.close()
    return out


def approve(c, sid):
    assert c.post(f"/admin/{sid}/approve", headers=H, follow_redirects=False).status_code == 303


def titles(rows):
    return [x.title for x in rows]


def db():
    return d.SessionLocal()


def test_first_run_creates_one_current_show_and_assigns_submissions(c):
    sid, _ = submit(c, "one")
    s = db(); cur = shows.current(s)
    assert s.query(d.Show).count() == 1 and s.get(d.Submission, sid).show_id == cur.id; s.close()


def test_new_show_starts_with_empty_queue_and_saves_the_old_one(c):
    a, _ = submit(c, "alpha"); b, _ = submit(c, "bravo", "skip"); approve(c, a); approve(c, b)
    assert c.post("/admin/shows/new", data={"name": "Friday After Dark"}, headers=H, follow_redirects=False).status_code == 303
    s = db()
    assert shows.current(s).name == "Friday After Dark"
    assert queues.upcoming(s) == [] and queues.moderation_queue(s) == [] and queues.now_playing(s) is None
    assert s.query(d.Show).count() == 2
    s.close()
    html = c.get("/admin").text
    assert "Friday After Dark" in html and "alpha" not in html and "bravo" not in html
    q = c.get("/queue").text
    assert "Friday After Dark" in q and "alpha" not in q
    assert "alpha" not in c.get("/overlay/data").text


def test_new_submissions_go_to_the_new_show_only(c):
    submit(c, "old"); c.post("/admin/shows/new", data={"name": "Show B"}, headers=H)
    new, _ = submit(c, "fresh")
    s = db(); assert titles(queues.moderation_queue(s)) == ["fresh"]; s.close()


def test_recall_restores_queue_order_and_settings_and_saves_the_other_show(c):
    a, _ = submit(c, "alpha"); b, _ = submit(c, "bravo", "super"); approve(c, a); approve(c, b)
    c.post("/admin/settings", data={"action": "paid_only_on"}, headers=H)
    c.post("/admin/settings", data={"action": "order_random"}, headers=H)
    c.post("/admin/settings", data={"action": "close"}, headers=H)
    c.post("/admin/shows/new", data={"name": "Show B"}, headers=H)
    s = db()
    st = queues.show_state(s)
    assert {k: st[k] for k in ("state", "paid_only", "free_order")} == {"state": "open", "paid_only": False, "free_order": "fifo"}          # fresh show: defaults
    first = s.query(d.Show).order_by(d.Show.id).first().id; s.close()
    cid, _ = submit(c, "charlie"); approve(c, cid)
    assert c.post(f"/admin/shows/{first}/recall", headers=H, follow_redirects=False).status_code == 303
    s = db()
    assert titles(queues.upcoming(s)) == ["bravo", "alpha"]                            # super before free, as left
    assert {k: queues.show_state(s)[k] for k in ("state", "paid_only", "free_order")} == {"state": "closed", "paid_only": True, "free_order": "random"}
    assert shows.current(s).id == first and s.query(d.Show).filter(d.Show.ended_at.is_(None)).count() == 1
    s.close()
    c.post("/admin/shows/%d/recall" % (first + 1), headers=H)                          # and back to Show B
    s = db(); assert titles(queues.upcoming(s)) == ["charlie"]; s.close()


def test_song_on_air_is_marked_played_when_the_show_is_archived(c):
    a, _ = submit(c, "alpha"); approve(c, a); c.post("/admin/next", headers=H)
    s = db(); assert queues.now_playing(s).title == "alpha"; s.close()
    c.post("/admin/shows/new", data={"name": "B"}, headers=H)
    s = db()
    assert queues.now_playing(s) is None and s.get(d.Submission, a).status == "played"; s.close()


def test_next_track_never_plays_a_song_from_a_saved_show(c):
    a, _ = submit(c, "alpha"); approve(c, a)
    c.post("/admin/shows/new", data={"name": "B"}, headers=H)
    c.post("/admin/next", headers=H)
    s = db(); assert queues.now_playing(s) is None and s.get(d.Submission, a).status == "approved"; s.close()


def test_submitters_cannot_edit_after_their_show_is_archived(c):
    a, tok = submit(c, "alpha")
    anon = TestClient(app, base_url="http://localhost:8000", client=("198.51.100.4", 1))
    assert anon.get(f"/s/{tok}/edit").status_code == 200
    c.post("/admin/shows/new", data={"name": "B"}, headers=H)
    assert anon.get(f"/s/{tok}/edit").status_code == 409
    r = anon.post(f"/s/{tok}/edit", data=dict(title="x", source_type="link", url="https://example.com/z", agree="yes"),
                  headers=H)
    assert r.status_code == 409
    assert "earlier show" in anon.get(f"/s/{tok}").text


def test_refunds_for_paid_rejects_stay_visible_across_shows(c):
    a, _ = submit(c, "paidone", "skip")
    assert c.post(f"/admin/{a}/reject", data={"note": "no"}, headers=H, follow_redirects=False).status_code == 303
    c.post("/admin/shows/new", data={"name": "B"}, headers=H)
    assert "Refund" in c.get("/admin").text


def test_exports_are_per_show_with_show_column_and_all(c):
    submit(c, "alpha"); c.post("/admin/shows/new", data={"name": "Show B"}, headers=H); submit(c, "bravo")
    s = db(); first = s.query(d.Show).order_by(d.Show.id).first().id; s.close()

    def rows(url):
        r = c.get(url); assert r.status_code == 200
        return list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    cur = rows("/admin/export.csv"); T = cur[0].index("Title")
    assert [r[T] for r in cur[1:]] == ["bravo"] and cur[1][0] == "Show B"
    old = rows(f"/admin/export.csv?show={first}"); assert [r[T] for r in old[1:]] == ["alpha"]
    both = rows("/admin/export.csv?show=all"); assert sorted(r[T] for r in both[1:]) == ["alpha", "bravo"]
    assert c.get("/admin/export.csv?show=9999").status_code == 404
    for fmt in ("xlsx", "ods"):
        assert c.get(f"/admin/export.{fmt}?show=all").status_code == 200


def test_only_administrators_manage_shows(c):
    from app import accounts
    s = db()
    if not s.query(d.User).filter_by(username="mod9").first():
        accounts.create_user(s, "mod9", "moderator password 1", "moderator")
    s.close()
    m = TestClient(app, base_url="http://localhost:8000", client=("203.0.113.7", 1))
    assert m.post("/login", data={"username": "mod9", "password": "moderator password 1"}, headers=H,
                  follow_redirects=False).status_code == 303
    for method, url in (("get", "/admin/shows"), ("get", "/admin/shows/1"), ("post", "/admin/shows/new"),
                        ("post", "/admin/shows/1/recall"), ("post", "/admin/shows/1/rename")):
        r = m.get(url) if method == "get" else m.post(url, data={"name": "x"}, headers=H)
        assert r.status_code == 403, url
    html = m.get("/admin").text
    assert "Current show:" in html and "New show" not in html and "All shows" not in html


def test_shows_page_detail_rename_and_blank_name(c):
    submit(c, "alpha")
    c.post("/admin/shows/new", data={"name": "   "}, headers=H)                       # blank -> default name
    s = db(); names = [x.name for x in s.query(d.Show).order_by(d.Show.id)]; first = s.query(d.Show).first().id; s.close()
    assert names[1].startswith(config.SHOW_NAME)
    page = c.get("/admin/shows").text
    assert "Recall" in page and "(current)" in page
    assert "alpha" in c.get(f"/admin/shows/{first}").text
    c.post(f"/admin/shows/{first}/rename", data={"name": "Opening night"}, headers=H)
    assert "Opening night" in c.get("/admin/shows").text
    assert c.get("/admin/shows/9999").status_code == 404 and c.post("/admin/shows/9999/recall", headers=H).status_code == 404


def test_migration_adopts_pre_show_submissions(c):
    submit(c, "legacy")
    s = db(); s.execute(d.text("UPDATE submissions SET show_id=0")); s.commit()
    s.query(d.Show).delete(); s.commit()
    show = shows.ensure(s)
    assert s.query(d.Submission).filter_by(title="legacy").one().show_id == show.id; s.close()


def test_broken_invariant_is_repaired(c):
    submit(c, "x")
    s = db(); s.add(d.Show(name="stray")); s.commit()
    assert s.query(d.Show).filter(d.Show.ended_at.is_(None)).count() == 2
    shows.current(s)
    assert s.query(d.Show).filter(d.Show.ended_at.is_(None)).count() == 1; s.close()
