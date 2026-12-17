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

## Automated setup (recommended): `app.chaosshield.obs_setup`
Steps 2-4 above can be done for you. It builds ONE nested scene, `ChaosShield Video`, holding the player with
the cover layered above it (cover ON), and adds that scene to each scene you name as a single item, so the
player and its cover always move, scale and hide together. It also adds the `ChaosQueue Overlay` Browser Source
and can switch OFF (eye off, never delete) other items such as another queue's overlay. It is additive and
idempotent, and the default is a **dry run** that only reads OBS. OBS must be running with the WebSocket server on.
The cover image path is as OBS (the host) sees it; the player URL token is read from the app's environment and never printed.

    docker compose exec -T app python -m app.chaosshield.obs_setup \
      --scene "After Dark Submissions Screencap" --scene "AI Playground Submissions Screencap" \
      --hide "Nero Now Playing" --hide "Nero Q" --hide "Nero Alerts" \
      --cover-file "$HOME/ChaosShield-OBS/chaosshield-cover.png"          # dry run: prints the plan
    ... same command with --apply                                          # makes the changes

Back up the scene collection first (`~/Library/Application Support/obs-studio/basic/scenes/`). The new tile starts at half
size in the bottom-right corner; move or resize the `ChaosShield Video` item freely. Never move the cover or player separately.

## Emergency Kill Video shortcut
`scripts/kill-video.sh` calls the app's authenticated kill endpoint on this Mac (token read from `.env`, never shown
in `ps`) and shows a macOS notification saying whether it worked. Bind it to a global hotkey, e.g. **Ctrl+Opt+Cmd+K**:
Shortcuts app -> New Shortcut -> *Run Shell Script* with the full path to `scripts/kill-video.sh` -> Shortcut Details (i)
-> *Add Keyboard Shortcut*. The hotkey needs no OBS window focus. Test it with video OFF: it should notify "Submitted
video is now hidden." and the ChaosShield panel should show Kill active (use *Restore / arm video* to clear it).
The kill endpoint is blocked at the public hostname by design; the script talks to `127.0.0.1:8000`.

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

## Keeping the player key out of logs (and what to do if it leaks)
The OBS Browser Source URL carries the key (`/player?key=...`), and the player page repeats it on every poll and media
request. The app's access log used to record those URLs. It now masks secrets before writing them: `key=`, `g=`
(media grants), `token=` and similar query values become `***`, and a submitter's private link `/s/<token>` becomes
`/s/***`. Everything else on the line stays readable, so troubleshooting still works. If masking ever failed, the line
would be withheld rather than written unmasked. (`app/logmask.py`; Caddy keeps no access log, and cloudflared does not
log URLs.)

Masking only covers lines written from now on. Log lines written by an older version still contain the key until that
container is recreated (a normal deploy does this). If the key was ever pasted, screenshared or shown anywhere, rotate it:

1. In `.env` set `SHIELD_PLAYER_TOKEN` to a new random value, e.g. `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. Restart the app (`docker compose up -d`).
3. Update the OBS Browser Source URL with the new key (re-run `app.chaosshield.obs_setup` or edit the URL by hand).

Until step 3 the player shows its backdrop only, which is the safe state.

## Limits (read these)
- The guard is an independent watchdog, but it cannot hide video **after it has itself crashed**; the
  player page's own fail-closed logic is the second layer (it hides video whenever the app does not confirm).
  The app restarts a dead guard within ~5 s.
- Only scenes containing the cover are protected. A scene with the player but **no cover** is not.
  The panel shows how many scenes contain the cover; check it matches your scenes.
- Any *other* OBS source that plays submitted media (e.g. a Media Source you add by hand) is outside ChaosShield.
- Tested against a **fake** obs-websocket server only; not yet against real OBS (see VALIDATION.md).
