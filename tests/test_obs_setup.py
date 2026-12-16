"""OBS provisioning against a small stateful fake obs-websocket v5 server."""
import asyncio, base64, hashlib, json, types
import websockets
from app import config
from app.chaosshield import obs_setup

PW = "pw"


class StatefulObs:
    """Scenes -> ordered items (index 0 = bottom). New items go on top, like OBS."""
    def __init__(self):
        self.scenes = {"Subs": [], "Subs2": []}
        self.inputs = {"Nero Q": "browser_source", "Cam": "macos-avcapture"}
        self.items = {}                       # id -> dict(scene, source, enabled, transform)
        self.next_id = 1
        self.settings = {}
        for sc in self.scenes:
            for src in ("Cam", "Nero Q"):
                self._add(sc, src, True)

    def _add(self, scene, source, enabled=True):
        i = self.next_id; self.next_id += 1
        self.items[i] = {"scene": scene, "source": source, "enabled": enabled, "transform": {}}
        self.scenes[scene].append(i)
        return i

    def find(self, scene, source):
        for i in self.scenes.get(scene, []):
            if self.items[i]["source"] == source:
                return i

    def snapshot(self):
        return json.dumps([self.scenes, self.inputs, self.items], sort_keys=True)

    def handle(self, t, d):
        if t == "GetVideoSettings":
            return {"baseWidth": 1920, "baseHeight": 1080}
        if t == "GetSceneCollectionList":
            return {"currentSceneCollectionName": "Test"}
        if t == "GetSceneList":
            return {"scenes": [{"sceneName": s} for s in self.scenes]}
        if t == "GetInputList":
            return {"inputs": [{"inputName": n, "inputKind": k} for n, k in self.inputs.items()]}
        if t == "GetSceneItemId":
            i = self.find(d["sceneName"], d["sourceName"])
            if i is None:
                raise KeyError("not found")
            return {"sceneItemId": i}
        if t == "CreateScene":
            self.scenes[d["sceneName"]] = []; return {}
        if t == "CreateInput":
            self.inputs[d["inputName"]] = d["inputKind"]; self.settings[d["inputName"]] = d["inputSettings"]
            return {"sceneItemId": self._add(d["sceneName"], d["inputName"], d.get("sceneItemEnabled", True))}
        if t == "CreateSceneItem":
            name = d["sourceName"]
            if name not in self.inputs and name not in self.scenes:
                raise KeyError("no such source")
            return {"sceneItemId": self._add(d["sceneName"], name, d.get("sceneItemEnabled", True))}
        if t == "SetSceneItemEnabled":
            self.items[d["sceneItemId"]]["enabled"] = d["sceneItemEnabled"]; return {}
        if t == "GetSceneItemEnabled":
            return {"sceneItemEnabled": self.items[d["sceneItemId"]]["enabled"]}
        if t == "GetSceneItemList":
            return {"sceneItems": [{"sceneItemId": i} for i in self.scenes[d["sceneName"]]]}
        if t == "GetSceneItemIndex":
            return {"sceneItemIndex": self.scenes[d["sceneName"]].index(d["sceneItemId"])}
        if t == "SetSceneItemIndex":
            lst = self.scenes[d["sceneName"]]; lst.remove(d["sceneItemId"]); lst.insert(d["sceneItemIndex"], d["sceneItemId"])
            return {}
        if t == "SetSceneItemTransform":
            self.items[d["sceneItemId"]]["transform"].update(d["sceneItemTransform"]); return {}
        raise KeyError("unsupported " + t)

    async def handler(self, ws):
        salt, chal = "s", "c"
        await ws.send(json.dumps({"op": 0, "d": {"rpcVersion": 1, "authentication": {"challenge": chal, "salt": salt}}}))
        ident = json.loads(await ws.recv())
        sec = base64.b64encode(hashlib.sha256((PW + salt).encode()).digest()).decode()
        if ident["d"].get("authentication") != base64.b64encode(hashlib.sha256((sec + chal).encode()).digest()).decode():
            return await ws.close()
        await ws.send(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
        async for raw in ws:
            m = json.loads(raw)["d"]
            try:
                resp, ok = self.handle(m["requestType"], m.get("requestData", {})), True
            except KeyError:
                resp, ok = {}, False
            await ws.send(json.dumps({"op": 7, "d": {"requestType": m["requestType"], "requestId": m["requestId"],
                                                     "requestStatus": {"result": ok, "code": 100 if ok else 600},
                                                     "responseData": resp}}))


def provision(fake, apply, capsys, hide=("Nero Q",), scenes=("Subs", "Subs2")):
    async def go():
        async with websockets.serve(fake.handler, "127.0.0.1", 0) as srv:
            port = srv.sockets[0].getsockname()[1]
            config.SHIELD_OBS_URL, config.SHIELD_OBS_PASSWORD = f"ws://127.0.0.1:{port}", PW
            config.SHIELD_PLAYER_TOKEN = "SECRET-PLAYER-TOKEN"
            args = types.SimpleNamespace(scene=list(scenes), hide=list(hide), cover_file="/x/cover.png",
                                         local_url="http://127.0.0.1:8000", apply=apply)
            return await obs_setup.run(args)
    rc = asyncio.run(go())
    return rc, capsys.readouterr().out


def test_dry_run_changes_nothing_and_prints_no_secret(capsys):
    f = StatefulObs(); before = f.snapshot()
    rc, out = provision(f, False, capsys)
    assert rc == 0 and f.snapshot() == before
    assert "Dry run only" in out and "SECRET-PLAYER-TOKEN" not in out


def test_apply_builds_protected_scene_and_is_idempotent(capsys):
    f = StatefulObs()
    rc, out = provision(f, True, capsys)
    assert rc == 0 and "SECRET-PLAYER-TOKEN" not in out
    vs = f.scenes["ChaosShield Video"]
    player, cover = f.find("ChaosShield Video", "ChaosQueue Player"), f.find("ChaosShield Video", "ChaosShield Cover")
    assert vs.index(cover) > vs.index(player)                       # cover above the player
    assert f.items[cover]["enabled"] is True                        # safe default: covered
    assert "SECRET-PLAYER-TOKEN" in f.settings["ChaosQueue Player"]["url"]
    assert f.settings["ChaosQueue Player"]["reroute_audio"] is True
    for sc in ("Subs", "Subs2"):
        assert f.find(sc, "ChaosShield Video") and f.find(sc, "ChaosQueue Overlay")
        assert f.items[f.find(sc, "Nero Q")]["enabled"] is False    # hidden, not deleted
        assert f.items[f.find(sc, "Cam")]["enabled"] is True        # untouched
        assert f.items[f.find(sc, "ChaosShield Video")]["transform"]["scaleX"] == 0.5
    assert f.find("Subs", "ChaosShield Cover") is None              # cover only inside the nested scene
    again = f.snapshot()
    rc, out = provision(f, True, capsys)
    assert rc == 0 and "Nothing to do" in out and f.snapshot() == again


def test_unknown_scene_is_refused_without_changes(capsys):
    f = StatefulObs(); before = f.snapshot()
    rc, _ = provision(f, True, capsys, scenes=("Nope",))
    assert rc == 2 and f.snapshot() == before


def test_cover_added_below_player_is_moved_above_and_enabled(capsys):
    f = StatefulObs()
    f.scenes["ChaosShield Video"] = []
    f.inputs["ChaosShield Cover"] = "image_source"; f._add("ChaosShield Video", "ChaosShield Cover", False)
    rc, _ = provision(f, True, capsys)
    vs = f.scenes["ChaosShield Video"]
    cover, player = f.find("ChaosShield Video", "ChaosShield Cover"), f.find("ChaosShield Video", "ChaosQueue Player")
    assert vs.index(cover) > vs.index(player) and f.items[cover]["enabled"] is True
