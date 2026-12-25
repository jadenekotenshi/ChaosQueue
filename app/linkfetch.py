"""Fetch a submitted link's media file so ChaosShield can screen it (direct file links only).

A link that points straight at an audio or video file is downloaded by the ChaosShield worker, saved like an upload,
and the submission becomes a file submission: from then on it is screened, authorized and played like any upload.
Links to video sites (YouTube and similar) are NOT fetched: their terms and platform protections don't allow it, and
they can't be screened. Web pages that merely contain a player are not media files either; both stay ordinary links
that a moderator vets by eye.

The address is untrusted input fetched by a server on a private network, so every request is constrained:
  * https only, port 443 only, no user:password in the address, no raw IP addresses
  * the name is resolved here and EVERY answer must be a public address (no private, loopback, link-local, carrier-NAT,
    multicast, reserved or tunnelled-IPv4 addresses); the connection then goes to that checked address, so the name
    can't be pointed somewhere else between the check and the connection (DNS rebinding)
  * redirects are followed by hand (at most 3) and each hop is checked the same way
  * a size cap, an overall time cap and a per-read time cap; the content type must look like media and the first bytes
    must match the file type, so web pages and other files are refused before the download is stored
  * nothing the remote server says (headers, error text) is shown or logged beyond a short fixed reason
The downloaded file is then probed and decoded by ChaosShield exactly like an upload (unreadable media fails closed).
"""
from __future__ import annotations

import http.client
import ipaddress
import logging
import re
import secrets
import socket
import ssl
import time
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from . import branding, config

log = logging.getLogger("chaosqueue")

MAX_REDIRECTS = 3
READ_TIMEOUT_S = 20

# Sites whose media can't be fetched or screened here. Matched on the domain and its subdomains.
PLATFORM_DOMAINS = (
    "youtube.com", "youtu.be", "youtube-nocookie.com", "vimeo.com", "twitch.tv", "tiktok.com", "instagram.com",
    "facebook.com", "fb.watch", "fb.com", "twitter.com", "x.com", "dailymotion.com", "spotify.com", "soundcloud.com",
    "bandcamp.com", "apple.com", "deezer.com", "tidal.com", "bilibili.com", "reddit.com", "redd.it", "netflix.com",
    "disneyplus.com", "primevideo.com", "kick.com", "rumble.com", "odysee.com", "nicovideo.jp",
)

# fetch_status values stored on the submission
QUEUED, FETCHING, DONE = "queued", "fetching", "done"
PLATFORM, NOT_MEDIA, BLOCKED, TOO_BIG, FAILED = "platform", "not_media", "blocked", "too_big", "failed"

LABELS = {
    QUEUED: "Link check queued",
    FETCHING: "Fetching the file to screen it",
    DONE: branding.text("Fetched from the link and screened by ChaosShield"),
    PLATFORM: "Video or music site: can't be screened",
    NOT_MEDIA: "Not a direct media file (a web page?): can't be screened",
    BLOCKED: "Address not allowed: not fetched",
    TOO_BIG: "File too large or too long: not screened",
    FAILED: "Couldn't fetch it: not screened",
}

_EXT_BY_TYPE = {
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav",
    "audio/flac": ".flac", "audio/x-flac": ".flac", "audio/ogg": ".ogg", "application/ogg": ".ogg",
    "audio/opus": ".opus", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/m4a": ".m4a", "audio/aac": ".aac",
    "audio/aacp": ".aac", "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
    "video/x-matroska": ".mkv", "video/x-m4v": ".m4v",
}
_GENERIC_TYPES = {"application/octet-stream", "binary/octet-stream", "application/download", ""}
# Names under these endings are for private networks, never for a public file host
BLOCKED_TLDS = {"local", "localhost", "internal", "lan", "home", "corp", "intranet", "private", "arpa", "invalid", "onion"}
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,63}|xn--[a-z0-9-]{1,59})$")


class FetchError(Exception):
    """A refusal or failure, with the status to record and a short, fixed, safe-to-show note."""

    def __init__(self, status: str, note: str):
        super().__init__(note)
        self.status, self.note = status, note


def enabled() -> bool:
    return bool(config.LINK_FETCH)


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_platform(url: str) -> bool:
    h = _host(url)
    return any(h == d or h.endswith("." + d) for d in PLATFORM_DOMAINS)


def initial_status(url: str) -> tuple[str, str]:
    """What to record when a link is submitted: ("", "") for no fetching, else the status and note."""
    if not enabled() or not url:
        return "", ""
    if is_platform(url):
        return PLATFORM, ""
    return QUEUED, ""


def label(status: str) -> str:
    return LABELS.get(status, "")


# ------------------------------------------------------------------------------------------ address checks
def _embedded_v4(ip: ipaddress.IPv6Address):
    """The IPv4 address hidden inside a tunnelled / mapped IPv6 address, if any."""
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    if ip.teredo:
        return ip.teredo[1]
    if ip in ipaddress.ip_network("64:ff9b::/96"):                     # NAT64
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def public_address(text: str) -> bool:
    """True only for an ordinary, globally routable unicast address."""
    try:
        ip = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_v4(ip)
        if inner is not None and not public_address(str(inner)):
            return False
    return bool(ip.is_global and not (ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_private
                                      or ip.is_reserved or ip.is_unspecified))


def check_url(url: str) -> tuple[str, str]:
    """Validate an address before any request. Returns (host, path-and-query). Raises FetchError."""
    if len(url) > 2000:
        raise FetchError(BLOCKED, "Address not allowed.")
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        raise FetchError(BLOCKED, "Address not allowed.")
    host = (p.hostname or "").lower().rstrip(".")
    if p.scheme != "https" or p.username or p.password or port not in (None, 443) or not _HOST_RE.match(host):
        raise FetchError(BLOCKED, "Only plain https addresses on the standard port are fetched.")
    if host.rsplit(".", 1)[-1] in BLOCKED_TLDS:
        raise FetchError(BLOCKED, "Address not allowed.")
    if is_platform(url):
        raise FetchError(PLATFORM, "")
    path = (p.path or "/") + (f"?{p.query}" if p.query else "")
    return host, path


def resolve_public(host: str, resolver=socket.getaddrinfo) -> str:
    """Resolve a name and return one address to connect to, requiring that every answer is public."""
    try:
        infos = resolver(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise FetchError(FAILED, "The address could not be found.")
    addrs = [i[4][0] for i in infos]
    if not addrs or not all(public_address(a) for a in addrs):
        raise FetchError(BLOCKED, "Address not allowed.")
    return addrs[0]


# ------------------------------------------------------------------------------------------ the request
class _Pinned(http.client.HTTPSConnection):
    """An https connection that connects to a given, already-checked IP address while still verifying the
    certificate for (and sending the Host header of) the original name."""

    def __init__(self, host: str, ip: str, timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _open(host: str, ip: str, path: str, timeout: float):
    """Send one GET and return (connection, response). Replaced in tests."""
    conn = _Pinned(host, ip, timeout)
    conn.request("GET", path, headers={"Host": host, "User-Agent": "ChaosQueue-media-check", "Accept": "audio/*, video/*",
                                       "Accept-Encoding": "identity", "Connection": "close"})
    return conn, conn.getresponse()


def looks_like_media(path: Path, ext: str) -> bool:
    """Do the first bytes match the claimed file type? (A cheap guard; ChaosShield probes and decodes it fully.)"""
    with open(path, "rb") as fh:
        head = fh.read(16)
    if ext in (".mp4", ".mov", ".m4v"):
        return head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")
    if ext in (".mkv", ".webm"):
        return head[:4] == b"\x1a\x45\xdf\xa3"
    if ext == ".mp3":
        return head[:3] == b"ID3" or (head[0:1] == b"\xff" and len(head) > 1 and head[1] & 0xE0 == 0xE0)
    if ext == ".wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if ext == ".flac":
        return head[:4] == b"fLaC"
    if ext in (".ogg", ".oga", ".opus"):
        return head[:4] == b"OggS"
    if ext in (".m4a",):
        return head[4:8] == b"ftyp"
    if ext == ".aac":
        return (head[0:1] == b"\xff" and len(head) > 1 and head[1] & 0xF0 == 0xF0) or head[:3] == b"ID3"
    return False


def _extension(url_path: str, ctype: str) -> str:
    """The file extension to store under: the address's own, if it is an allowed one, else the one the content type
    names. Empty if neither is a supported audio/video type. (The first bytes are checked against it afterwards.)"""
    allowed = config.ALLOWED_AUDIO_EXT | config.ALLOWED_VIDEO_EXT
    ext = Path(unquote(url_path.split("?")[0])).suffix.lower()
    if ctype in _EXT_BY_TYPE:
        ext = ext if ext in allowed else _EXT_BY_TYPE[ctype]
    elif not (ctype in _GENERIC_TYPES or ctype.startswith(("audio/", "video/"))):
        return ""
    return ext if ext in allowed else ""


def _safe_name(url_path: str, host: str) -> str:
    base = Path(unquote(url_path.split("?")[0])).name
    base = re.sub(r"[^\w .()\-]", "_", base).strip(" .")[:150]
    return f"{base} (from {host})"[:255] if base else f"file from {host}"[:255]


def fetch(url: str, dest_dir: Path, *, resolver=socket.getaddrinfo, opener=None, beat=None,
          max_bytes: int | None = None, deadline_s: float | None = None) -> tuple[str, str, int]:
    """Download a direct media link into dest_dir under a random name. Returns (stored_name, shown_name, size).
    Raises FetchError (and leaves nothing behind) if the link must not or cannot be used."""
    opener = opener or _open
    max_bytes = max_bytes if max_bytes is not None else config.LINK_FETCH_MAX_MB * 1024 * 1024
    deadline = time.monotonic() + (deadline_s if deadline_s is not None else config.LINK_FETCH_TIMEOUT_S)
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        host, path = check_url(current)
        ip = resolve_public(host, resolver)
        try:
            conn, resp = opener(host, ip, path, READ_TIMEOUT_S)
        except (OSError, http.client.HTTPException, ssl.SSLError):
            raise FetchError(FAILED, "The server could not be reached or its certificate was not valid.")
        try:
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location") or ""
                if hop == MAX_REDIRECTS or not loc:
                    raise FetchError(FAILED, "Too many redirects.")
                current = urljoin(current, loc)
                continue
            if resp.status != 200:
                raise FetchError(FAILED, "The server did not return the file.")
            ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if ctype not in _GENERIC_TYPES and ctype not in _EXT_BY_TYPE and not ctype.startswith(("audio/", "video/")):
                raise FetchError(NOT_MEDIA, "That link is not a media file.")
            ext = _extension(path, ctype)
            if not ext:
                raise FetchError(NOT_MEDIA, "That link is not a supported audio or video file.")
            try:
                declared = int(resp.getheader("Content-Length") or 0)
            except ValueError:
                declared = 0
            if declared > max_bytes:
                raise FetchError(TOO_BIG, f"The file is larger than {max_bytes // (1024 * 1024)} MB.")
            stored = f"{secrets.token_hex(16)}{ext}"
            dest = dest_dir / stored
            size, last_beat = 0, 0.0
            try:
                with dest.open("wb") as f:
                    while True:
                        if time.monotonic() > deadline:
                            raise FetchError(FAILED, "The download took too long.")
                        try:
                            chunk = resp.read(1 << 16)
                        except (OSError, http.client.HTTPException, ssl.SSLError):
                            raise FetchError(FAILED, "The download was interrupted.")
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > max_bytes:
                            raise FetchError(TOO_BIG, f"The file is larger than {max_bytes // (1024 * 1024)} MB.")
                        f.write(chunk)
                        if beat and time.monotonic() - last_beat > 5:
                            last_beat = time.monotonic()
                            beat()
                if size == 0 or not looks_like_media(dest, ext):
                    raise FetchError(NOT_MEDIA, "That link did not deliver a valid audio or video file.")
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            return stored, _safe_name(path, host), size
        finally:
            try:
                conn.close()
            except Exception:                                       # noqa: BLE001
                pass
    raise FetchError(FAILED, "Too many redirects.")                  # unreachable; keeps the type checker honest


# ------------------------------------------------------------------------------------------ worker side
def requeue_interrupted(db) -> int:
    """After a worker restart, links left half-fetched go back in the queue (never trusted as fetched)."""
    from sqlalchemy import select
    from .db import Submission
    n = 0
    for s in db.scalars(select(Submission).where(Submission.fetch_status == FETCHING)):
        s.fetch_status = QUEUED
        n += 1
    db.commit()
    return n


def process_one(db, beat=None, **kw) -> int:
    """Fetch the oldest queued link (1) or do nothing (0). Never raises."""
    from sqlalchemy import select
    from . import shows
    from .chaosshield import jobs as shield_jobs
    from .db import Submission, utcnow
    sub = db.scalars(select(Submission).where(
        Submission.fetch_status == QUEUED, Submission.source_type == "link",
        Submission.status.in_(shield_jobs.ACTIVE), Submission.show_id == shows.current_id(db)
    ).order_by(Submission.id).limit(1)).first()
    if sub is None:
        return 0
    url, sid = sub.url, sub.id
    sub.fetch_status = FETCHING
    db.commit()
    stored = ""
    try:
        stored, shown, _size = fetch(url, config.UPLOAD_DIR, beat=beat, **kw)
    except FetchError as e:
        db.rollback(); db.expire_all()
        sub = db.get(Submission, sid)
        if sub is not None and sub.fetch_status == FETCHING and sub.url == url:
            sub.fetch_status, sub.fetch_note = e.status, e.note[:200]
            db.commit()
        return 1
    except Exception as e:                                           # noqa: BLE001 - one bad link must not stop the worker
        log.warning("Link fetch failed unexpectedly (%s)", type(e).__name__)
        db.rollback(); db.expire_all()
        sub = db.get(Submission, sid)
        if sub is not None and sub.fetch_status == FETCHING:
            sub.fetch_status, sub.fetch_note = FAILED, f"Unexpected error ({type(e).__name__})."
            db.commit()
        return 1
    db.rollback(); db.expire_all()                                   # the song may have changed while we were downloading
    sub = db.get(Submission, sid)
    if sub is None or sub.fetch_status != FETCHING or sub.url != url or sub.source_type != "link" or \
            sub.status not in shield_jobs.ACTIVE:
        (config.UPLOAD_DIR / stored).unlink(missing_ok=True)          # edited or rejected while we were downloading
        return 1
    sub.source_type, sub.file_name, sub.original_filename = "file", stored, shown
    sub.fetch_status, sub.fetch_note, sub.updated_at = DONE, "", utcnow()
    db.commit()
    shield_jobs.enqueue(db, sub)                                     # now it is screened like any upload
    return 1
