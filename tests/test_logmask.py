"""The access log must not record the OBS player key, media grants or submitters' private edit links."""
import logging
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from app import logmask

KEY = "SUPER-SECRET-PLAYER-KEY-123"
GRANT = "grant.payload.sig-456"
EDIT = "EDIT-TOKEN-abc_DEF-789"


@pytest.mark.parametrize("raw,expected", [
    (f"/shield/player/state?key={KEY}", "/shield/player/state?key=***"),
    (f"/player?key={KEY}", "/player?key=***"),
    (f"/shield/media/7/audio?key={KEY}&g={GRANT}", "/shield/media/7/audio?key=***&g=***"),
    (f"/x?a=1&KEY={KEY}&b=2", "/x?a=1&KEY=***&b=2"),                                   # any case, other params kept
    (f"/x?token={KEY}", "/x?token=***"), (f"/x?access_token={KEY}&password=hunter2", "/x?access_token=***&password=***"),
    (f"/s/{EDIT}", "/s/***"), (f"/s/{EDIT}/edit", "/s/***/edit"), (f"/s/{EDIT}?paid=1", "/s/***?paid=1"),
    # things that look similar but are not secrets stay readable for troubleshooting
    ("/queue", "/queue"), ("/overlay?view=queue", "/overlay?view=queue"), ("/x?monkey=banana", "/x?monkey=banana"),
    ("/x?msg=Saved&ok=1", "/x?msg=Saved&ok=1"), ("/static/style.css", "/static/style.css"), ("/s/", "/s/"),
    ("/admin/12/approve", "/admin/12/approve"), ("/x?keyboard=1&gold=2", "/x?keyboard=1&gold=2"),
])
def test_mask_table(raw, expected):
    assert logmask.mask(raw) == expected


def _uvicorn_record(path):
    """Shaped exactly like the record uvicorn emits for each request."""
    return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                             ("172.18.0.1:51000", "GET", path, "1.1", 200), None)


def test_filter_cleans_the_formatted_line_and_keeps_the_rest():
    r = _uvicorn_record(f"/shield/media/3/video?key={KEY}&g={GRANT}")
    assert logmask.MaskSecrets().filter(r) is True
    line = r.getMessage()
    assert KEY not in line and GRANT not in line
    assert line == '172.18.0.1:51000 - "GET /shield/media/3/video?key=***&g=*** HTTP/1.1" 200'
    e = _uvicorn_record(f"/s/{EDIT}/edit"); logmask.MaskSecrets().filter(e)
    assert EDIT not in e.getMessage() and '"GET /s/***/edit HTTP/1.1"' in e.getMessage()


def test_filter_also_cleans_preformatted_lines_and_dict_args():
    r = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, f'bad request "GET /player?key={KEY} HTTP/1.1"', (), None)
    logmask.MaskSecrets().filter(r)
    assert KEY not in r.getMessage() and "key=***" in r.getMessage()
    d = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, "%(p)s", ({"p": f"/x?key={KEY}"},), None)
    logmask.MaskSecrets().filter(d)
    assert KEY not in d.getMessage()


def test_a_line_is_withheld_if_masking_ever_fails(monkeypatch):
    def boom(_):
        raise RuntimeError("nope")
    monkeypatch.setattr(logmask, "mask", boom)
    r = _uvicorn_record(f"/player?key={KEY}")
    assert logmask.MaskSecrets().filter(r) is True
    assert KEY not in r.getMessage() and "withheld" in r.getMessage()


def test_install_is_idempotent_and_importing_the_app_installs_it():
    import app.main  # noqa: F401
    logmask.install(); logmask.install()
    for name in ("uvicorn.access", "uvicorn.error"):
        assert sum(isinstance(f, logmask.MaskSecrets) for f in logging.getLogger(name).filters) == 1


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def _get(url):
    try:
        return urllib.request.urlopen(url, timeout=5).status
    except urllib.error.HTTPError as e:
        return e.code


def test_a_real_uvicorn_never_writes_the_secrets(tmp_path):
    """Start the real server (the way the Dockerfile does), send requests carrying secrets, read what it logged."""
    port, out = _free_port(), tmp_path / "server.log"
    env = dict(os.environ, DATA_DIR=str(tmp_path / "data"), BASE_URL=f"http://127.0.0.1:{port}", PAYMENT_MODE="off",
               ADMIN_PASSWORD="a-long-enough-test-password", SHIELD_PLAYER_TOKEN="pk-" + "x" * 30)
    (tmp_path / "data").mkdir()
    with open(out, "wb") as fh:
        proc = subprocess.Popen([sys.executable, "-I", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                                env=env, stdout=fh, stderr=subprocess.STDOUT, cwd=os.getcwd())
        try:
            for _ in range(100):                                   # wait for it to come up (up to ~20 s)
                try:
                    if _get(f"http://127.0.0.1:{port}/login") == 200:
                        break
                except OSError:
                    time.sleep(0.2)
            else:
                pytest.fail("server did not start:\n" + out.read_text()[-800:])
            base = f"http://127.0.0.1:{port}"
            _get(f"{base}/shield/player/state?key={KEY}")
            _get(f"{base}/shield/media/1/audio?key={KEY}&g={GRANT}")
            _get(f"{base}/player?key={KEY}")
            _get(f"{base}/s/{EDIT}")
            _get(f"{base}/s/{EDIT}/edit?paid=1")
            _get(f"{base}/queue")
            time.sleep(0.5)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    log = out.read_text()
    for secret in (KEY, GRANT, EDIT):
        assert secret not in log, f"{secret} leaked:\n{log[-1200:]}"
    assert "GET /shield/player/state?key=*** HTTP/1.1" in log
    assert "GET /shield/media/1/audio?key=***&g=*** HTTP/1.1" in log
    assert "GET /s/*** HTTP/1.1" in log and "GET /s/***/edit?paid=1 HTTP/1.1" in log
    assert '"GET /queue HTTP/1.1" 200' in log                          # ordinary lines are untouched
