"""Refused songs: an administrator can correct the link or file, and staff can put the song back for moderation."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from app import config, db as d, linkfetch, malware, queues, shows
from test_admin_edit import NEW, edit, get
from test_linkfetch import H, MP3, _song_with, c, guest          # noqa: F401

PAID = dict(tier="skip", price_cents=700, payment_status="paid", stripe_payment_intent="pi_x")


def restore(client, sid, **data):
    return client.post(f"/admin/{sid}/restore", data=data, headers=H, follow_redirects=False)


def upload(client, sid, name="new.mp3", body=MP3, **data):
    return client.post(f"/admin/{sid}/edit-link", data={"url": "", "title": "T", "artist": "A", **data}, headers=H,
                       files={"audio": (name, body, "audio/mpeg")}, follow_redirects=False)


@pytest.mark.parametrize("status,word", [("rejected", "refused"), ("removed", "removed")])
def test_a_link_can_be_corrected_while_refused_and_the_song_then_reinstated(c, status, word):
    sid, tok = _song_with(status, moderator_note="Wrong video", warning=1, warning_note="strobe", **PAID)
    page = c.get("/admin").text
    assert f"/admin/{sid}/edit-link" in page and f"/admin/{sid}/restore" in page
    assert word in edit(c, sid).headers["location"]
    x = get(sid)
    assert (x.status, x.url, x.warning, x.moderator_note, x.admin_edited_by) == (status, NEW, 0, "Wrong video", "admin")
    assert "ok=" in restore(c, sid).headers["location"]
    x = get(sid)
    assert (x.status, x.moderator_note, x.tier, x.payment_status, x.price_cents) == ("pending", "", "skip", "paid", 700)
    assert sid not in [s.id for s in queues.upcoming(d.SessionLocal())]            # nothing plays without a moderator
    assert c.post(f"/admin/{sid}/approve", headers=H, follow_redirects=False).status_code == 303
    assert get(sid).status in ("approved", "playing")


def test_a_file_can_replace_a_link_or_a_file_and_is_screened(c):
    sid, _ = _song_with("rejected", source_type="file", url="", file_name="gone.mp3", original_filename="gone.mp3")
    (config.UPLOAD_DIR / "gone.mp3").write_bytes(MP3)
    assert "ok=" in upload(c, sid).headers["location"]
    x = get(sid)
    assert (x.status, x.source_type, x.original_filename, x.url) == ("rejected", "file", "new.mp3", "")
    assert (config.UPLOAD_DIR / x.file_name).exists() and not (config.UPLOAD_DIR / "gone.mp3").exists()
    s = d.SessionLocal()
    assert s.query(d.Screening).filter_by(submission_id=sid, file_name=x.file_name).count() == 1; s.close()
    link, _ = _song_with("approved", url="https://www.youtube.com/watch?v=first")
    upload(c, link, url=get(link).url); x = get(link)                              # the file wins over the filled-in link
    assert (x.source_type, x.url, x.status) == ("file", "", "pending") and x.file_name


def test_a_bad_file_changes_nothing_and_leaves_nothing_behind(c):
    sid, _ = _song_with("rejected", url="https://www.youtube.com/watch?v=first")
    before = set(config.UPLOAD_DIR.iterdir())
    for name, body in (("x.exe", MP3), ("x.mp3", b"not audio at all"), ("x.mp3", b"")):
        assert "error=" in upload(c, sid, name, body).headers["location"]
    assert get(sid).url.endswith("first") and set(config.UPLOAD_DIR.iterdir()) == before


def test_a_refunded_song_comes_back_as_a_free_one(c):
    first, _ = _song_with("playing")                                               # something on air: ours stays queued
    sid, tok = _song_with("rejected", **{**PAID, "payment_status": "refunded"})
    assert "free" in restore(c, sid).headers["location"]
    x = get(sid); assert (x.status, x.tier, x.payment_status) == ("pending", "free", "refunded")
    assert f'formaction="/admin/{sid}/approve"' in c.get("/admin").text or f"/admin/{sid}/approve" in c.get("/admin").text
    assert c.post(f"/admin/{sid}/approve", headers=H, follow_redirects=False).status_code == 303
    s = d.SessionLocal()
    assert sid in [x.id for x in queues.free_queue(s)] and sid not in [x.id for x in queues.paid_queue(s)]; s.close()
    assert "refunded" in guest().get(f"/s/{tok}").text


def test_an_unpaid_song_still_has_to_be_paid(c):
    sid, _ = _song_with("rejected", **{**PAID, "payment_status": "pending"})
    restore(c, sid)
    assert get(sid).payment_status == "pending" and c.post(f"/admin/{sid}/approve", headers=H).status_code == 409


def test_a_song_whose_file_was_deleted_needs_new_media_first(c):
    sid, _ = _song_with("rejected", source_type="file", url="", file_name="", original_filename="bad.mp3",
                        malware_status=malware.INFECTED)
    assert "error=" in restore(c, sid).headers["location"] and get(sid).status == "rejected"
    upload(c, sid); assert get(sid).malware_status == ""
    assert "ok=" in restore(c, sid).headers["location"] and get(sid).status == "pending"


def test_a_paid_song_refused_in_an_earlier_show_can_be_corrected_and_joins_the_current_one(c):
    sid, _ = _song_with("rejected", **PAID); old = get(sid).show_id
    s = d.SessionLocal(); shows.new_show(s, "Next one"); s.close()
    assert f"/admin/{sid}/restore" in c.get("/admin").text
    edit(c, sid); assert get(sid).url == NEW
    assert "ok=" in restore(c, sid).headers["location"]
    x = get(sid); assert (x.status, x.carried_from, x.payment_status) == ("pending", old, "paid") and x.show_id != old


def test_played_approved_and_erased_songs_cannot_be_reinstated(c):
    for status in ("played", "approved", "playing", "pending"):
        assert restore(c, _song_with(status)[0]).status_code == 409
    sid, _ = _song_with("rejected", erased_at=d.utcnow())
    assert restore(c, sid).status_code == 409 and "error=" in edit(c, sid).headers["location"]
    page = c.get("/admin").text
    assert f"/admin/{sid}/restore" not in page and f"/admin/{sid}/edit-link" not in page


def test_a_link_refused_in_the_middle_of_its_check_is_checked_again(c):
    sid, _ = _song_with("rejected", url="https://files.example.org/a.mp3", fetch_status=linkfetch.FETCHING)
    restore(c, sid); assert get(sid).fetch_status == linkfetch.QUEUED


def test_who_may_do_it_and_the_trail(c):
    from fastapi.testclient import TestClient
    from app import accounts, main
    s = d.SessionLocal()
    if not s.query(d.User).filter_by(username="re_mod").first():
        accounts.create_user(s, "re_mod", "a long enough password 99", "moderator")
    s.close()
    sid, tok = _song_with("rejected")
    assert restore(guest(), sid).status_code in (303, 401, 403) and get(sid).status == "rejected"
    assert "data-pulse" in guest().get(f"/s/{tok}").text                           # their page will notice a reinstatement
    with TestClient(main.app, base_url="http://localhost:8000", client=("127.0.0.1", 50012)) as u:
        u.post("/login", data={"username": "re_mod", "password": "a long enough password 99"}, headers=H)
        assert "ok=" in upload(u, sid).headers["location"] and get(sid).admin_edited_by == "re_mod"
        assert "ok=" in restore(u, sid).headers["location"] and get(sid).status == "pending"
    assert "Put a refused or removed song back for moderation" in c.get("/admin/audit").text
