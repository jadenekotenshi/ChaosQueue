"""The public-access switch.

Administrators can shut the public out in one confirmed click and turn it back on in one unconfirmed click. Two things
make that real, and neither trusts the other:

* The app itself turns away every request that arrived through Cloudflare (it carries Cloudflare's headers) while the
  switch is off. This is instant and needs no outside help. Requests from this network, OBS and the Stream Deck do not
  go through Cloudflare, so they keep working.
* A small helper on the host (deploy/tunnel/) reads the switch and stops or starts the cloudflared container, then
  reports what it did. The app never gets Docker access: it can only say what it wants, and the helper decides how.

A server on the internet has no tunnel: there, with administrator certificates on, the app alone turns away everyone
without one (accounts.from_public).

The switch is stored in the database, so it survives restarts and deploys (a deploy that restarts cloudflared is
undone by the helper within seconds, and the app keeps the public out meanwhile)."""
from __future__ import annotations

import time

from . import db as dbmod

KEY = "public_access"
ACK_FRESH_S = 15            # the helper reports every few seconds; older than this means it is not running
_cache = {"on": True, "at": -1e9}
_ack = {"running": None, "at": -1e9}


def is_open(db=None) -> bool:
    """True when the public may reach the site. Cached for a second so it costs nothing per request."""
    now = time.monotonic()
    if now - _cache["at"] < 1.0:
        return _cache["on"]
    try:
        s = db or dbmod.SessionLocal()
        try:
            _cache["on"] = dbmod.get_setting(s, KEY) != "0"
        finally:
            if db is None:
                s.close()
        _cache["at"] = now
    except Exception:                       # a database hiccup must not lock everyone out: keep the last known answer
        pass
    return _cache["on"]


def set_open(db, on: bool) -> None:
    dbmod.set_setting(db, KEY, "1" if on else "0")
    _cache["on"], _cache["at"] = on, time.monotonic()
    _ack["at"] = -1e9                       # forget the helper's last report: it must confirm the new state


def record_ack(running: bool) -> None:
    _ack["running"], _ack["at"] = bool(running), time.monotonic()


def helper_state() -> str:
    """'running' / 'stopped' as the helper last reported (within the last 15 s), else 'unknown'."""
    if _ack["running"] is None or time.monotonic() - _ack["at"] > ACK_FRESH_S:
        return "unknown"
    return "running" if _ack["running"] else "stopped"


def view(db) -> dict:
    return {"on": is_open(db), "helper": helper_state()}
