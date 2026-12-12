# ChaosShield OBS setup

OBS shows the ChaosQueue **player** (a Browser Source) with a static **cover** source layered above it.
The **OBS guard** (a separate process) keeps the cover ON, hiding the video from the broadcast while
the player's audio keeps playing, and turns the cover OFF only while ChaosShield says the current
song's video is authorized. It never shows video on any doubt.

## One-time setup in OBS
1. **Tools -> WebSocket Server Settings**: enable the server, port 4455, set a password.
2. Create a Browser Source named e.g. `ChaosQueue Player`: URL `https://<domain>/player?key=<SHIELD_PLAYER_TOKEN>`
   (locally `http://localhost:8000/player?key=...`), 1920x1080, tick **Control audio via OBS**.
   Untick *Shutdown source when not visible* and *Refresh when scene becomes active*.
3. Create the cover: an **Image** source (e.g. the shield/ChaosQueue backdrop) named exactly
   `ChaosShield Cover` (or set `SHIELD_OBS_COVER_SOURCE`), same size, placed **above** the player in the scene.
   Use **Add Existing** to put the same cover source into every scene that contains the player.
   Keep the cover **enabled (eye on)** when you save the scene: that is the safe default.
4. Put the on-screen info (overlay, webcam, etc.) **above** the cover if it should stay visible.
5. `.env`: `SHIELD_OBS_URL=ws://host.docker.internal:4455` (Docker) or `ws://127.0.0.1:4455` (native),
   `SHIELD_OBS_PASSWORD=...`. Restart the app. ChaosShield panel -> **OBS guard** should read CONNECTED
   and "found in N scene(s)".

## What the guard does
| Situation | Result |
|---|---|
| Guard connects/reconnects to OBS | cover ON in every scene (first command), then re-decides |
| Scene or preview change, scene added/removed | cover ON, re-discover scenes, then re-decide |
| Video authorized for the playing song, armed, engine online, not killed | cover OFF (video visible) |
| Kill Video, audio-only song, blocked video, nothing playing | cover ON |
| App down, slow (> 1 s), bad response, engine offline | cover ON |
| OBS not running | nothing to hide; on start the guard covers first |

Studio Mode: the cover is in the scene, so Preview and Program are both covered together.

## Limits (read these)
- The guard is an independent watchdog, but it cannot hide video **after it has itself crashed**; the
  player page's own fail-closed logic is the second layer (it hides video whenever the app does not confirm).
  The app restarts a dead guard within ~5 s.
- Only scenes containing the cover are protected. A scene with the player but **no cover** is not.
  The panel shows how many scenes contain the cover; check it matches your scenes.
- Any *other* OBS source that plays submitted media (e.g. a Media Source you add by hand) is outside ChaosShield.
- Tested against a **fake** obs-websocket server only; not yet against real OBS (see VALIDATION.md).
