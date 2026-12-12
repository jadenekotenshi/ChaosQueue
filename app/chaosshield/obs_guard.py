"""ChaosShield OBS guard: `python -m app.chaosshield.obs_guard`.

An independent watchdog process (separate from the web app and the screening worker). It keeps a
static COVER source layered above the ChaosQueue player in every OBS scene that contains it:

    cover ENABLED  -> the broadcast shows only the cover; the player's audio keeps playing
    cover DISABLED -> the player's video is visible (only ever done for authorized video)

The cover is hidden ONLY when the app's player state, fetched in the last second, says
mode == "video" and protection is ready. Everything else leaves/puts the cover ON:
app unreachable or slow, bad response, engine offline, killed, OBS (re)connect, scene change,
guard startup, any error. Because the cover is a native OBS source, it keeps covering even if
this guard, the app or the browser source crash. (A crash while the cover is OFF cannot be
undone by the guard itself; the player page independently hides video when it cannot confirm
authorization, which is the second layer.)

Protocol: obs-websocket v5 (OBS 28+). Needs the `websockets` package.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
import urllib.request

log = logging.getLogger("chaosshield.obs")
SCENES_EVENTS = 1 << 2          # EventSubscription.Scenes
POLL_S = 0.4
FRESH_S = 1.0


class ObsError(Exception):
    pass


class Obs:
    """Minimal obs-websocket v5 client."""

    def __init__(self, ws):
        self.ws, self.n, self.pending, self.events = ws, 0, {}, asyncio.Queue()
        self._reader = asyncio.ensure_future(self._read())

    @classmethod
    async def connect(cls, url: str, password: str):
        import websockets
        ws = await asyncio.wait_for(websockets.connect(url, max_size=2**20), 5)
        hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
        ident = {"rpcVersion": 1, "eventSubscriptions": SCENES_EVENTS}
        auth = hello["d"].get("authentication")
        if auth:
            secret = base64.b64encode(hashlib.sha256((password + auth["salt"]).encode()).digest()).decode()
            ident["authentication"] = base64.b64encode(
                hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
        await ws.send(json.dumps({"op": 1, "d": ident}))
        reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if reply.get("op") != 2:
            raise ObsError("OBS did not accept the identification (wrong password?)")
        return cls(ws)

    async def _read(self):
        try:
            async for raw in self.ws:
                m = json.loads(raw)
                if m["op"] == 7 and m["d"]["requestId"] in self.pending:
                    self.pending.pop(m["d"]["requestId"]).set_result(m["d"])
                elif m["op"] == 5:
                    self.events.put_nowait(m["d"])
        finally:
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(ObsError("connection closed"))
            self.events.put_nowait({"eventType": "__closed__"})

    async def call(self, rtype: str, data: dict | None = None, timeout: float = 3.0) -> dict:
        self.n += 1
        rid = str(self.n)
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        await self.ws.send(json.dumps({"op": 6, "d": {"requestType": rtype, "requestId": rid,
                                                       "requestData": data or {}}}))
        res = await asyncio.wait_for(fut, timeout)
        st = res["requestStatus"]
        if not st["result"]:
            raise ObsError(f"{rtype}: {st.get('comment') or st['code']}")
        return res.get("responseData") or {}

    async def close(self):
        self._reader.cancel()
        await self.ws.close()


def fetch_state(state_url: str, key: str) -> dict | None:
    """Ask the app what the player may show. None on ANY problem (which means: cover on)."""
    try:
        req = urllib.request.Request(f"{state_url}/shield/player/state?key={key}")
        with urllib.request.urlopen(req, timeout=1.0) as r:
            return json.loads(r.read())
    except Exception:
        return None


def video_allowed(state: dict | None) -> bool:
    if not state:
        return False
    prot = state.get("protection") or {}
    return state.get("mode") == "video" and prot.get("video_ready") is True and not prot.get("killed")


class Guard:
    def __init__(self, url, password, cover, state_fn, report=lambda s: None):
        self.url, self.password, self.cover = url, password, cover
        self.state_fn, self.report = state_fn, report
        self.items: dict[str, int] = {}        # scene -> cover scene item id
        self.cover_on_state: dict[str, bool] = {}
        self.status = {"connected": False, "cover_found_in": 0, "video_visible": False, "error": ""}

    async def discover(self, obs: Obs) -> None:
        scenes = (await obs.call("GetSceneList"))["scenes"]
        self.items = {}
        for sc in scenes:
            try:
                r = await obs.call("GetSceneItemId", {"sceneName": sc["sceneName"], "sourceName": self.cover})
                self.items[sc["sceneName"]] = r["sceneItemId"]
            except ObsError:
                continue                         # this scene does not contain the cover
        self.status["cover_found_in"] = len(self.items)
        if not self.items:
            self.status["error"] = f'Cover source "{self.cover}" is not in any scene'

    async def set_cover(self, obs: Obs, on: bool) -> None:
        for scene, item in self.items.items():
            await obs.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": item,
                                                    "sceneItemEnabled": on})
        self.status["video_visible"] = not on and bool(self.items)

    async def run_once(self, obs: Obs, stop=lambda: False) -> None:
        # 1. FIRST action after every (re)connect: cover everything, before anything is shown.
        await self.discover(obs)
        await self.set_cover(obs, True)
        self.status.update(connected=True, error=self.status["error"])
        self.report(self.status)
        last = time.monotonic()
        while not stop():
            try:
                ev = await asyncio.wait_for(obs.events.get(), POLL_S)
                if ev.get("eventType") == "__closed__":
                    raise ObsError("OBS connection closed")
                if ev.get("eventType", "").startswith(("CurrentProgramScene", "CurrentPreviewScene", "SceneItem",
                                                       "SceneCreated", "SceneRemoved")):
                    await self.discover(obs)
                    await self.set_cover(obs, True)  # any scene change: cover first, re-decide below
            except asyncio.TimeoutError:
                pass
            state = await asyncio.get_running_loop().run_in_executor(None, self.state_fn)
            await self.set_cover(obs, not video_allowed(state))
            if time.monotonic() - last > 2:
                last = time.monotonic()
                self.report(self.status)

    async def run_forever(self, stop=lambda: False) -> None:
        while not stop():
            obs = None
            try:
                obs = await Obs.connect(self.url, self.password)
                await self.run_once(obs, stop)
            except Exception as e:
                self.status.update(connected=False, video_visible=False, error=f"{type(e).__name__}: {e}"[:200])
                self.report(self.status)
            finally:
                if obs:
                    try:
                        await obs.close()
                    except Exception:
                        pass
            await asyncio.sleep(1.5)            # OBS down: nothing to hide; reconnect and re-cover first


def main() -> None:
    from .. import config, db as dbmod
    from ..db import set_setting
    logging.basicConfig(level=logging.INFO)
    if not config.SHIELD_OBS_URL:
        log.info("SHIELD_OBS_URL not set; OBS guard idle")
        while True:
            time.sleep(3600)
    dbmod.init_db()

    def report(st):
        s = dbmod.SessionLocal()
        try:
            set_setting(s, "obs_status", json.dumps(dict(st, at=int(time.time()))))
        finally:
            s.close()

    g = Guard(config.SHIELD_OBS_URL, config.SHIELD_OBS_PASSWORD, config.SHIELD_OBS_COVER_SOURCE,
              lambda: fetch_state(config.SHIELD_OBS_STATE_URL, config.SHIELD_PLAYER_TOKEN), report)
    asyncio.run(g.run_forever())


if __name__ == "__main__":
    main()
