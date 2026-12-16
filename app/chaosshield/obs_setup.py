"""One-time OBS provisioning for ChaosShield: `python -m app.chaosshield.obs_setup --scene NAME [...]`.

Run it where the app's environment is (it reads SHIELD_OBS_URL / SHIELD_OBS_PASSWORD /
SHIELD_PLAYER_TOKEN from the app config, so no secret is typed on a command line or printed).

What it does (additive, idempotent; the DEFAULT is a dry run that only READS OBS and prints the plan):
  * creates a scene "ChaosShield Video" holding the ChaosQueue player (Browser Source) with the
    static cover image layered ABOVE it, the cover ENABLED (the safe default);
  * adds that scene to each --scene as one nested item, so the player and its cover always move,
    scale and hide together (the OBS guard finds the cover inside "ChaosShield Video");
  * adds the ChaosQueue overlay Browser Source to each --scene;
  * with --hide, turns OFF (eye off, not deleted) the named items in each --scene, e.g. Nero's.
Nothing is removed or renamed. Re-running changes nothing that is already in place.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from .. import config
from .obs_guard import Obs, ObsError

VIDEO_SCENE = "ChaosShield Video"
PLAYER = "ChaosQueue Player"
OVERLAY = "ChaosQueue Overlay"


async def run(args) -> int:
    cover = config.SHIELD_OBS_COVER_SOURCE
    if not config.SHIELD_OBS_URL:
        print("SHIELD_OBS_URL is not set", file=sys.stderr)
        return 2
    obs = await Obs.connect(config.SHIELD_OBS_URL, config.SHIELD_OBS_PASSWORD)
    apply = args.apply
    log = []

    def say(msg):
        log.append(msg)
        print(("DO   " if apply else "PLAN ") + msg)

    try:
        vs = await obs.call("GetVideoSettings")
        W, H = vs["baseWidth"], vs["baseHeight"]
        scenes = {s["sceneName"] for s in (await obs.call("GetSceneList"))["scenes"]}
        inputs = {i["inputName"]: i["inputKind"] for i in (await obs.call("GetInputList"))["inputs"]}
        for s in args.scene:
            if s not in scenes:
                print(f'Scene "{s}" does not exist in the current OBS scene collection '
                      f'(the active one is selected in the Scene Collection menu).', file=sys.stderr)
                return 2
        print(f"OBS canvas {W}x{H}; scene collection: "
              f"{(await obs.call('GetSceneCollectionList'))['currentSceneCollectionName']}")

        player_url = f"{args.local_url}/player?key={config.SHIELD_PLAYER_TOKEN}"
        overlay_url = f"{args.local_url}/overlay"

        async def item_id(scene, source):
            try:
                return (await obs.call("GetSceneItemId", {"sceneName": scene, "sourceName": source}))["sceneItemId"]
            except ObsError:
                return None

        # ---- the protected video scene: player below, cover above (cover ON)
        if VIDEO_SCENE not in scenes:
            say(f'create scene "{VIDEO_SCENE}"')
            if apply:
                await obs.call("CreateScene", {"sceneName": VIDEO_SCENE})
        have_video_scene = apply or VIDEO_SCENE in scenes

        if PLAYER not in inputs:
            say(f'create Browser Source "{PLAYER}" ({W}x{H}, audio via OBS) in "{VIDEO_SCENE}"')
            if apply:
                await obs.call("CreateInput", {
                    "sceneName": VIDEO_SCENE, "inputName": PLAYER, "inputKind": "browser_source",
                    "inputSettings": {"url": player_url, "width": W, "height": H, "reroute_audio": True,
                                      "shutdown": False, "restart_when_active": False},
                    "sceneItemEnabled": True})
        elif have_video_scene and await item_id(VIDEO_SCENE, PLAYER) is None:
            say(f'add existing "{PLAYER}" to "{VIDEO_SCENE}"')
            if apply:
                await obs.call("CreateSceneItem", {"sceneName": VIDEO_SCENE, "sourceName": PLAYER})

        if cover not in inputs:
            say(f'create Image Source "{cover}" ({args.cover_file}) above the player, ENABLED')
            if apply:
                await obs.call("CreateInput", {
                    "sceneName": VIDEO_SCENE, "inputName": cover, "inputKind": "image_source",
                    "inputSettings": {"file": args.cover_file}, "sceneItemEnabled": True})
        elif have_video_scene and await item_id(VIDEO_SCENE, cover) is None:
            say(f'add existing "{cover}" to "{VIDEO_SCENE}"')
            if apply:
                await obs.call("CreateSceneItem", {"sceneName": VIDEO_SCENE, "sourceName": cover,
                                                   "sceneItemEnabled": True})

        if apply:    # cover must be enabled and strictly above the player, whatever order it was added in
            cid, pid = await item_id(VIDEO_SCENE, cover), await item_id(VIDEO_SCENE, PLAYER)
            await obs.call("SetSceneItemEnabled", {"sceneName": VIDEO_SCENE, "sceneItemId": cid,
                                                    "sceneItemEnabled": True})
            idx = lambda r: r["sceneItemIndex"]       # noqa: E731
            if idx(await obs.call("GetSceneItemIndex", {"sceneName": VIDEO_SCENE, "sceneItemId": cid})) < \
               idx(await obs.call("GetSceneItemIndex", {"sceneName": VIDEO_SCENE, "sceneItemId": pid})):
                top = len((await obs.call("GetSceneItemList", {"sceneName": VIDEO_SCENE}))["sceneItems"]) - 1
                await obs.call("SetSceneItemIndex", {"sceneName": VIDEO_SCENE, "sceneItemId": cid,
                                                      "sceneItemIndex": top})
                say("move the cover above the player")

        # ---- the overlay (one shared source, added to every target scene)
        for scene in args.scene:
            if OVERLAY not in inputs:
                say(f'create Browser Source "{OVERLAY}" ({W}x{H}) in "{scene}"')
                if apply:
                    await obs.call("CreateInput", {
                        "sceneName": scene, "inputName": OVERLAY, "inputKind": "browser_source",
                        "inputSettings": {"url": overlay_url, "width": W, "height": H}, "sceneItemEnabled": True})
                inputs[OVERLAY] = "browser_source"       # later scenes get "add existing"
            elif await item_id(scene, OVERLAY) is None:
                say(f'add existing "{OVERLAY}" to "{scene}"')
                if apply:
                    await obs.call("CreateSceneItem", {"sceneName": scene, "sourceName": OVERLAY,
                                                       "sceneItemEnabled": True})

        # ---- nested protected video tile in each target scene (half size, bottom right; move it freely)
        for scene in args.scene:
            if await item_id(scene, VIDEO_SCENE) is None:
                say(f'add "{VIDEO_SCENE}" to "{scene}" as one item, 50% size, bottom right')
                if apply:
                    r = await obs.call("CreateSceneItem", {"sceneName": scene, "sourceName": VIDEO_SCENE,
                                                           "sceneItemEnabled": True})
                    await obs.call("SetSceneItemTransform", {
                        "sceneName": scene, "sceneItemId": r["sceneItemId"],
                        "sceneItemTransform": {"positionX": W / 2, "positionY": H / 2,
                                               "scaleX": 0.5, "scaleY": 0.5}})

        # ---- hide (eye off) the named items, e.g. Nero's sources
        for scene in args.scene:
            for name in args.hide:
                iid = await item_id(scene, name)
                if iid is None:
                    print(f'     (no "{name}" in "{scene}")')
                    continue
                on = (await obs.call("GetSceneItemEnabled", {"sceneName": scene, "sceneItemId": iid}))[
                    "sceneItemEnabled"]
                if on:
                    say(f'hide "{name}" in "{scene}" (eye off; click the eye to bring it back)')
                    if apply:
                        await obs.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": iid,
                                                                "sceneItemEnabled": False})

        if not log:
            print("Nothing to do: everything is already in place.")
        elif not apply:
            print("\nDry run only; nothing was changed. Re-run with --apply to make these changes.")
        return 0
    finally:
        await obs.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--scene", action="append", required=True, help="target scene (repeat for several)")
    p.add_argument("--hide", action="append", default=[], help="item to switch off in each target scene")
    p.add_argument("--cover-file", required=True, help="path of the cover image ON THE OBS MACHINE")
    p.add_argument("--local-url", default="http://127.0.0.1:8000", help="app address as OBS sees it")
    p.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    sys.exit(asyncio.run(run(p.parse_args())))


if __name__ == "__main__":
    main()
