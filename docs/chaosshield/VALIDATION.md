# ChaosShield validation report

**Status: NOT VALIDATED FOR PRODUCTION VIDEO PLAYBACK.**
`SHIELD_VIDEO_PLAYBACK_ENABLED` therefore ships as `0`: screened video plays **audio-only** until the
checklist at the bottom is completed and signed off by the owner. ChaosShield is not medically
certified and does not guarantee that any video is safe.

## What was verified (automated, 76 tests passing)

**Engine (26 synthetic-sequence tests, deterministic frames with exact timestamps)**
- 4 Hz luminance flashing is a hazard; 2 Hz is clean; slow fades are clean.
- 3 Hz is allowed by Standard (formal limit is 3 flashes/s) but flagged by Enhanced, and the report
  labels that event "Enhanced heuristic, not a formal criterion".
- Darker image >= 160 cd/m2 is exempt (BT.1702); luminance-step boundary tested at the 20 cd/m2 edge.
- Small region below the area threshold is clean; large region and Enhanced's smaller area flag.
- Saturated red: red/green swap at equal luminance is a hazard; slow red clean; dark noise not "red".
- Patterns: stationary, horizontal and changing stripe patterns; the **5-pair / 6-pair boundary**
  (found and fixed a real off-by-endpoints bug here: 5 pairs clean, 6 pairs hazard).
- Variable frame rate handled from presentation timestamps; 60 fps per-frame alternation = strobe;
  non-monotonic timestamps and malformed frames are rejected (fail closed).
- Extended (> 5 s) compliant flashing sequences -> CAUTION.

**Decode / scan (10 tests with real ffmpeg-encoded files)** strobing video BLOCKED with audio
extracted; static video PASSED; VFR; audio-only; corrupt, truncated and garbage files fail closed;
HDR (PQ/HLG), BT.2020 primaries or matrix, interlaced, over-length -> UNSUPPORTED. (A BT.2020-matrix
file without HDR tags initially passed; this was caught by a test and fixed.)

**Integration / fail-closed (22 tests)** pending job blocks everything; blocked video has audio-only
fallback and the original video is never served; silent blocked video has nothing playable; links are
UNSUPPORTED and not clickable; duplicates reuse cache; video stays locked while config disables it;
authorized path works, **Kill revokes video at once, keeps audio, kills old grants, and video stays
hidden until re-armed**; blocked video never plays even when armed; unapproved songs not
broadcast-authorized; file changed after screening -> locked; profile change invalidates results and
re-scans; stale engine heartbeat -> video hidden; app restart -> disarmed; any authorization
exception -> no playback; player/kill endpoints reject missing or wrong credentials; grant forgery,
expiry and binding; 24 concurrent requests after Kill all denied; paid skip does not bypass screening;
interrupted scans are re-queued, never trusted; editing in new media forces a re-scan.

**Docker end-to-end (real container, ffmpeg inside the read-only image, worker subprocess):** uploaded a
strobing MP4 and a calm MP4. The worker screened them in the background: strobe -> *Video Blocked*
(luminance flashes 00:00-00:03, large area, strobe-rate), calm -> *Passed Screening*. Both showed
*Video LOCKED* (config disables video) with audio-only available; the operator preview of each was an
audio-only `.m4a` (verified with ffprobe: audio stream only, original has video+audio). With both
approved and Next track pressed, the player state offered **audio only**, and direct video requests
with no, forged or wrong grants returned 403. The bearer-token Kill endpoint rejected a missing token
(401) and accepted the real one. **Video playback was never enabled during any of these checks.**

**Dev benchmark (not an OBS test):** 60 s 1080p30 H.264, software decode, nice 10, 2 threads:
Standard 10x realtime, Enhanced 5x realtime, ~70 MB peak RSS in the scanning process.

## What was NOT verified (read this)

1. **No comparison against a validated professional tool** (Harding FPA / PEAT) or the standard
   reference sequences was possible. Thresholds were implemented from the primary documents but the
   engine's *numeric agreement with professional tools is unknown*. False negatives are possible.
2. **Ofcom guidance was not verified** (site blocked automated access). Nothing from it is encoded.
3. **No OBS test broadcast.** CPU impact while streaming on the Mac Studio M4 Max, throttling behaviour,
   and `SHIELD_THREADS` / concurrency tuning are unmeasured. Start at 1 worker.
4. **The OBS Browser Source player has not been run inside OBS**, and its video path (show on an
   authorized response, hide on Kill / failed poll) was exercised only at the HTTP level, never with
   video visibly playing, because video playback is disabled pending sign-off.
5. **The OBS guard was tested only against a fake obs-websocket v5 server** (8 tests: cover-first on connect,
   video only when authorized, Kill/unreachable/scene-change/reconnect re-cover, wrong password, missing
   cover). Not tested against real OBS, its authentication, or its scene-item semantics.
6. VideoToolbox decode untested; accuracy impact of hardware decoders unmeasured.
7. Real-world codecs, odd containers and long files beyond the synthetic and generated ones.
8. Only blocked videos can be reviewed visually (OPERATOR_GUIDE.md); an override rests on the reviewer's judgement.

## Known design approximations (sources of false positives / negatives)
- Frames are analysed at 320x180 (area-averaged). Very small flashing regions (< a few source pixels
  at 1080p) can dilute; Enhanced reduces but does not remove this.
- Red flash uses an anchor-based tracker on saturated red with u'v' distance; edge cases near the
  0.8 ratio can differ from professional analysers.
- Spatial patterns use smoothed-extrema stripe counting along rows/columns: heuristic approximation
  of BT.1702 Attachment 1, not a Fourier/contrast-sensitivity model. Diagonal and curved patterns
  are less reliably counted. There is no smooth-flow exemption (conservative: more false positives).
- Fixed 25 %-of-10-degree-field reference geometry assumes a normal viewing distance; display size
  and distance of viewers are unknown.
- Large false-positive rate is expected under Enhanced; this is intentional.
- Audio is not analysed (not a photosensitivity hazard).

## Sign-off checklist before enabling video
- [ ] Analyse the reference sequences and several known-hazard clips with a professional tool and
      with ChaosShield; record agreement (done by someone other than the photosensitive operator,
      who must never view hazardous test footage).
- [ ] Run an OBS test broadcast: measure dropped frames with a scan running; tune nice/threads.
- [ ] Load `/player` in OBS; verify Kill (button, Ctrl+Shift+K, and bearer-token shortcut) hides video
      in the broadcast and preview within a second, and that audio continues.
- [ ] Kill the app/worker mid-playback; confirm video hides (player fails closed) and returns disarmed.
- [ ] Owner reviews KNOWN_LIMITATIONS.md and explicitly accepts the residual risk.
- [ ] Then set `SHIELD_VIDEO_PLAYBACK_ENABLED=1`, restart, and arm.
