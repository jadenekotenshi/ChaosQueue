"""Social media links on a submitter's profile, and the checks each one must pass before it is saved.

A named field only accepts an address on that site. It is saved without its query string, which is also what a site's own
"redirect me somewhere else" pages need, so such a link can't be passed off as a profile. The two "other" fields accept any
site, minus what is plainly suspect: see `check_other`. Nothing here follows a link or downloads a page."""
from __future__ import annotations

import ipaddress
import json
import re
from pathlib import PurePosixPath
from typing import NamedTuple
from urllib.parse import unquote, urlsplit

import httpx

from . import config, linkfetch


class Site(NamedTuple):
    label: str
    hosts: tuple[str, ...]        # exact names, never "anything ending in"
    example: str
    not_profiles: str = ""        # first part of the path that is never somebody's page


SITES = {
    "facebook": Site("Facebook", ("facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com", "fb.com", "www.fb.com"),
                     "facebook.com/yourname", "l.php|flx|login|login.php|dialog|sharer|sharer.php|plugins"),
    "suno": Site("Suno", ("suno.com", "www.suno.com"), "suno.com/@yourname"),
    "x": Site("X", ("x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"),
              "x.com/yourname", "i|intent|home|search|login|share"),
    "bandlab": Site("BandLab", ("bandlab.com", "www.bandlab.com"), "bandlab.com/yourname"),
    "bandcamp": Site("Bandcamp", ("bandcamp.com", "www.bandcamp.com"), "yourname.bandcamp.com"),      # and <artist>.bandcamp.com
    "soundcloud": Site("SoundCloud", ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"),
                       "soundcloud.com/yourname"),
    "instagram": Site("Instagram", ("instagram.com", "www.instagram.com"), "instagram.com/yourname", "accounts|linkshim"),
}
OTHERS = ("other1", "other2")
MAX_LEN, MAX_LABEL = 300, 30

SHORTENERS = {"bit.ly", "bitly.com", "tinyurl.com", "t.co", "goo.gl", "is.gd", "v.gd", "ow.ly", "buff.ly", "cutt.ly", "rebrand.ly",
              "shorturl.at", "rb.gy", "t.ly", "tiny.cc", "bl.ink", "s.id", "shorte.st", "adf.ly", "lnkd.in", "soo.gd", "qr.ae"}
DOWNLOADS = {".exe", ".msi", ".scr", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".hta", ".lnk", ".jar", ".apk", ".dmg",
             ".pkg", ".iso", ".img", ".zip", ".rar", ".7z", ".gz", ".tar", ".deb", ".rpm", ".docm", ".xlsm", ".reg"}
# Names scammers imitate -> the real domains. A site with the name in its address that isn't one of these is refused.
BRANDS = {
    "facebook": ("facebook.com",), "instagram": ("instagram.com",), "soundcloud": ("soundcloud.com",), "bandcamp": ("bandcamp.com",),
    "bandlab": ("bandlab.com",), "twitter": ("twitter.com",), "youtube": ("youtube.com",), "paypal": ("paypal.com", "paypal.me"),
    "spotify": ("spotify.com",), "google": ("google.com",), "microsoft": ("microsoft.com",), "icloud": ("icloud.com",),
    "tiktok": ("tiktok.com",), "patreon": ("patreon.com",),
}


def _within(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _parse(raw: str) -> tuple[str, str, str, str]:
    """(scheme, host, path, query) of an ordinary web address, or ValueError. "example.com/me" is accepted as https."""
    raw = raw.strip()
    if len(raw) > MAX_LEN or re.search(r"[\s\\<>\"'`\x00-\x1f\x7f]", raw):
        raise ValueError("isn't a valid web address")
    if not re.match(r"[a-z][a-z0-9+.-]*:", raw, re.I) or re.match(r"[^/:]+\.[^/:]+:\d", raw):
        raw = "https://" + raw
    try:
        p = urlsplit(raw)
        port, host = p.port, (p.hostname or "").lower().rstrip(".")
    except ValueError:
        raise ValueError("isn't a valid web address")
    if p.scheme.lower() not in ("http", "https"):
        raise ValueError("must be a web address (https://…)")
    if p.username is not None or p.password is not None or port not in (None, 80, 443):
        raise ValueError("has a login name or port number in it; use the plain address of the page")
    try:
        ipaddress.ip_address(host)
        raise ValueError("points at a number instead of a site name")
    except ValueError as e:
        if "points at" in str(e):
            raise
    if not host.isascii() or any(part.startswith("xn--") for part in host.split(".")):
        raise ValueError("uses special letters in the site name, which can imitate another site")
    if not linkfetch._HOST_RE.match(host) or host.rsplit(".", 1)[-1] in linkfetch.BLOCKED_TLDS:
        raise ValueError("isn't a valid web address")
    return p.scheme.lower(), host, p.path or "/", p.query


def check_site(key: str, raw: str) -> str:
    """The cleaned-up address for a named field. ValueError says what is wrong with it."""
    site = SITES[key]
    _, host, path, query = _parse(raw)
    artist = key == "bandcamp" and re.fullmatch(r"[a-z0-9-]+\.bandcamp\.com", host) and host not in site.hosts
    if host not in site.hosts and not artist:
        raise ValueError(f"isn't on {site.label} (it should look like {site.example})")
    first = path.strip("/").split("/")[0].lower()
    if (not first and not artist) or (site.not_profiles and re.fullmatch(site.not_profiles, unquote(first))):
        raise ValueError(f"doesn't point to a page of yours (it should look like {site.example})")
    keep = ""
    if key == "facebook" and first == "profile.php":                # the one page that needs its query
        m = re.search(r"(?:^|&)id=(\d{3,25})(?:&|$)", query)
        if not m:
            raise ValueError(f"doesn't point to a page of yours (it should look like {site.example})")
        keep = f"?id={m[1]}"
    return f"https://{host}{path}{keep}"


def reputation(host: str) -> str:
    """Ask Cloudflare's malware-blocking DNS (1.1.1.2) about a site name. "ok", "bad", "missing" or "unknown" (no answer).
    Only the site's name is sent, never the full address or who entered it."""
    try:
        r = httpx.get("https://security.cloudflare-dns.com/dns-query", params={"name": host, "type": "A"},
                      headers={"Accept": "application/dns-json"}, timeout=5, trust_env=False)
        r.raise_for_status()
        data = r.json()
        if data.get("Status") == 3:
            return "missing"
        if data.get("Status") != 0:
            return "unknown"
        addrs = [a.get("data", "") for a in data.get("Answer") or [] if a.get("type") == 1]
    except (httpx.HTTPError, ValueError, AttributeError):
        return "unknown"
    return "bad" if any(not linkfetch.public_address(a) for a in addrs) else "ok"


def check_other(raw: str) -> str:
    """Any site, minus the plainly suspect: hidden destinations, downloads, imitations of known sites, and sites on
    Cloudflare's malware and phishing list."""
    scheme, host, path, query = _parse(raw)
    if any(_within(host, s) for s in SHORTENERS):
        raise ValueError("is a shortened link, which hides where it goes; use the full address")
    for brand, real in BRANDS.items():
        if brand in host.replace("-", "") and not any(_within(host, d) for d in real):
            raise ValueError(f"has \u201c{brand}\u201d in its name but isn't that site")
    if PurePosixPath(unquote(path).lower()).suffix in DOWNLOADS:
        raise ValueError("points at a file to download; link to a page instead")
    if re.search(r"(https?:)?//", unquote(unquote(query + " " + path)), re.I):
        raise ValueError("passes people on to another address; link straight to the page")
    if config.LINK_REPUTATION:
        verdict = reputation(host)
        if verdict == "bad":
            raise ValueError("is on a list of unsafe sites")
        if verdict == "missing":
            raise ValueError("doesn't exist; check the spelling")
        if verdict == "unknown":
            raise ValueError("couldn't be checked just now; please try again in a few minutes")
    return f"{scheme}://{host}{path}" + (f"?{query}" if query else "")


def load(user) -> dict[str, str]:
    try:
        data = json.loads(user.links_json or "{}")
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except ValueError:
        return {}


def check_form(form: dict[str, str], saved: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """(values to save, {field: what is wrong}). An "other" address that is already saved isn't looked up again."""
    out, errors = {}, {}
    for key in (*SITES, *OTHERS):
        raw = (form.get(key) or "").strip()
        if not raw:
            continue
        try:
            out[key] = check_site(key, raw) if key in SITES else raw if raw == saved.get(key) else check_other(raw)
        except ValueError as e:
            errors[key] = str(e)
        if key in OTHERS:
            out[f"{key}_label"] = " ".join((form.get(f"{key}_label") or "").split())[:MAX_LABEL]
    return out, errors


def dump(values: dict[str, str]) -> str:
    return json.dumps(values, ensure_ascii=False) if values else ""


def on_stream(user) -> list[tuple[str, str]]:
    """[(site, address)] for the lite view, which viewers see: plain text to read, not to click. The label a person typed
    for an "other" link is left out, because nobody has approved it."""
    data = load(user)
    def plain(url: str) -> str:
        return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
    return ([(site.label, plain(data[key])) for key, site in SITES.items() if data.get(key)]
            + [("", plain(data[key])) for key in OTHERS if data.get(key)])


def shown(user) -> list[tuple[str, str]]:
    """[(text, address)] for staff pages. An "other" link always shows its site's name, so its label can't mislead."""
    data, out = load(user), []
    for key, site in SITES.items():
        if data.get(key):
            out.append((site.label, data[key]))
    for key in OTHERS:
        if data.get(key):
            host, label = urlsplit(data[key]).hostname or "", data.get(f"{key}_label", "")
            out.append((f"{label} ({host})" if label else host, data[key]))
    return [(t, u) for t, u in out if u.startswith(("https://", "http://"))]
