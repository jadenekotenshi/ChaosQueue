"""Erasing one person's data on request: everything about them goes, the money and everybody else stay."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from sqlalchemy import text
from app import accounts, config, db as d, queues, shows, youtube
from fastapi.testclient import TestClient
from app.main import app
from test_linkfetch import H, c          # noqa: F401  (c is the signed-in administrator fixture)

SECRET = "Zebrafish"          # in every personal field, so one search finds anything left behind
PW = "a long enough password 99"


@pytest.fixture()
def guest(c):
    return TestClient(app, base_url="http://localhost:8000", client=("203.0.113.77", 50009))


@pytest.fixture(autouse=True)
def clean(c):
    s = d.SessionLocal()
    for t in (d.Submission, d.Screening, d.SocialIdentity, d.LoginAttempt, d.AuditEntry): s.query(t).delete()
    s.query(d.User).filter(d.User.username != "admin").delete(); s.commit(); s.close()


def add(obj):
    s = d.SessionLocal(); s.add(obj); s.commit(); i = obj.id; s.close(); return i


def user(name="zebrafish", role="submitter", **kw):
    s = d.SessionLocal(); u = accounts.create_user(s, name, PW, role)
    for k, v in kw.items(): setattr(u, k, v)
    s.commit(); i = u.id; s.close(); return i


def song(status="played", **kw):
    s = d.SessionLocal(); sh = shows.current_id(s); s.close()
    f = dict(submitter_name=SECRET, submitter_email="zebrafish@example.com", youtube_username=SECRET, youtube_key="zebrafish",
             title=f"{SECRET} song", artist=SECRET, note=SECRET, moderator_note=SECRET, warning_note=SECRET, source_type="link",
             url="https://example.com/zebrafish", show_id=sh, status=status, played_at=d.utcnow() if status == "played" else None,
             approved_at=d.utcnow()) | kw
    if "youtube_username" in kw: f["youtube_key"] = youtube.key(kw["youtube_username"])
    return add(d.Submission(**f))


def get(sid):
    s = d.SessionLocal(); r = s.get(d.Submission, sid); s.close(); return r


def erase(c, subs=(), uid=0, username="zebrafish", confirm="ERASE"):
    return c.post("/admin/erase", data={"uid": uid, "username": username, "sub": list(subs), "confirm": confirm}, headers=H, follow_redirects=False)


def leftovers():
    """Every table, every column: where does the secret word still appear?"""
    s = d.SessionLocal(); out = []
    for t in d.Base.metadata.sorted_tables:
        for row in s.execute(t.select()).mappings():
            out += [f"{t.name}.{k}" for k, v in row.items() if SECRET.lower() in str(v).lower()]
    s.close(); return out


def test_everything_about_the_person_goes_and_the_money_stays(c, guest):
    uid = user(email="zebrafish@example.com", email_verified=1)
    add(d.SocialIdentity(user_id=uid, provider="google", subject="zebrafish-1"))
    guest.post("/login", data={"username": "zebrafish", "password": PW}, headers=H)
    guest.post("/account/password", data={"current_password": PW, "new_password": PW + "x", "confirm_password": PW + "x"}, headers=H)
    c.post(f"/admin/users/{uid}/update", data={"action": "rename", "value": "zebrafish"}, headers=H)
    (config.UPLOAD_DIR / "z.mp3").write_bytes(b"1"); (config.UPLOAD_DIR / "z-audio.m4a").write_bytes(b"1")
    a = song(user_id=uid, tier="skip", price_cents=700, payment_status="paid", stripe_payment_intent="pi_9", stripe_session_id="cs_9",
             source_type="file", file_name="z.mp3", original_filename=f"{SECRET}.mp3")
    add(d.Screening(submission_id=a, file_name="z.mp3", audio_file="z-audio.m4a", report_json='{"n":"zebrafish"}'))
    b = song("pending", user_id=uid)
    c.post(f"/admin/{b}/warning", data={"warning_note": SECRET, "on": "1"}, headers=H)
    token = get(a).edit_token
    assert len(leftovers()) > 20
    r = erase(c, [a, b], uid); assert r.status_code == 303 and "done=2" in r.headers["location"], r.text[:300]
    assert leftovers() == []
    x = get(a); assert (x.status, x.tier, x.price_cents, x.payment_status, x.stripe_payment_intent, x.stripe_session_id) == \
        ("played", "skip", 700, "paid", "pi_9", "cs_9") and x.played_at and x.erased_at
    assert get(b).status == "removed"                                          # taken out of the queue
    assert not (config.UPLOAD_DIR / "z.mp3").exists() and not (config.UPLOAD_DIR / "z-audio.m4a").exists()
    assert guest.get(f"/s/{token}").status_code == 404 and guest.get("/my", follow_redirects=False).status_code == 303
    trail = c.get("/admin/audit").text; assert "Erased a person" in trail and "zebrafish" not in trail.lower()


def test_other_people_are_untouched(c):
    uid = user(); other = user("otter", email="o@example.com")
    mine, theirs = song(user_id=uid), song(user_id=other, submitter_name="Otter", youtube_username="otter", submitter_email="o@example.com", title="Mine")
    before = get(theirs).__dict__.copy(); erase(c, [mine], uid); after = get(theirs).__dict__
    assert {k: v for k, v in before.items() if k[0] != "_"} == {k: v for k, v in after.items() if k[0] != "_"}
    s = d.SessionLocal(); assert s.get(d.User, other) and not s.get(d.User, uid); s.close()


def test_the_preview_ticks_sure_matches_and_leaves_lookalikes_to_the_admin(c):
    uid = user(email="zebrafish@example.com", email_verified=1)
    acct, mail, tube, name = (song(user_id=uid), song(submitter_name="X", youtube_username="x"),
                              song(submitter_name="Y", submitter_email=""), song(youtube_username="q", submitter_email=""))
    page = c.get(f"/admin/erase?uid={uid}").text
    box = lambda t, i: t.split(f'name="sub" value="{i}"')[1].split(">")[0] if f'name="sub" value="{i}"' in t else None
    assert "checked" in box(page, acct) and "checked" in box(page, mail) and "checked" not in box(page, tube) and box(page, name) is None
    found = c.post("/admin/erase/find", data={"q": "@Zebrafish"}, headers=H).text
    assert "Account: zebrafish" in found and "checked" in box(found, tube)
    found = c.post("/admin/erase/find", data={"q": "Zebrafish"}, headers=H).text
    assert "checked" not in box(found, name) and "same name only" in found
    assert "Nothing found" in c.post("/admin/erase/find", data={"q": "nobody"}, headers=H).text


def test_an_unconfirmed_address_is_not_proof(c):
    uid = user(email="victim@example.com", email_verified=0); sid = song(submitter_email="victim@example.com", youtube_username="v")
    assert "checked" not in c.get(f"/admin/erase?uid={uid}").text.split(f'value="{sid}"')[1].split(">")[0]


@pytest.mark.parametrize("kw,why", [(dict(status="playing"), "on air"), (dict(status="approved", tier="skip", price_cents=700, payment_status="paid"), "refund")])
def test_songs_on_air_or_paid_and_waiting_block_the_whole_request(c, kw, why):
    uid = user(); ok, bad = song(user_id=uid), song(user_id=uid, **kw)
    r = erase(c, [ok, bad], uid); assert r.status_code == 409 and why in r.text
    assert get(ok).title == f"{SECRET} song" and not get(ok).erased_at
    r = erase(c, [ok], uid); assert r.status_code == 409 and why in r.text     # leaving it unticked doesn't get round it
    assert "be erased yet: deal with" in c.get(f"/admin/erase?uid={uid}").text
    s = d.SessionLocal(); assert s.get(d.User, uid); s.close()


def test_it_needs_the_word_an_unchanged_account_and_something_to_do(c):
    uid = user(); sid = song(user_id=uid)
    for r in (erase(c, [sid], uid, confirm="yes"), erase(c, [sid], uid, username="other"), erase(c, [], 0), erase(c, [sid], 999)):
        assert r.status_code in (400, 409)
    assert not get(sid).erased_at
    assert erase(c, [sid], uid, confirm=" erase ").status_code == 303


def test_administrators_only_and_never_staff_accounts(c, guest):
    mod = user("mod1", "moderator"); assert erase(c, [], mod, "mod1").status_code == 409
    assert "Staff accounts" in c.get(f"/admin/erase?uid={mod}").text
    sid = song(); guest.post("/login", data={"username": "mod1", "password": PW}, headers=H)
    for r in (guest.get("/admin/erase", follow_redirects=False), erase(guest, [sid]),
              guest.post("/admin/erase/find", data={"q": "x"}, headers=H, follow_redirects=False)):
        assert r.status_code in (303, 401, 403) and "done=" not in r.headers.get("location", "")
    assert not get(sid).erased_at


def test_an_erased_song_never_comes_back(c):
    a, b = song(), song("pending"); erase(c, [a, b])
    s = d.SessionLocal(); assert queues.previous_song(s) is None and queues.recently_played(s) == []; s.close()
    assert c.post(f"/admin/{b}/restore", headers=H).status_code == 409 and "Put back for moderation" not in c.get("/admin").text
    s = d.SessionLocal(); r = s.get(d.Submission, b); r.show_id = 999; assert "erased" in shows.move_problem(s, r); s.close()


def test_a_file_another_song_still_uses_is_kept(c):
    (config.UPLOAD_DIR / "both.mp3").write_bytes(b"1")
    a, _ = song(file_name="both.mp3"), song(file_name="both.mp3", youtube_username="other"); erase(c, [a])
    assert (config.UPLOAD_DIR / "both.mp3").exists()


def test_a_new_account_never_inherits_a_deleted_ones_songs(c, guest):
    uid = user(); sid = song(user_id=uid)
    c.post(f"/admin/users/{uid}/delete", headers=H)
    assert user("newcomer") == uid                                             # the database really does reuse the number
    guest.post("/login", data={"username": "newcomer", "password": PW}, headers=H)
    assert SECRET not in guest.get("/my").text and get(sid).title == f"{SECRET} song"


def test_log_rows_of_an_earlier_owner_of_the_number_are_left_alone(c):
    from datetime import timedelta
    uid = user(); add(d.LoginAttempt(username="earlier", user_id=uid, at=d.utcnow() - timedelta(days=9)))
    erase(c, [], uid); s = d.SessionLocal(); assert [r.username for r in s.query(d.LoginAttempt).filter_by(user_id=uid)] == ["earlier"]; s.close()
