"""OBS guard against a fake obs-websocket v5 server."""
import asyncio, base64, hashlib, json
import pytest
import websockets
from app.chaosshield import obs_guard
from app.chaosshield.obs_guard import Guard, video_allowed

PW = "pw"


class FakeObs:
    def __init__(self, scenes=None):
        self.scenes = scenes or {"Show": 11, "Intro": None, "Break": 22}    # scene -> cover item id (None = absent)
        self.cover = {s: None for s in self.scenes}
        self.log = []                                                         # (conn_no, scene, enabled)
        self.conns = 0
        self.sockets = []

    async def handler(self, ws):
        self.conns += 1
        no = self.conns
        self.sockets.append(ws)
        salt, chal = "salt123", "chal456"
        await ws.send(json.dumps({"op": 0, "d": {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1,
                                                 "authentication": {"challenge": chal, "salt": salt}}}))
        ident = json.loads(await ws.recv())
        sec = base64.b64encode(hashlib.sha256((PW + salt).encode()).digest()).decode()
        want = base64.b64encode(hashlib.sha256((sec + chal).encode()).digest()).decode()
        if ident["d"].get("authentication") != want:
            await ws.close(4009, "auth failed")
            return
        await ws.send(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
        async for raw in ws:
            m = json.loads(raw)["d"]
            t, d, ok, resp = m["requestType"], m.get("requestData", {}), True, {}
            if t == "GetSceneList":
                resp = {"scenes": [{"sceneName": s} for s in self.scenes]}
            elif t == "GetSceneItemId":
                item = self.scenes.get(d["sceneName"])
                if item is None or d["sourceName"] != "ChaosShield Cover":
                    ok = False
                else:
                    resp = {"sceneItemId": item}
            elif t == "SetSceneItemEnabled":
                self.cover[d["sceneName"]] = d["sceneItemEnabled"]
                self.log.append((no, d["sceneName"], d["sceneItemEnabled"]))
            await ws.send(json.dumps({"op": 7, "d": {"requestType": t, "requestId": m["requestId"],
                                                     "requestStatus": {"result": ok, "code": 100 if ok else 600,
                                                                       "comment": "" if ok else "nope"},
                                                     "responseData": resp}}))

    async def event(self, name):
        for ws in self.sockets:
            try:
                await ws.send(json.dumps({"op": 5, "d": {"eventType": name, "eventData": {}}}))
            except Exception:
                pass


def run(coro):
    return asyncio.run(coro)


async def with_guard(fake, state, body, password=PW, cover="ChaosShield Cover"):
    st = {"v": state}
    async with websockets.serve(fake.handler, "127.0.0.1", 0) as srv:
        port = srv.sockets[0].getsockname()[1]
        g = Guard(f"ws://127.0.0.1:{port}", password, cover, lambda: st["v"])
        stop = {"v": False}
        task = asyncio.ensure_future(g.run_forever(lambda: stop["v"]))
        try:
            await body(g, st, fake)
        finally:
            stop["v"] = True
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


VIDEO = {"mode": "video", "protection": {"video_ready": True, "killed": False, "armed": True}}
AUDIO = {"mode": "audio", "protection": {"video_ready": True, "killed": False, "armed": True}}
KILLED = {"mode": "audio", "protection": {"video_ready": False, "killed": True, "armed": False}}


async def settle(t=0.9):
    await asyncio.sleep(t)


def test_video_allowed_rules():
    assert video_allowed(VIDEO)
    assert not video_allowed(None) and not video_allowed({}) and not video_allowed(AUDIO)
    assert not video_allowed({"mode": "video", "protection": {"video_ready": False, "killed": False}})
    assert not video_allowed({"mode": "video", "protection": {"video_ready": True, "killed": True}})
    assert not video_allowed({"mode": "video"})                       # missing protection block => no
    assert not video_allowed({"mode": "VIDEO", "protection": {"video_ready": True}})


def test_first_action_is_cover_and_only_scenes_with_cover_touched():
    async def body(g, st, fake):
        await settle()
        assert fake.log[0][2] is True                                   # cover ON is the very first command
        assert set(fake.cover) == {"Show", "Intro", "Break"} and fake.cover["Intro"] is None
        assert fake.cover["Show"] is True and fake.cover["Break"] is True
        assert g.status["cover_found_in"] == 2 and g.status["connected"]
    run(with_guard(FakeObs(), None, body))


def test_video_shows_only_when_authorized_and_kill_covers_again():
    async def body(g, st, fake):
        await settle(0.6)
        assert fake.cover["Show"] is True                               # state None => covered
        st["v"] = VIDEO
        await settle(0.9)
        assert fake.cover["Show"] is False and fake.cover["Break"] is False and g.status["video_visible"]
        st["v"] = KILLED
        await settle(0.9)
        assert fake.cover["Show"] is True and fake.cover["Break"] is True and not g.status["video_visible"]
    run(with_guard(FakeObs(), None, body))


def test_app_unreachable_covers_video_again():
    async def body(g, st, fake):
        st["v"] = VIDEO; await settle(0.9)
        assert fake.cover["Show"] is False
        st["v"] = None                                                  # app down / timeout / bad response
        await settle(0.9)
        assert fake.cover["Show"] is True
    run(with_guard(FakeObs(), VIDEO, body))


def test_scene_change_recovers_first_then_restores():
    async def body(g, st, fake):
        st["v"] = VIDEO; await settle(0.9)
        n = len(fake.log)
        await fake.event("CurrentProgramSceneChanged"); await settle(0.9)
        tail = fake.log[n:]
        assert tail and tail[0][2] is True                              # cover ON before anything else
        assert fake.cover["Show"] is False                              # then back to the authorized state
    run(with_guard(FakeObs(), VIDEO, body))


def test_reconnect_covers_before_trusting_state():
    async def body(g, st, fake):
        st["v"] = VIDEO; await settle(0.9)
        assert fake.cover["Show"] is False
        await fake.sockets[0].close()                                   # OBS restarts / connection drops
        await asyncio.sleep(3.2)
        second = [e for e in fake.log if e[0] == 2]
        assert fake.conns >= 2 and second and second[0][2] is True      # first command on new connection = cover ON
    run(with_guard(FakeObs(), VIDEO, body))


def test_wrong_password_sends_nothing_and_reports_error():
    async def body(g, st, fake):
        await asyncio.sleep(1.0)
        assert fake.log == [] and not g.status["connected"] and g.status["error"]
    run(with_guard(FakeObs(), VIDEO, body, password="wrong"))


def test_cover_missing_everywhere_is_reported():
    async def body(g, st, fake):
        await settle()
        assert g.status["cover_found_in"] == 0 and "not in any scene" in g.status["error"]
        assert fake.log == []
    run(with_guard(FakeObs(), VIDEO, body, cover="Nope"))
