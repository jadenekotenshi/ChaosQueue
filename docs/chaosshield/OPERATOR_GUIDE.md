# ChaosShield: operator guide

**Nothing here guarantees safety. When in doubt, leave video locked and play audio only.**

## Turning it on and off
ChaosShield is **off** until an administrator presses **Turn ChaosShield on** on its page. Off means:
- nothing is screened, marked or held back for flashing; moderators' review and the flashing-lights warnings do that job;
- **moderators watch every uploaded video.** On the song, press **Watch the video**, confirm that you are not photosensitive,
  and play it. **Reject** the song if it isn't safe. **Approving it approves the video too**, and it then shows on stream
  through the OBS player. The Approve button asks first whether someone has watched it;
- a video nobody has reviewed plays as sound only (one without sound can't start). That covers songs approved while ChaosShield
  was on, or before the file was ready: open **Watch the video** on the song and press **Allow this video**;
- the approval is for that exact file. If the file is changed, it has to be watched again. **Sound only from now on** takes it back;
- `SHIELD_VIDEO_PLAYBACK_ENABLED` and arming have no effect: they are about trusting the automatic screening;
- **Kill Video** works as always. An administrator ends it with **Show approved videos again** on the ChaosShield page;
- links and the malware scan are not affected.

Turning it on screens tonight's uploads, and they can't be played until that finishes: do it before a show or between
songs. Video starts out disarmed. The rest of this guide describes ChaosShield when it is on. The switch is in the audit trail.

## Everyday flow
1. A submission with a video file is screened automatically the moment it is uploaded.
2. In the moderator page each song shows a **ChaosShield** status (icon + words, static):
   Awaiting Scan · Acquiring Media · Screening · Passed Screening · Potential Hazard · Video Blocked ·
   Scan Failed · Unsupported Media · Audio Only. Open **ChaosShield report** for the timestamped events.
3. You never see the video while moderating, unless you open a blocked one on purpose (see *Reviewing a blocked video*).
   The audio preview is an extracted audio track.
4. **Next track** only starts songs that have authorized media. A song with no safe media stays in the
   queue with *Video LOCKED / Audio-only NOT AVAILABLE*: use **Send back** and ask for a media file.
5. A paid skip changes queue position only. It never skips screening.

## Show setup (one time)
- Set `SHIELD_PLAYER_TOKEN` and `SHIELD_API_TOKEN` in `.env` (long random strings).
- OBS: add a **Browser Source** `https://<your domain>/player?key=<SHIELD_PLAYER_TOKEN>`,
  1920×1080, tick *Control audio via OBS*. It shows a static ChaosQueue backdrop when idle.
- **Video is disabled** until `SHIELD_VIDEO_PLAYBACK_ENABLED=1` **after** validation sign-off
  (VALIDATION.md). While disabled, every screened video plays **audio-only** with the backdrop.

## OBS guard
Follow OBS_SETUP.md. The panel's **OBS guard** card must read CONNECTED with the cover found in every scene
that has the player. If it does not, treat the broadcast as unprotected and keep video disabled.

## Arming video (only after sign-off)
ChaosShield panel -> **Arm video**. The app **starts disarmed every time** it restarts. Video plays
only if: armed, engine online, result is a current PASSED (or a block an administrator overrode), file unchanged, song approved.

## Reviewing a blocked video
For videos marked *Video Blocked* or *Potential Hazard*. **Never review these if you are photosensitive, or where someone
who is can see your screen.**
1. Open **Review this video** on the song (moderator page), or **Review** under *Blocked videos* in the ChaosShield panel.
   The first page only lists what was found and when. Moderators and administrators can open it; operators can't.
2. Confirm that you are not photosensitive. The video appears small and paused; nothing plays by itself. *Go to 2 s before*
   jumps to each flagged moment, *STOP AND HIDE* hides it.
3. An **administrator** can then **override the block**, with a reason. This is for that one submission. It adds a
   flashing-lights warning to the song, so the operator is asked before it starts, and it goes in the audit trail.

An override replaces only the screening result. Video must still be enabled in the configuration and armed, the engine
online, the song approved and its warning in place, and Kill Video works as always. The override lapses if the file
changes, the video is screened again or the profile changes. It can't be given while the song is on air. **Block this
video again** (any moderator) takes effect at once. Files that failed to scan or are of an unsupported kind can't be
overridden, because nothing is known about where they flash: ask for another file.

## Emergency: Kill Video
- Panel button **KILL VIDEO**, or **Ctrl+Shift+K** on any operator page, or a system-wide shortcut:
  ```
  curl -X POST -H "Authorization: Bearer $SHIELD_API_TOKEN" https://<domain>/shield/kill
  ```
  Put that in a macOS **Shortcuts** action (run shell script) bound to a key, or a Stream Deck
  "System: Website/Open" is not enough: use a "Multi Action -> Run command".
- Kill hides video from the operator view and the broadcast within ~0.3 s and keeps the audio. It also
  **disarms** video; it stays hidden until you press *Restore / arm video*.
- If anything is uncertain: Kill first, investigate after.

## Profiles
*Enhanced Protection* (default) is stricter than the published criteria; some benign videos will be
blocked. *Standard* uses the published criteria only. Neither guarantees safety. Changing profile
re-scans everything and locks video until re-scans finish.

## Maintenance
Panel -> *Re-scan all active*, *Clear screening cache*. Diagnostics table lists recent jobs/errors.
Temporary derived audio is cleaned automatically. Back up the `chaosqueue-data` volume.
