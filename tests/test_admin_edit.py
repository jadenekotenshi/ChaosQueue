"""Staff correct a submitter's link: payment and place are kept, the new link is reviewed again, and the
song is tagged."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from app import config, db as d, linkfetch, queues, shows
from app import main
from test_linkfetch import H, _song_with, c, guest          # noqa: F401  (c is the signed-in administrator fixture)

NEW = "https://www.youtube.com/watch?v=second"


def get(sid):
    s = d.SessionLocal(); r = s.get(d.Submission, sid); s.close(); return r


def edit(client, sid, url=NEW, title="Second", artist="A", **h):
    return client.post(f"/admin/{sid}/edit-link", data={"url": url, "title": title, "artist": artist},
                       headers={**H, **h}, follow_redirects=False)


def skips(n=3):
    """n paid Skips, approved in order, all for the same video."""
    from datetime import timedelta
    out = []
    for i in range(n):
        s = d.SessionLocal()
        r = d.Submission(submitter_name="Ann", source_type="link", url="https://www.youtube.com/watch?v=first", title=f"Skip {i}",
                         tier="skip", price_cents=700, payment_status="paid", stripe_payment_intent=f"pi_{i}", status="approved",
                         approved_at=d.utcnow() - timedelta(minutes=30 - i), show_id=shows.current_id(s))
        s.add(r); s.commit(); out.append(r.id); s.close()
    return out


def paid_order():
    s = d.SessionLocal(); ids = [x.id for x in queues.paid_queue(s)]; s.close(); return ids


def test_the_second_skip_gets_a_different_video_and_keeps_its_payment_and_place(c):
    a, b, z = skips()
    r = edit(c, b); assert r.status_code == 303 and "ok=" in r.headers["location"]
    x = get(b)
    assert (x.url, x.title, x.status, x.admin_edited_by) == (NEW, "Second", "pending", "admin")
    assert (x.tier, x.price_cents, x.payment_status, x.stripe_payment_intent) == ("skip", 700, "paid", "pi_1")
    assert get(a).url.endswith("first") and paid_order() == [a, z]          # out of the queue until someone checks it
    assert c.post(f"/admin/{b}/approve", headers=H, follow_redirects=False).status_code == 303
    assert paid_order() == [a, b, z]                                        # back where it was, not at the end


def test_the_old_warning_is_cleared_and_a_title_fix_needs_no_new_approval(c):
    sid = skips(1)[0]
    s = d.SessionLocal(); r = s.get(d.Submission, sid); r.warning, r.warning_note = 1, "strobe"; s.commit(); s.close()
    edit(c, sid, url=get(sid).url, title="Better title")
    x = get(sid); assert (x.status, x.title, x.warning, x.admin_edited_by) == ("approved", "Better title", 1, "admin")
    edit(c, sid); x = get(sid); assert (x.status, x.warning, x.warning_note) == ("pending", 0, "")


def test_saving_without_changes_does_not_tag_or_unapprove(c):
    sid = skips(1)[0]; x = get(sid)
    edit(c, sid, url=x.url, title=x.title, artist=x.artist)
    assert get(sid).admin_edited_by == "" and get(sid).status == "approved"


@pytest.mark.parametrize("url", ["", "javascript:alert(1)", "ftp://x/y", "not a link"])
def test_bad_links_are_refused(c, url):
    sid = skips(1)[0]
    assert "error=" in edit(c, sid, url=url).headers["location"] and get(sid).url.endswith("first")


@pytest.mark.parametrize("status", ["playing", "played"])
def test_songs_that_are_on_air_or_finished_cannot_be_edited(c, status):
    sid, _ = _song_with(status)
    assert "error=" in edit(c, sid).headers["location"] and get(sid).url != NEW
    assert f"/admin/{sid}/edit-link" not in c.get("/admin").text


def test_a_held_song_stays_held_and_comes_back_to_moderation(c):
    sid = skips(1)[0]
    c.post(f"/admin/{sid}/hold", headers=H); edit(c, sid)
    assert (get(sid).status, get(sid).held_status) == ("held", "pending")
    c.post(f"/admin/{sid}/unhold", headers=H); assert get(sid).status == "pending"


def test_a_song_sent_back_is_resolved_and_an_unpaid_one_still_needs_paying(c):
    sid, _ = _song_with("needs_edit", moderator_note="wrong video"); edit(c, sid)
    assert (get(sid).status, get(sid).moderator_note) == ("pending", "")
    un, _ = _song_with("pending", tier="skip", price_cents=700, payment_status="pending"); edit(c, un)
    assert get(un).payment_status == "pending" and c.post(f"/admin/{un}/approve", headers=H).status_code == 409


def test_a_fetched_file_is_dropped_and_the_new_direct_link_is_checked_afresh(c):
    sid, _ = _song_with("approved", source_type="file", url="https://files.example.org/a.mp3", file_name="old.mp3",
                        original_filename="a.mp3", fetch_status="done")
    (config.UPLOAD_DIR / "old.mp3").write_bytes(b"ID3")
    edit(c, sid, url="https://files.example.org/b.mp3"); x = get(sid)
    assert (x.source_type, x.file_name, x.fetch_status) == ("link", "", linkfetch.QUEUED)
    assert not (config.UPLOAD_DIR / "old.mp3").exists()
    up, _ = _song_with("pending", source_type="file", url="", file_name="u.mp3", original_filename="u.mp3")
    (config.UPLOAD_DIR / "u.mp3").write_bytes(b"ID3")
    edit(c, up, url="", title="Only the title"); x = get(up)                # an upload has no link: the title alone is fine
    assert (x.title, x.file_name, x.status) == ("Only the title", "u.mp3", "pending")
    edit(c, up); x = get(up)                                                # or it can become a link
    assert (x.source_type, x.url, x.file_name) == ("link", NEW, "") and not (config.UPLOAD_DIR / "u.mp3").exists()


def test_moderators_and_operators_can_edit_and_each_change_is_in_the_audit_trail(c):
    from fastapi.testclient import TestClient
    from app import accounts
    _song_with("playing", url="https://www.youtube.com/watch?v=onair")       # keeps ours waiting in the queue
    for n, (name, role) in enumerate((("ed_mod", "moderator"), ("ed_op", "operator"))):
        sid = skips(1)[0]; new = f"https://www.youtube.com/watch?v=by-{role}"
        s = d.SessionLocal()
        if not s.query(d.User).filter_by(username=name).first():
            accounts.create_user(s, name, "a long enough password 99", role)
        s.close()
        with TestClient(main.app, base_url="http://localhost:8000", client=("127.0.0.1", 50011 + n)) as u:
            u.post("/login", data={"username": name, "password": "a long enough password 99"}, headers=H)
            home = "/admin" if role == "moderator" else "/operator"
            page = u.get(home).text
            assert f"/admin/{sid}/edit-link" in page and ("v=first" in page) == (role == "moderator")   # no links for operators
            r = u.post(f"/admin/{sid}/edit-link", data={"url": new, "title": "T", "back_to": home}, headers=H, follow_redirects=False)
            assert r.headers["location"].startswith(home + "?ok=")
        assert (get(sid).url, get(sid).status, get(sid).admin_edited_by) == (new, "pending", name)
        s = d.SessionLocal()
        row = s.query(d.AuditEntry).filter(d.AuditEntry.detail.contains(new)).one(); s.close()
        assert row.username == name and "v=first" in row.detail and row.outcome == "done"
    assert "by-operator" in c.get("/admin/audit").text


def test_an_operator_can_fix_a_title_without_touching_the_unseen_link(c):
    _song_with("playing"); sid = skips(1)[0]
    r = c.post(f"/admin/{sid}/edit-link", data={"url": "", "title": "Fixed", "back_to": "/operator"}, headers=H, follow_redirects=False)
    x = get(sid); assert "/operator?ok=" in r.headers["location"]
    assert (x.title, x.status) == ("Fixed", "approved") and x.url.endswith("first")
    trail = c.get("/admin/audit").text; assert "Skip 0" in trail and "Fixed" in trail


def test_the_public_and_other_sites_cannot_edit(c):
    sid = skips(1)[0]
    assert edit(guest(), sid).status_code in (303, 401, 403) and get(sid).url.endswith("first")
    assert edit(c, sid, origin="https://evil.example").status_code == 403 and get(sid).url.endswith("first")

def test_the_tag_shows_to_staff_and_submitter_and_the_change_is_recorded(c):
    sid, tok = _song_with("approved", url="https://www.youtube.com/watch?v=first"); edit(c, sid)
    assert "edited by staff" in c.get("/admin").text
    page = guest().get(f"/s/{tok}").text
    assert "Edited by our staff" in page and NEW in page and "(admin)" not in page     # not who did it
    c.post(f"/admin/{sid}/approve", headers=H)
    assert "edited by staff" in c.get("/operator").text
    trail = c.get("/admin/audit").text
    assert "Edited a submitter&#39;s link" in trail and "v=first" in trail and "v=second" in trail
    assert "Edited by staff" in c.get("/admin/export.csv").text.splitlines()[0]
    assert ".editlink input" in c.get("/static/admin.js").text              # no reload over a half-typed correction
