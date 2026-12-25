"""Screening direct media links: the safe fetcher (address checks, limits, media checks), how it feeds ChaosShield, and
the one-click "ask for an audio file" request."""
import os, socket, tempfile
from pathlib import Path
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
import pytest
from fastapi.testclient import TestClient
from app import accounts, config, db as d, linkfetch as lf, notify, shows
from app import main
from app.main import app

H = {"origin": "http://localhost:8000"}
PW = "correct horse battery"
PUBLIC_IP = "93.184.216.34"
MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 200


def resolver_for(*addrs):
    return lambda host, port, type=0: [(2, 1, 6, "", (a, port)) for a in addrs]


good_resolver = resolver_for(PUBLIC_IP)


class FakeResp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status, self.body, self.pos = status, body, 0
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def read(self, n):
        chunk = self.body[self.pos:self.pos + n]; self.pos += len(chunk); return chunk


class FakeConn:
    closed = False
    def close(self): self.closed = True


def opener_for(*responses, calls=None):
    seq = list(responses)

    def opener(host, ip, path, timeout):
        if calls is not None:
            calls.append((host, ip, path))
        r = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(r, Exception):
            raise r
        return FakeConn(), r
    return opener


def mp3_resp(**kw):
    return FakeResp(200, {"Content-Type": "audio/mpeg", **kw.pop("headers", {})}, kw.pop("body", MP3))


@pytest.fixture()
def tmp(tmp_path):
    return tmp_path


def files(p):
    return sorted(x.name for x in p.iterdir())


# ---------------------------------------------------------------------- which addresses count as public
@pytest.mark.parametrize("addr", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111", "2a00:1450:4001:81b::200e"])
def test_public_addresses_are_allowed(addr):
    assert lf.public_address(addr)


@pytest.mark.parametrize("addr", [
    "10.0.0.1", "172.16.5.20", "172.31.255.255", "192.168.1.1", "127.0.0.1", "127.1.2.3", "169.254.169.254",
    "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "192.0.0.1", "198.18.0.1",
    "::1", "::", "fe80::1", "fc00::1", "fd12:3456::1", "ff02::1",
    "::ffff:10.0.0.1", "::ffff:127.0.0.1", "2002:0a00:0001::", "2002:c0a8:0101::", "64:ff9b::a00:1", "garbage", "",
])
def test_private_loopback_and_special_addresses_are_refused(addr):
    assert not lf.public_address(addr)


def test_every_resolved_address_must_be_public():
    assert lf.resolve_public("files.example.org", resolver_for("93.184.216.34", "2606:4700:4700::1111")) == "93.184.216.34"
    with pytest.raises(lf.FetchError) as e:
        lf.resolve_public("files.example.org", resolver_for("93.184.216.34", "10.0.0.5"))           # one bad answer spoils it
    assert e.value.status == lf.BLOCKED
    with pytest.raises(lf.FetchError) as e:
        lf.resolve_public("files.example.org", resolver_for("127.0.0.1"))
    assert e.value.status == lf.BLOCKED
    with pytest.raises(lf.FetchError) as e:
        lf.resolve_public("nope.example.org", lambda *a, **k: (_ for _ in ()).throw(socket.gaierror("no")))
    assert e.value.status == lf.FAILED
    with pytest.raises(lf.FetchError):
        lf.resolve_public("empty.example.org", lambda *a, **k: [])


# ---------------------------------------------------------------------- which addresses may be requested at all
@pytest.mark.parametrize("url", [
    "http://files.example.org/a.mp3",                       # not https
    "ftp://files.example.org/a.mp3", "file:///etc/passwd", "javascript:alert(1)", "//files.example.org/a.mp3",
    "https://files.example.org:8443/a.mp3", "https://files.example.org:22/a.mp3",
    "https://user:pw@files.example.org/a.mp3", "https://user@files.example.org/a.mp3",
    "https://10.0.0.1/a.mp3", "https://127.0.0.1/a.mp3", "https://[::1]/a.mp3", "https://2130706433/a.mp3",
    "https://localhost/a.mp3", "https://intranet/a.mp3", "https://printer.local/a.mp3",
    "https://exa mple.org/a.mp3", "https://" + "a" * 300 + ".example.org/a.mp3", "https://example.org/" + "a" * 2100,
    "", "not a url",
])
def test_odd_addresses_are_never_requested(url):
    calls = []
    with pytest.raises(lf.FetchError) as e:
        lf.fetch(url, Path(tempfile.mkdtemp()), resolver=good_resolver, opener=opener_for(mp3_resp(), calls=calls))
    assert e.value.status in (lf.BLOCKED, lf.PLATFORM) and calls == []


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=abc", "https://youtu.be/abc", "https://music.youtube.com/watch?v=abc",
    "https://m.youtube.com/watch?v=abc", "https://vimeo.com/123", "https://soundcloud.com/a/b",
    "https://artist.bandcamp.com/track/x", "https://open.spotify.com/track/1", "https://www.tiktok.com/@a/video/1",
    "https://x.com/a/status/1", "https://fb.watch/abc", "https://clips.twitch.tv/abc",
])
def test_video_and_music_sites_are_never_fetched(url):
    assert lf.is_platform(url) and lf.initial_status(url) == (lf.PLATFORM, "")
    calls = []
    with pytest.raises(lf.FetchError) as e:
        lf.fetch(url, Path(tempfile.mkdtemp()), resolver=good_resolver, opener=opener_for(mp3_resp(), calls=calls))
    assert e.value.status == lf.PLATFORM and calls == []


def test_lookalike_domains_are_not_mistaken_for_platforms_or_the_reverse():
    assert not lf.is_platform("https://notyoutube.com/a.mp3") and not lf.is_platform("https://youtube.com.evil.example/a.mp3")
    assert lf.is_platform("https://YOUTUBE.com./a.mp3") and lf.is_platform("https://a.b.youtube.com/x")
    assert lf.initial_status("https://files.example.org/a.mp3") == (lf.QUEUED, "")


def test_fetching_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(config, "LINK_FETCH", False)
    assert lf.initial_status("https://files.example.org/a.mp3") == ("", "") == lf.initial_status("https://youtu.be/x")


# ---------------------------------------------------------------------- the download itself
def test_a_direct_audio_link_is_downloaded_under_a_random_name(tmp):
    calls = []
    stored, shown, size = lf.fetch("https://files.example.org/My%20Song.mp3?x=1", tmp, resolver=good_resolver,
                                   opener=opener_for(mp3_resp(), calls=calls))
    assert stored.endswith(".mp3") and len(stored) == 32 + 4 and files(tmp) == [stored] and size == len(MP3)
    assert shown == "My Song.mp3 (from files.example.org)"
    assert calls == [("files.example.org", PUBLIC_IP, "/My%20Song.mp3?x=1")]               # connected to the CHECKED address


def test_a_content_type_can_name_the_file_type_when_the_address_does_not(tmp):
    stored, shown, _ = lf.fetch("https://files.example.org/download?id=7", tmp, resolver=good_resolver,
                                opener=opener_for(mp3_resp()))
    assert stored.endswith(".mp3") and shown == "download (from files.example.org)"


@pytest.mark.parametrize("ctype", ["text/html", "text/html; charset=utf-8", "application/json", "application/xml",
                                   "image/png", "application/pdf", "text/plain", "application/javascript"])
def test_web_pages_and_other_content_types_are_not_media(tmp, ctype):
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a.mp3", tmp, resolver=good_resolver,
                 opener=opener_for(FakeResp(200, {"Content-Type": ctype}, b"<html>hi</html>")))
    assert e.value.status == lf.NOT_MEDIA and files(tmp) == []


def test_the_first_bytes_must_match_the_file_type(tmp):
    for ctype, body in (("audio/mpeg", b"<!doctype html><html>nope</html>" * 4), ("application/octet-stream", b"\x00" * 64),
                        ("audio/wav", MP3), ("audio/flac", b"")):
        with pytest.raises(lf.FetchError) as e:
            lf.fetch("https://files.example.org/a." + {"audio/mpeg": "mp3", "application/octet-stream": "mp3",
                                                      "audio/wav": "wav", "audio/flac": "flac"}[ctype], tmp,
                     resolver=good_resolver, opener=opener_for(FakeResp(200, {"Content-Type": ctype}, body)))
        assert e.value.status == lf.NOT_MEDIA and files(tmp) == [], ctype


def test_unknown_extensions_are_refused(tmp):
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/run.exe", tmp, resolver=good_resolver,
                 opener=opener_for(FakeResp(200, {"Content-Type": "application/octet-stream"}, MP3)))
    assert e.value.status == lf.NOT_MEDIA and files(tmp) == []


def test_a_file_over_the_size_cap_is_refused_whether_or_not_it_says_so(tmp):
    with pytest.raises(lf.FetchError) as e:                                                   # declared up front
        lf.fetch("https://files.example.org/a.mp3", tmp, resolver=good_resolver, max_bytes=1000,
                 opener=opener_for(mp3_resp(headers={"Content-Length": "5000"})))
    assert e.value.status == lf.TOO_BIG and files(tmp) == []
    with pytest.raises(lf.FetchError) as e:                                                   # lying or streaming
        lf.fetch("https://files.example.org/a.mp3", tmp, resolver=good_resolver, max_bytes=1000,
                 opener=opener_for(mp3_resp(body=MP3 + b"\x00" * 5000)))
    assert e.value.status == lf.TOO_BIG and files(tmp) == []                                  # partial file deleted


def test_a_slow_or_interrupted_download_fails_and_leaves_nothing(tmp):
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a.mp3", tmp, resolver=good_resolver, deadline_s=-1, opener=opener_for(mp3_resp()))
    assert e.value.status == lf.FAILED and files(tmp) == []

    class Dies(FakeResp):
        def read(self, n):
            raise ConnectionResetError("boom")
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a.mp3", tmp, resolver=good_resolver,
                 opener=opener_for(Dies(200, {"Content-Type": "audio/mpeg"})))
    assert e.value.status == lf.FAILED and "boom" not in e.value.note and files(tmp) == []


@pytest.mark.parametrize("code", [403, 404, 410, 429, 500, 204])
def test_non_200_answers_are_failures(tmp, code):
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a.mp3", tmp, resolver=good_resolver, opener=opener_for(FakeResp(code, {}, b"x")))
    assert e.value.status == lf.FAILED and files(tmp) == []


@pytest.mark.parametrize("exc", [OSError("refused"), TimeoutError("slow"), socket.gaierror("x"),
                                 __import__("ssl").SSLCertVerificationError("bad cert"),
                                 __import__("http").client.BadStatusLine("junk")])
def test_connection_and_certificate_problems_are_failures_with_a_fixed_note(tmp, exc):
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a.mp3", tmp, resolver=good_resolver, opener=opener_for(exc))
    assert e.value.status == lf.FAILED and "bad cert" not in e.value.note and "refused" not in e.value.note


# ---------------------------------------------------------------------- redirects
def redirect(to):
    return FakeResp(302, {"Location": to}, b"")


def test_redirects_are_followed_and_every_hop_is_checked_and_pinned(tmp):
    calls = []
    res = {"a.example.org": "93.184.216.34", "cdn.example.net": "151.101.1.1"}
    resolver = lambda host, port, type=0: [(2, 1, 6, "", (res[host], port))]
    stored, _, _ = lf.fetch("https://a.example.org/s", tmp, resolver=resolver,
                            opener=opener_for(redirect("https://cdn.example.net/real.mp3"), mp3_resp(), calls=calls))
    assert [c[:2] for c in calls] == [("a.example.org", "93.184.216.34"), ("cdn.example.net", "151.101.1.1")]
    assert stored.endswith(".mp3")


@pytest.mark.parametrize("target", [
    "http://files.example.org/a.mp3", "https://127.0.0.1/a.mp3", "https://files.example.org:8443/a.mp3",
    "https://evil:pw@files.example.org/a.mp3", "ftp://files.example.org/a.mp3", "file:///etc/passwd",
    "https://localhost/a.mp3", "https://www.youtube.com/watch?v=1",
])
def test_a_redirect_to_a_forbidden_place_is_refused(tmp, target):
    calls = []
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a", tmp, resolver=good_resolver, opener=opener_for(redirect(target), calls=calls))
    assert e.value.status in (lf.BLOCKED, lf.PLATFORM) and len(calls) == 1 and files(tmp) == []   # only the first hop was requested


def test_a_redirect_to_a_name_that_resolves_privately_is_refused(tmp):
    resolver = lambda host, port, type=0: [(2, 1, 6, "", ("192.168.1.10" if host == "inner.example.org" else PUBLIC_IP, port))]
    calls = []
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a", tmp, resolver=resolver,
                 opener=opener_for(redirect("https://inner.example.org/a.mp3"), calls=calls))
    assert e.value.status == lf.BLOCKED and len(calls) == 1


def test_redirect_loops_and_chains_stop(tmp):
    with pytest.raises(lf.FetchError) as e:
        lf.fetch("https://files.example.org/a", tmp, resolver=good_resolver,
                 opener=opener_for(redirect("https://files.example.org/b")))
    assert e.value.status == lf.FAILED
    with pytest.raises(lf.FetchError):                                                          # redirect without a place to go
        lf.fetch("https://files.example.org/a", tmp, resolver=good_resolver, opener=opener_for(FakeResp(302, {}, b"")))


def test_relative_redirects_stay_on_the_checked_host(tmp):
    calls = []
    lf.fetch("https://files.example.org/dir/a", tmp, resolver=good_resolver,
             opener=opener_for(redirect("/other/song.mp3"), mp3_resp(), calls=calls))
    assert calls[1] == ("files.example.org", PUBLIC_IP, "/other/song.mp3")


def test_the_connection_goes_to_the_checked_address_not_the_name(monkeypatch):
    seen = []

    def fake_create(addr, timeout=None, **kw):
        seen.append(addr); raise OSError("stop here")
    monkeypatch.setattr(lf.socket, "create_connection", fake_create)
    conn = lf._Pinned("files.example.org", PUBLIC_IP, 5)
    with pytest.raises(OSError):
        conn.connect()
    assert seen == [(PUBLIC_IP, 443)] and conn.host == "files.example.org"                      # name kept for TLS and Host


# ---------------------------------------------------------------------- submissions and the worker
@pytest.fixture()
def c(monkeypatch):
    for lim in (main.login_limiter, main.user_login_limiter, main.submit_limiter, main.register_ip_limiter,
                main.register_all_limiter, main.verify_limiter, main.email_limiter):
        lim.hits.clear()
    monkeypatch.setattr(config, "SUBMIT_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(config, "LINK_FETCH", True)
    monkeypatch.setattr(config, "SMTP_HOST", "")
    with TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000)) as c:
        s = d.SessionLocal()
        s.query(d.Screening).delete(); s.query(d.Submission).delete(); s.query(d.Setting).delete(); s.commit(); s.close()
        for f in config.UPLOAD_DIR.glob("*"):
            f.unlink(missing_ok=True)
        assert c.post("/login", data={"username": "admin", "password": PW}, headers=H, follow_redirects=False).status_code == 303
        yield c


def guest(ip="198.51.100.7"):
    return TestClient(app, base_url="http://localhost:8000", client=(ip, 52000))


def submit(client, url="https://files.example.org/a.mp3", **kw):
    data = dict(youtube_username="yt_x", name="Ann", email="", title="T", artist="A", source_type="link", url=url,
                tier="free", agree="yes")
    data.update(kw)
    return client.post("/submit", data=data, headers=H, follow_redirects=False)


def latest():
    s = d.SessionLocal(); r = s.query(d.Submission).order_by(d.Submission.id.desc()).first(); s.close(); return r


def test_submitted_links_are_classified_straight_away(c):
    submit(guest(), "https://files.example.org/a.mp3"); assert latest().fetch_status == "queued"
    submit(guest("198.51.100.8"), "https://www.youtube.com/watch?v=abc"); assert latest().fetch_status == "platform"
    audio = ("a.mp3", MP3, "audio/mpeg")
    r = c.post("/submit", data=dict(youtube_username="yt_x", name="Ann", email="", title="T", artist="A", source_type="file",
                                    tier="free", agree="yes"), files={"audio": audio}, headers=H, follow_redirects=False)
    assert r.status_code == 303 and latest().fetch_status == "" and latest().source_type == "file"


def test_nothing_is_fetched_when_the_feature_is_off(c, monkeypatch):
    monkeypatch.setattr(config, "LINK_FETCH", False)
    submit(guest()); assert latest().fetch_status == ""


def _run_worker_once(**kw):
    s = d.SessionLocal()
    try:
        return lf.process_one(s, **kw)
    finally:
        s.close()


def test_the_worker_turns_a_fetched_link_into_a_screened_file(c):
    submit(guest()); sid = latest().id
    assert _run_worker_once(resolver=good_resolver, opener=opener_for(mp3_resp())) == 1
    s = d.SessionLocal(); sub = s.get(d.Submission, sid)
    assert sub.fetch_status == "done" and sub.source_type == "file" and sub.file_name.endswith(".mp3")
    assert (config.UPLOAD_DIR / sub.file_name).is_file() and sub.url == "https://files.example.org/a.mp3"
    assert "(from files.example.org)" in sub.original_filename
    scr = s.query(d.Screening).filter_by(submission_id=sid).one()
    assert scr.status == "PENDING" and scr.file_name == sub.file_name                         # now it is screened like an upload
    s.close()
    assert _run_worker_once(resolver=good_resolver, opener=opener_for(mp3_resp())) == 0       # nothing left to do


def test_a_link_that_is_not_a_media_file_stays_an_ordinary_link(c):
    submit(guest()); sid = latest().id
    _run_worker_once(resolver=good_resolver, opener=opener_for(FakeResp(200, {"Content-Type": "text/html"}, b"<html>")))
    r = d.SessionLocal().get(d.Submission, sid)
    assert (r.fetch_status, r.source_type, r.file_name) == ("not_media", "link", "") and r.fetch_note
    assert d.SessionLocal().query(d.Screening).count() == 0 and list(config.UPLOAD_DIR.glob("*")) == []


def test_a_blocked_address_is_recorded_and_never_requested(c):
    submit(guest(), "https://internal.example.org/a.mp3"); sid = latest().id
    calls = []
    _run_worker_once(resolver=resolver_for("10.1.2.3"), opener=opener_for(mp3_resp(), calls=calls))
    assert d.SessionLocal().get(d.Submission, sid).fetch_status == "blocked" and calls == []


def test_a_crash_inside_the_fetch_is_contained(c):
    submit(guest()); sid = latest().id
    assert _run_worker_once(resolver=good_resolver, opener=opener_for(RuntimeError("kaboom"))) == 1
    r = d.SessionLocal().get(d.Submission, sid)
    assert r.fetch_status == "failed" and "kaboom" not in r.fetch_note and r.source_type == "link"


def test_a_song_edited_or_rejected_while_downloading_is_not_overwritten(c):
    submit(guest()); sid = latest().id

    def edit_during_download(host, ip, path, timeout):
        s = d.SessionLocal(); s.get(d.Submission, sid).url = "https://other.example.org/b.mp3"; s.commit(); s.close()
        return FakeConn(), mp3_resp()
    _run_worker_once(resolver=good_resolver, opener=edit_during_download)
    r = d.SessionLocal().get(d.Submission, sid)
    assert r.source_type == "link" and r.file_name == "" and list(config.UPLOAD_DIR.glob("*")) == []   # the stale download was discarded

    submit(guest("198.51.100.9")); sid2 = latest().id

    def reject_during_download(host, ip, path, timeout):
        s = d.SessionLocal(); s.get(d.Submission, sid2).status = "rejected"; s.commit(); s.close()
        return FakeConn(), mp3_resp()
    s = d.SessionLocal(); s.query(d.Submission).filter_by(id=sid).update({"fetch_status": ""}); s.commit(); s.close()
    _run_worker_once(resolver=good_resolver, opener=reject_during_download)
    assert d.SessionLocal().get(d.Submission, sid2).source_type == "link" and list(config.UPLOAD_DIR.glob("*")) == []


def test_only_live_songs_in_tonights_show_are_fetched(c):
    submit(guest()); sid = latest().id
    s = d.SessionLocal(); s.get(d.Submission, sid).status = "rejected"; s.commit(); s.close()
    calls = []
    assert _run_worker_once(resolver=good_resolver, opener=opener_for(mp3_resp(), calls=calls)) == 0 and calls == []


def test_half_finished_fetches_are_requeued_after_a_restart(c):
    submit(guest()); sid = latest().id
    s = d.SessionLocal(); s.get(d.Submission, sid).fetch_status = "fetching"; s.commit()
    assert lf.requeue_interrupted(s) == 1; s.close()
    assert d.SessionLocal().get(d.Submission, sid).fetch_status == "queued"


def test_editing_a_link_or_swapping_it_for_a_file_resets_the_link_check(c):
    submit(guest()); r = latest()
    g = guest()
    s = d.SessionLocal(); s.get(d.Submission, r.id).fetch_status = "not_media"; s.commit(); s.close()
    r2 = g.post(f"/s/{r.edit_token}/edit", data=dict(title="T", artist="A", note="", source_type="link",
                                                    url="https://www.youtube.com/watch?v=1", agree="yes"), headers=H, follow_redirects=False)
    assert r2.status_code == 303 and latest().fetch_status == "platform"
    r3 = g.post(f"/s/{r.edit_token}/edit", data=dict(title="T", artist="A", note="", source_type="link",
                                                    url="https://files.example.org/new.mp3", agree="yes"), headers=H, follow_redirects=False)
    assert r3.status_code == 303 and latest().fetch_status == "queued"
    r4 = g.post(f"/s/{r.edit_token}/edit", data=dict(title="T", artist="A", note="", source_type="file", agree="yes"),
                files={"audio": ("b.mp3", MP3, "audio/mpeg")}, headers=H, follow_redirects=False)
    assert r4.status_code == 303 and latest().fetch_status == "" and latest().source_type == "file"


def test_moderators_see_what_the_link_check_found(c):
    submit(guest(), "https://www.youtube.com/watch?v=abc")
    page = c.get("/admin").text
    assert "Link check:" in page and "Video or music site: can&#39;t be screened" in page or "Video or music site" in page
    submit(guest("198.51.100.20")); sid = latest().id
    _run_worker_once(resolver=good_resolver, opener=opener_for(mp3_resp()))
    page = c.get("/admin").text
    assert "Fetched from the link and screened by ChaosShield" in page and "files.example.org/a.mp3" in page
    assert f'/admin/{sid}/ask-audio' not in page                                                 # it is a file now: nothing to swap


# ---------------------------------------------------------------------- "ask for an audio file"
def owned_link_song(client, name="audio_owner", email="owner@example.com", verified=1):
    s = d.SessionLocal()
    u = s.query(d.User).filter_by(username=name).first() or accounts.create_user(s, name, PW + "!", "submitter")
    u.email, u.email_verified = email, verified
    s.commit(); uid = u.id; s.close()
    assert submit(client, "https://www.youtube.com/watch?v=abc").status_code == 303
    s = d.SessionLocal(); row = s.query(d.Submission).order_by(d.Submission.id.desc()).first()
    row.user_id = uid; s.commit(); sid = row.id; s.close()
    return sid


def ask(client, sid):
    return client.post(f"/admin/{sid}/ask-audio", headers=H, follow_redirects=False)


def test_asking_a_signed_in_submitter_for_audio_sends_the_song_back_with_the_request(c):
    sid = owned_link_song(guest())
    r = ask(c, sid)
    assert r.status_code == 303 and r.headers["location"].startswith("/admin?ok=")
    s = d.SessionLocal(); row = s.get(d.Submission, sid); s.close()
    assert row.status == "needs_edit" and row.moderator_note == main.ASK_AUDIO_TEXT
    assert "audio file" in row.moderator_note and "MP3" in row.moderator_note and "video file also works" in row.moderator_note


def test_asking_a_guest_rejects_the_song_with_the_same_request_as_its_note(c):
    g = guest(); submit(g); sid = latest().id; tok = latest().edit_token
    r = ask(c, sid)
    assert r.status_code == 303 and "ok=" in r.headers["location"]
    row = d.SessionLocal().get(d.Submission, sid)
    assert row.status == "rejected" and row.moderator_note == main.ASK_AUDIO_GUEST_NOTE
    assert "submit again with an audio file" in g.get(f"/s/{tok}").text                          # the guest sees it on their status page


def test_ask_for_audio_works_on_approved_links_and_pulls_them_out_of_the_queue(c):
    sid = owned_link_song(guest())
    c.post(f"/admin/{sid}/approve", headers=H)
    assert d.SessionLocal().get(d.Submission, sid).status == "approved"
    assert ask(c, sid).status_code == 303
    assert d.SessionLocal().get(d.Submission, sid).status == "needs_edit"


def test_ask_for_audio_is_only_for_links_in_review_and_only_for_moderators(c):
    sid = owned_link_song(guest())
    s = d.SessionLocal(); s.get(d.Submission, sid).source_type = "file"; s.get(d.Submission, sid).file_name = "x.mp3"; s.commit(); s.close()
    assert ask(c, sid).status_code == 409                                                        # a file needs no swapping
    s = d.SessionLocal(); s.get(d.Submission, sid).source_type = "link"; s.get(d.Submission, sid).status = "played"; s.commit(); s.close()
    assert ask(c, sid).status_code == 409
    s = d.SessionLocal(); s.get(d.Submission, sid).status = "needs_edit"; s.commit(); s.close()
    assert ask(c, sid).status_code == 409                                                        # already waiting on them
    s = d.SessionLocal(); s.get(d.Submission, sid).status = "pending"; s.commit(); s.close()
    assert ask(guest("198.51.100.30"), sid).status_code in (303, 401, 403)
    assert d.SessionLocal().get(d.Submission, sid).status == "pending"                           # a stranger changed nothing
    assert c.post(f"/admin/{sid}/ask-audio", follow_redirects=False).status_code == 403          # CSRF check applies
    reg = guest("198.51.100.31")                                                                 # nor can a submitter account
    reg.post("/register", data=dict(username="plain_sub", email="", password="a long submitter passphrase",
                                    confirm_password="a long submitter passphrase"), headers=H, follow_redirects=False)
    assert ask(reg, sid).status_code in (303, 401, 403) and d.SessionLocal().get(d.Submission, sid).status == "pending"


def test_the_button_appears_only_on_link_rows_and_the_audit_trail_records_it(c):
    sid = owned_link_song(guest())
    page = c.get("/admin").text
    assert f'formaction="/admin/{sid}/ask-audio"' in page and "Ask for audio file" in page
    ask(c, sid)
    assert "Asked a submitter for an audio file instead of a link" in c.get("/admin/audit").text
    submit(guest("198.51.100.40"), "https://www.youtube.com/watch?v=zzz")
    g = latest()
    assert f'formaction="/admin/{g.id}/ask-audio"' in c.get("/admin").text and "rejects it with a request to submit again as a file" in c.get("/admin").text


# ---------------------------------------------------------------------- submission timestamps
def test_submission_times_show_on_staff_pages_and_the_status_page_but_not_the_public_queue(c):
    from datetime import datetime
    submit(guest()); row = latest()
    s = d.SessionLocal(); s.get(d.Submission, row.id).created_at = datetime(2026, 12, 17, 21, 5, 9); s.commit(); s.close()
    stamp_html = '<time class="stamp" datetime="2026-12-17T21:05:09Z" title="2026-12-17 21:05 UTC">2026-12-17 21:05 UTC</time>'
    assert "submitted " + stamp_html in c.get("/admin").text
    s = d.SessionLocal(); s.get(d.Submission, row.id).status = "approved"; s.commit(); s.close()
    assert stamp_html in c.get("/operator").text
    assert "Submitted " + stamp_html in guest().get(f"/s/{row.edit_token}").text
    assert 'class="stamp"' not in guest().get("/queue").text                                  # the public never sees these
    page = c.get("/admin/shows/" + str(row.show_id)).text
    assert stamp_html in page and "<th>Submitted</th>" in page


def test_the_time_script_is_served_and_allowed_by_the_page_policy(c):
    r = c.get("/")
    assert "time.js" in r.text and "script-src 'self'" in r.headers["content-security-policy"]
    js = c.get("/static/time.js"); assert js.status_code == 200 and "toLocaleString" in js.text


# ---------------------------------------------------------------------- permanent delete of removed songs
def _removed_song(c, **fields):
    submit(guest()); row = latest()
    s = d.SessionLocal(); r = s.get(d.Submission, row.id); r.status = "removed"; r.show_id = shows.current_id(s)
    for k, v in fields.items():
        setattr(r, k, v)
    s.commit(); s.close()
    return row.id


def _delete(client, sid):
    return client.post(f"/admin/{sid}/delete-permanently", headers=H, follow_redirects=False)


def test_an_administrator_can_erase_a_removed_song_with_its_file_and_screening(c):
    f = config.UPLOAD_DIR / "gone.mp3"; f.write_bytes(MP3)
    sid = _removed_song(c, source_type="file", file_name="gone.mp3")
    s = d.SessionLocal(); s.add(d.Screening(submission_id=sid, file_name="gone.mp3", status="PASSED")); s.commit(); s.close()
    page = c.get("/admin").text
    assert f'action="/admin/{sid}/delete-permanently"' in page and "Delete permanently" in page and 'data-remember="refused"' in page
    assert _delete(c, sid).status_code == 303
    s = d.SessionLocal()
    assert s.get(d.Submission, sid) is None and s.query(d.Screening).filter_by(submission_id=sid).count() == 0
    s.close(); assert not f.exists()
    assert "Permanently deleted a removed song" in c.get("/admin/audit").text


def test_only_removed_unpaid_songs_can_be_erased(c):
    submit(guest()); live = latest().id
    assert _delete(c, live).status_code == 409                                                 # still in the queue: refused
    paid = _removed_song(c, payment_status="paid", price_cents=700)
    assert _delete(c, paid).status_code == 409 and d.SessionLocal().get(d.Submission, paid) is not None
    assert f"/admin/{paid}/delete-permanently" not in c.get("/admin").text                     # no button for a paid one
    s = d.SessionLocal(); s.get(d.Submission, paid).payment_status = "refunded"; s.commit(); s.close()
    assert _delete(c, paid).status_code == 303 and d.SessionLocal().get(d.Submission, paid) is None
    assert _delete(c, 99999).status_code == 404


def test_only_administrators_can_erase_and_the_origin_check_applies(c):
    sid = _removed_song(c)
    assert c.post(f"/admin/{sid}/delete-permanently", follow_redirects=False).status_code == 403     # no Origin header
    s = d.SessionLocal(); accounts.create_user(s, "mod_del", PW + "!", "moderator"); s.close()
    m = TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50001))
    assert m.post("/login", data={"username": "mod_del", "password": PW + "!"}, headers=H, follow_redirects=False).status_code == 303
    assert "Delete permanently" not in m.get("/admin").text and "Refused and removed" in m.get("/admin").text
    assert _delete(m, sid).status_code == 403 and _delete(guest(), sid).status_code in (303, 401, 403)
    assert d.SessionLocal().get(d.Submission, sid) is not None


def test_the_removed_section_folds_and_remembers_its_state(c):
    _removed_song(c)
    page = c.get("/admin").text
    assert '<details class="collapsible" data-remember="refused">' in page and "<summary><h2>Refused and removed (1)" in page
    assert "fold.js" in page and "details.collapsible" in c.get("/static/style.css").text
    fold = c.get("/static/fold.js")
    assert fold.status_code == 200 and "localStorage" in fold.text and "details[data-remember]" in fold.text


# ---------------------------------------------------------------------- refusals explain themselves and are logged
import logging


@pytest.fixture()
def behind_cloudflare(monkeypatch):
    monkeypatch.setattr(config, "BASE_URL", "https://queue.example.org")
    monkeypatch.setattr(config, "TRUST_CF_CONNECTING_IP", True)
    monkeypatch.setattr(config, "EXTRA_ORIGINS", set())
    return {"cf-visitor": '{"scheme":"http"}'}


def test_plain_http_visitors_are_sent_to_the_secure_address(c, behind_cloudflare):
    g = guest()
    r = g.get("/queue?x=1", headers=behind_cloudflare, follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"] == "https://queue.example.org/queue?x=1"
    assert g.head("/", headers=behind_cloudflare, follow_redirects=False).headers["location"] == "https://queue.example.org/"
    r = g.post("/submit", data={"name": "x"}, headers={**behind_cloudflare, "origin": "http://queue.example.org"})
    assert r.status_code == 400 and "Please use the secure address" in r.text and 'href="https://queue.example.org/"' in r.text
    assert "text/html" in r.headers["content-type"]
    # https visitors (or no Cloudflare header at all) are left alone
    assert g.get("/queue", headers={"cf-visitor": '{"scheme":"https"}'}, follow_redirects=False).status_code == 200
    assert g.get("/queue", follow_redirects=False).status_code == 200


def test_the_redirect_only_applies_behind_cloudflare_with_an_https_site(c, monkeypatch, behind_cloudflare):
    monkeypatch.setattr(config, "TRUST_CF_CONNECTING_IP", False)
    assert guest().get("/queue", headers=behind_cloudflare, follow_redirects=False).status_code == 200
    monkeypatch.setattr(config, "TRUST_CF_CONNECTING_IP", True); monkeypatch.setattr(config, "BASE_URL", "http://localhost:8000")
    assert guest().get("/queue", headers=behind_cloudflare, follow_redirects=False).status_code == 200


@pytest.mark.parametrize("origin", ["http://queue.example.org", "https://evil.example", "null", None])
def test_a_form_from_the_wrong_address_gets_an_explanation_and_a_log_line(c, behind_cloudflare, caplog, origin):
    caplog.set_level(logging.INFO)
    headers = {"origin": origin} if origin else {}
    r = guest().post("/submit", data={"name": "Private Person"}, headers=headers)
    assert r.status_code == 403 and "We couldn&#39;t send that" in r.text or "We couldn't send that" in r.text
    assert 'href="https://queue.example.org/"' in r.text and "text/html" in r.headers["content-type"]
    assert "origin" in caplog.text and "Private Person" not in caplog.text


def test_an_incomplete_form_is_explained_not_dumped_as_json(c):
    r = guest().post("/submit", data={"source_type": "link"}, headers=H)                    # no name at all
    assert r.status_code == 422 and "text/html" in r.headers["content-type"]
    assert "The form wasn" in r.text and "your name" in r.text and "tell the hosts which phone or browser" in r.text
    j = guest().post("/submit", json={"nope": 1}, headers=H)                                # API-style callers keep JSON
    assert j.status_code == 422 and "detail" in j.json()


def test_a_too_large_upload_is_explained(c):
    r = guest().post("/submit", data={"name": "x"}, headers={**H, "content-length": str((config.MAX_UPLOAD_MB + 50) * 1024 * 1024)})
    assert r.status_code == 413 and "That file is too large" in r.text and f"{config.MAX_UPLOAD_MB} MB" in r.text


def test_the_ten_minute_limit_keeps_the_form_and_says_why(c, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(main.submit_limiter, "limit", 0)
    r = submit(guest(), title="Kept title", name="Kept Name")
    assert r.status_code == 429 or r.status_code == 200
    page = guest().post("/submit", data=dict(youtube_username="yt_x", name="Kept Name", email="", title="Kept title", artist="A",
                                            source_type="link", url="https://files.example.org/a.mp3", tier="free", agree="yes"),
                        headers=H)
    assert page.status_code == 429 and "Several submissions have come from your connection" in page.text
    assert 'value="Kept title"' in page.text and 'value="Kept Name"' in page.text
    assert "rate_limit" in caplog.text and "Kept Name" not in caplog.text


@pytest.mark.parametrize("message, code", [
    ("Submissions are closed right now.", "closed"), ("Please enter your YouTube username (the name you use in the live chat).", "youtube_name"),
    ("That YouTube username is too long (up to 100 characters).", "youtube_name"), ("You already have 2 songs in tonight's show", "person_limit"),
    ("The free queue is full right now. Skip and Priority Skip are still open", "free_full"),
    ("The queue is full right now, so no new songs are being accepted.", "queue_full"),
    ("Please enter a valid http(s) link.", "link_invalid"), ("File is larger than 95 MB.", "upload_too_large"),
    ("That file does not look like valid audio.", "upload_not_audio"), ("Please confirm you have permission to share this music and agree to the terms.", "terms"),
    ("An email address is required for paid options (for your receipt).", "email_required"), ("something unexpected", "other"),
])
def test_refusal_reasons_are_logged_as_short_codes(message, code):
    assert main._refusal_code(message) == code


def test_a_refused_submission_logs_only_the_reason(c, caplog):
    caplog.set_level(logging.INFO)
    r = guest().post("/submit", data=dict(youtube_username="", name="Secret Name", email="secret@example.com", title="Secret Song",
                                         artist="A", source_type="link", url="https://files.example.org/a.mp3", tier="free", agree="yes"),
                     headers=H)
    assert r.status_code == 400
    assert "submission refused: youtube_name (tier=free, source=link)" in caplog.text
    for private in ("Secret Name", "secret@example.com", "Secret Song", "files.example.org"):
        assert private not in caplog.text


def test_the_app_logger_actually_emits_info_lines_and_registration_logs_no_address(c, caplog):
    lg = logging.getLogger("chaosqueue")
    assert lg.isEnabledFor(logging.INFO) and lg.handlers                                       # visible in `docker compose logs`
    caplog.set_level(logging.INFO)
    g = guest("203.0.113.77")
    g.post("/register", data=dict(username="logcheck_user", email="logcheck@example.com", password="a long submitter passphrase",
                                  confirm_password="a long submitter passphrase"), headers=H, follow_redirects=False)
    assert "logcheck_user" in caplog.text and "203.0.113.77" not in caplog.text


def test_a_refusal_is_an_alert_box_that_says_nothing_was_sent_and_the_form_gives_sending_feedback(c):
    g = guest("203.0.113.90")
    page = g.get("/").text
    assert 'id="sending"' in page and 'role="status"' in page                  # shown by submit.js while the upload runs
    assert 'id="problem"' not in page                                          # no alert on a fresh form
    r = g.post("/submit", data=dict(youtube_username="", name="N", email="", title="T", artist="A",
                                    source_type="link", url="https://files.example.org/a.mp3", tier="free", agree="yes"),
               headers=H)
    assert r.status_code == 400
    assert 'id="problem"' in r.text and 'role="alert"' in r.text and "Your song was not sent." in r.text
    js = g.get("/static/submit.js").text if g.get("/static/submit.js").status_code == 200 else ""
    assert "pageshow" in js and "scrollIntoView" in js                         # unlocks on Back; scrolls the alert into view


def test_the_youtube_name_field_says_it_is_the_chat_name_and_what_happens_if_we_cannot_find_you(c):
    page = guest("203.0.113.91").get("/").text
    assert "the name you are in chat with" in page
    assert "If we don&#39;t see you in chat, we may skip past your song." in page or "If we don't see you in chat, we may skip past your song." in page


def test_the_chaosvault_lists_every_song_played_and_folds_away_in_both_views(c):
    from datetime import datetime, timedelta
    from app import shows
    db = d.SessionLocal(); sid = shows.current_id(db); t0 = datetime(2026, 1, 1, 20, 0)
    for n in range(14):
        db.add(d.Submission(submitter_name="Ann", source_type="link", url=f"https://files.example.org/{n}.mp3",
                            title=f"Vault song {n:02d}", artist="A", tier="free", price_cents=0, payment_status="none",
                            status="played", played_at=t0 + timedelta(minutes=n), show_id=sid))
    db.commit(); db.close()
    staff, public = c.get("/admin").text, guest("203.0.113.92").get("/queue").text
    assert '<details class="collapsible" data-remember="vault">' in staff                          # folded by default in two columns
    assert '<details class="collapsible" data-remember="vault" open>' in public
    for page in (staff, public):
        assert "(14 played)" in page
        assert page.count("Vault song ") - page.count('data-filter="Vault song ') == 14      # every one, not just the latest ten
    assert "fold.js" in public and "fold.js" in staff                        # remembers open/closed across the 30 s refresh


# ---------------------------------------------------------------------- refused and removed songs; live status page
def _song_with(status, **fields):
    submit(guest("203.0.113.%d" % (100 + len(fields) + len(status)))); row = latest()
    s = d.SessionLocal(); r = s.get(d.Submission, row.id); r.status = status; r.show_id = shows.current_id(s)
    for k, v in fields.items():
        setattr(r, k, v)
    s.commit(); tok = r.edit_token; s.close()
    return row.id, tok


def test_refused_and_removed_songs_share_one_staff_only_section_below_the_chaosvault(c):
    removed, _ = _song_with("removed", title="Gone song", moderator_note="Asked to leave")
    refused, _ = _song_with("rejected", title="Nope song", moderator_note="Not our style")
    page = c.get("/admin").text
    assert "Refused and removed (2)" in page and 'data-remember="refused"' in page
    assert page.index('data-remember="vault"') < page.index('data-remember="refused"')          # below ChaosVault
    assert "Reason given: Not our style" in page and "Removal note: Asked to leave" in page
    assert f'action="/admin/{removed}/restore"' in page and f'action="/admin/{refused}/restore"' in page
    assert "Removed from the queue (" not in page and "Rejected paid submissions" not in page   # the old sections are gone
    assert "Gone song" in c.get("/operator").text and "Refused and removed (2)" in c.get("/operator").text
    for who in (guest("203.0.113.120"),):                                                      # the public never sees them
        q = who.get("/queue").text
        assert "Refused and removed" not in q and "Gone song" not in q and "Nope song" not in q
        assert who.get("/admin", follow_redirects=False).status_code in (303, 401, 403)


def test_a_paid_refused_song_still_offers_the_administrator_a_refund(c):
    sid, _ = _song_with("rejected", tier="skip", price_cents=700, payment_status="paid")
    page = c.get("/admin").text
    assert f'action="/admin/{sid}/refund"' in page and "Refund $7.00" in page


def test_the_moderator_page_notices_when_a_refused_song_is_removed_or_restored(c):
    from app import queues
    sid, _ = _song_with("rejected")
    s = d.SessionLocal(); one = queues.fingerprint(s)
    s.get(d.Submission, sid).status = "removed"; s.commit(); two = queues.fingerprint(s)
    s.get(d.Submission, sid).status = "pending"; s.commit(); three = queues.fingerprint(s); s.close()
    assert len({one, two, three}) == 3                  # rejected and removed songs are part of what the page shows


def test_the_submitters_status_page_updates_itself_when_the_status_changes(c):
    sid, tok = _song_with("pending")
    page = guest("203.0.113.130").get(f"/s/{tok}")
    assert f'data-pulse="/s/{tok}/pulse"' in page.text and "updates by itself" in page.text and "submitted.js" in page.text
    mark = page.text.split('data-mark="')[1].split('"')[0]
    pulse = guest("203.0.113.131").get(f"/s/{tok}/pulse")
    assert pulse.status_code == 200 and pulse.json() == {"v": mark} and pulse.headers["cache-control"] == "no-store"
    assert set(pulse.json()) == {"v"}                                                          # a digest only: no names or titles
    s = d.SessionLocal(); r = s.get(d.Submission, sid); r.status = "approved"; r.updated_at = d.utcnow(); s.commit(); s.close()
    assert guest("203.0.113.132").get(f"/s/{tok}/pulse").json()["v"] != mark                   # the page will reload itself
    s = d.SessionLocal(); s.get(d.Submission, sid).status = "played"; s.commit(); s.close()
    assert "data-pulse" not in guest("203.0.113.133").get(f"/s/{tok}").text                    # finished: nothing more to wait for
    assert guest("203.0.113.134").get("/s/" + "x" * 30 + "/pulse").status_code == 404
    js = guest("203.0.113.135").get("/static/submitted.js").text
    assert "location.reload()" in js and "visibilityState" in js


# ---------------------------------------------------------------------- moderator page: two columns or the single list
def test_the_moderator_page_is_two_columns_by_default_with_a_switch_to_the_single_list(c):
    _song_with("removed", title="Gone song")
    page = c.get("/admin").text
    assert '<div class="cols two" id="cols">' in page and 'id="colstoggle"' in page
    left, right = page.split('<div class="col colL">')[1].split('<div class="col colR">')
    right = right.split('<script')[0]
    for mark in ("Now playing", "chaospass.png", "Free queue (", 'data-remember="vault"'):
        assert mark in left and mark not in right                          # paid and free queues, with the vault below them
    for mark in ("chaostrack.png", 'data-remember="refused"'):
        assert mark in right and mark not in left                          # moderation queue, with removed items below it
    assert left.index("chaospass.png") < left.index("Free queue (") < left.index('data-remember="vault"')
    assert right.index("chaostrack.png") < right.index('data-remember="refused"')
    css, js = c.get("/static/style.css").text, c.get("/static/admin.js").text
    assert ".cols.two{display:grid" in css and ".cols.one>.col{display:contents}" in css and "max-width:1000px" in css
    for n in range(1, 9):
        assert f".o{n}{{order:{n}}}" in css                                # the single list keeps its original order
    assert "cq-layout" in js and "colstoggle" in js
    ops = c.get("/operator").text
    assert 'id="cols"' not in ops                                          # the operator console is unchanged


# ---------------------------------------------------------------------- the moderator page notices everything its cards show
def test_a_payment_arriving_refreshes_the_moderator_page(c):
    sid, _ = _song_with("pending", tier="skip", price_cents=700, payment_status="pending", title="Paying song")
    page = c.get("/admin").text
    drawn_from = page.split('data-live-queue="')[1].split('"')[0]
    assert "Awaiting payment" in page and c.get("/admin/pulse").json()["v"] == drawn_from      # nothing changed: no reload
    s = d.SessionLocal(); main.mark_paid(s, s.get(d.Submission, sid), "pi_test"); s.close()      # what the Stripe webhook does
    assert c.get("/admin/pulse").json()["v"] != drawn_from
    page = c.get("/admin").text
    assert "Awaiting payment" not in page and f'action="/admin/{sid}/approve"' in page


def test_screening_link_checks_and_warning_notes_refresh_the_moderator_page_but_scan_progress_does_not(c):
    from app import queues
    sid, _ = _song_with("pending", title="Checked song")
    s = d.SessionLocal(); seen = [queues.fingerprint(s)]
    def changed():
        s.commit(); seen.append(queues.fingerprint(s)); return seen[-1] != seen[-2]
    sub = s.get(d.Submission, sid)
    sub.fetch_status = "fetching"; assert changed()
    sub.fetch_note = "too large"; assert changed()
    sub.warning_note = "strobe at 1:10"; assert changed()
    job = d.Screening(submission_id=sid, file_name="a.mp3", status="PENDING"); s.add(job); assert changed()
    job.status = "SCANNING"; assert changed()
    job.progress = 0.4; assert not changed()                    # a percentage tick must not reload the page every few seconds
    job.status = "PASSED"; assert changed()
    s.close()


def test_the_moderator_page_does_not_reload_over_a_preview_that_is_playing(c):
    js = c.get("/static/admin.js").text
    assert "querySelectorAll('audio')" in js and "!a.paused" in js
