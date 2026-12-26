"""One code base, several shows: the family name in "ChaosQueue", "ChaosVault"..., the artwork and the colors.

- BRAND_WORD=Radar makes the pages say RadarQueue, RadarVault, RadarShield... Only our own wording is changed: templates
  are rewritten as they are loaded, before any song title or name is put into them.
- BRANDING_DIR is a folder with replacement artwork: img/<same file name as in app/static/img>, favicon.ico,
  theme.css (loaded after the normal stylesheet) and img/banner.jpg or .png (across the top of the submit page). Anything missing falls back to the built-in file.
  Animated PNGs are refused: moving or flashing artwork must never reach these pages or the stream.
"""
import hashlib
import logging
import re
from pathlib import Path

from jinja2 import FileSystemLoader
from starlette.staticfiles import StaticFiles

from . import config

log = logging.getLogger("chaosqueue")
STATIC = Path(__file__).parent / "static"
WORD = re.compile(r"[A-Za-z0-9]{1,20}")
BANNERS = ("img/banner.jpg", "img/banner.png")
EXTRA = ("theme.css", *BANNERS)             # files a show may add that have no built-in version


def text(s: str) -> str:
    """Our own wording with this show's family name. Never pass anything a visitor wrote."""
    return s if config.BRAND_WORD == "Chaos" else s.replace("Chaos", config.BRAND_WORD)


class Loader(FileSystemLoader):
    def get_source(self, environment, template):
        source, filename, uptodate = super().get_source(environment, template)
        return text(source), filename, uptodate


def _animated(p: Path) -> bool:
    return p.suffix == ".png" and b"acTL" in p.read_bytes()[:4096]


def custom(name: str) -> Path | None:
    """This show's own version of a built-in file ("img/logo.png", "favicon.ico") or one of EXTRA, if it has it."""
    if not config.BRANDING_DIR or not (name in EXTRA or (STATIC / name).is_file()):
        return None
    root = Path(config.BRANDING_DIR).resolve()
    p = (root / name).resolve()
    try:
        return p if p.is_relative_to(root) and p.is_file() and not _animated(p) else None
    except OSError:
        return None


def check() -> None:
    """At start-up: refuse an unusable name, and say which artwork is used or ignored."""
    if not WORD.fullmatch(config.BRAND_WORD):
        raise RuntimeError("BRAND_WORD must be 1 to 20 letters or digits")
    if not config.BRANDING_DIR:
        return
    root = Path(config.BRANDING_DIR)
    if not root.is_dir():
        log.warning("BRANDING_DIR does not exist; using the built-in artwork")
        return
    names = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not p.name.startswith("."))
    used = [n for n in names if custom(n)]
    log.info("branding: %s own file(s) in use", len(used))
    for n in names:
        if n not in used:
            log.warning("branding: %r is not used (unknown name, unreadable, or an animated PNG)", n[:80])


class Images(StaticFiles):
    """/static/img, looking in the show's own folder first."""
    def lookup_path(self, path: str):
        p = custom(f"img/{path}")
        return (str(p), p.stat()) if p else super().lookup_path(path)


def _version(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()[:10]


def theme_url() -> str:
    p = custom("theme.css")
    return f"/theme.css?v={_version(p)}" if p else ""


def banner_url() -> str:
    for name in BANNERS:
        p = custom(name)
        if p:
            return f"/static/{name}?v={_version(p)}"
    return ""
