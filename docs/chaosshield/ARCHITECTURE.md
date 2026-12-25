# ChaosShield: architecture

*Screen first. Stream second.* ChaosShield reduces photosensitivity risk. It is **not a medical
device and does not guarantee safety.** The primary operator has photosensitive epilepsy, so every
design choice defaults to **video hidden**.

## 1. What the inspection found (Phase 1)

| Area | Finding |
|---|---|
| Stack | FastAPI + SQLAlchemy/SQLite, Jinja2 templates, no JS framework, Docker (+ Caddy in prod) |
| Media playback | **ChaosQueue had no player.** Show playback happens in the host's own tools (outside the app) |
| Uploads (before) | audio only; stored under random names; served to moderators via `/admin/file/<id>` |
| Links (before) | stored and shown to moderators as clickable `<a href>` (a direct path to exposure) |
| YouTube | only a stored URL; the app never fetched frames or embedded anything |
| OBS (before) | one read-only **overlay** browser source (`/overlay`); no OBS WebSocket control |
| Embeds / thumbnails | none; CSP is `default-src 'none'` with `img-src/media-src 'self'` |

### Every pathway by which a submitted video could become visible

| # | Pathway | Before | Now |
|---|---|---|---|
| 1 | Moderator clicks a submitted link | clickable | **still clickable by design** (moderators must review links; opens in a new tab with `noopener noreferrer`). Links cannot be screened, so this path is NOT protected by ChaosShield; a photosensitive person should not click them |
| 2 | `/admin/file/<id>` operator preview | served the upload | **audio only**, via `decide()`; the original video is never served |
| 3 | Audio element in moderator page | any upload | only when authorized audio exists |
| 4 | Queue advancement (Next track) | any head item | skips items with no authorized media (`SHIELD_ENFORCE`) |
| 5 | OBS browser source | n/a | `/player?key=` controlled player only |
| 6 | Player media URLs | n/a | signed grant **plus** a fresh `decide()` on every request (incl. range requests) |
| 7 | Public pages / overlay / exports | no media | unchanged: no media, no URLs of media |
| 8a | **Manually-vetted links** (operator Play, opt-in) | n/a | **Off by default.** An administrator can allow it in the ChaosShield panel (or `LINK_PLAYBACK=1` as the starting value). Then the operator can start link songs (Next, Previous, click an entry) and **Play opens the link in a new tab** that OBS window capture shows. That tab is **outside ChaosShield**: only the moderator's manual review and the flashing-lights warning protect it, and Kill Video does not cover it. Only the song on air can be opened (never an unreviewed link), the address is never written into the operator page, and warned songs ask for confirmation before starting and before opening. Files are unaffected. |
| 8 | Host's own external player | outside the app | **cannot be controlled by this app** (see blockers) |

## 2. Integration approach (least disruptive)

ChaosShield is a package (`app/chaosshield/`) plus one table (`screenings`) and four columns of
settings. Existing queue, payment, moderation and branding code is unchanged apart from gating
calls. A separate **worker process** does the decoding.

```
upload -> /submit ──> Screening row (PENDING) ─┐
                                               ▼
                     worker (nice 10, 1 job) ── ffprobe (file protocol only, format whitelist)
                                               ── sha256 ── cache lookup (hash+engine+profile)
                                               ── ffmpeg decode of EVERY frame + real PTS
                                               ── analyzer (flash / red / pattern)
                                               ── report JSON + audio-only extraction
                                               ▼
                       Screening(status, report, audio_file)
                                               │
 every playback path ──> auth.decide(submission, purpose) ──> video | audio_only | none
```

### State (kept separate from queue position, payment and moderation status)
`PENDING → ACQUIRING_MEDIA → SCANNING → PASSED | CAUTION | BLOCKED | SCAN_FAILED | UNSUPPORTED | AUDIO_ONLY`.
Only a **current PASSED** result can make video eligible. CAUTION is treated like BLOCKED.

### Playback authorization (`auth.decide`), the single control
Video requires **all** of: config enables video playback · operator has **armed** protection (resets
to disarmed on every app start and on Kill) · engine heartbeat fresh · file SHA-256 equals the
screened hash · result is PASSED from this engine version under the **selected profile** · (for
broadcast) submission is approved/playing. Any exception -> `none`. Grants are HMAC-signed, expire,
and are bound to submission, kind and content hash.

### Fail-closed triggers
Scan not complete / hazard / uncertain or incomplete decode / engine offline (stale heartbeat) /
grant expired / media changed / app restarted (disarmed) / authorization error / Kill. The player
polls every 300 ms and hides video on **any** failed or slow response; it does not depend on the
analysis service to tell it to hide.

### OBS guard
`app/chaosshield/obs_guard.py` is a separate process that keeps a static cover source above the player and
removes it only for authorized video. It re-covers first on every (re)connect and scene change. See OBS_SETUP.md.

### Controlled player & Kill Video
`/player?key=...` (OBS Browser Source) shows a static backdrop and plays video only while the latest
authorized state says so. **Kill** (panel button, Ctrl+Shift+K on the operator page, or a bearer-token
POST for Stream Deck/Shortcuts) sets *killed + disarmed*; the player switches to the extracted audio at
the same timestamp and hides video. Video stays hidden until deliberately re-armed. No flashing or
animated safety graphics are used anywhere.

## 3. Standards used (verified at the source where possible)

| Source | Status |
|---|---|
| ITU-R BT.1702-3 (11/2023) Guideline 1-2, Attachment 1, Annex 2 | **Read in full from the ITU PDF** |
| WCAG 2.2 SC 2.3.1 + glossary (general / red flash, relative luminance, saturated red) | Read from the W3C Understanding page |
| Ofcom flashing-images guidance | **Not verified** (site refused automated access). Nothing from it is encoded |

Encoded (FORMAL): flash = opposing luminance change ≥ 20 cd/m² with darker image < 160 cd/m² (SDR,
200 cd/m² peak, 2.4 gamma) / ≥ 10 % of max relative luminance with darker < 0.80 (WCAG, sRGB); flash
limit 3 per second (a begun 4th flash = violation); area = 25 % of a 10° field using the WCAG
341×256-at-1024×768 reference (also BT.1702's 25 % of screen, which this dominates); saturated red =
R/(R+G+B) ≥ 0.8 with a CIE 1976 u'v' change > 0.2; patterns = more than 5 light/dark stripe pairs,
stationary > 40 % or changing > 25 % of screen (BT.1702 Attachment 1, which is *informative*);
sequences longer than 5 s flagged as CAUTION (BT.1702 note).

**Standard vs Enhanced.** Standard uses the formal values above (plus two noise-rejection choices,
labelled heuristic). **Enhanced Protection (default) adds heuristics that are NOT in any standard**:
5 changes/s trigger, half-size luminance steps, smaller/closer-display field, 10 % area, looser red,
3-pair stripes. Reports label each event "meets formal criteria" or "Enhanced heuristic".

## 4. Technical blockers and open decisions (need the owner)

1. **Her playback tool is outside the app.** ChaosShield can only enforce where this app controls
   exposure. To be protective end to end, shows must be played through `/player` (OBS Browser
   Source). Until then the host's external player is out of scope.
2. **YouTube.** The Data API gives metadata, not frames. Downloading/ripping YouTube is not
   implemented (platform terms, and circumventing protections is out of bounds). Link submissions
   are therefore **UNSUPPORTED / video locked**; the workflow is to *Send back* and request a file.
3. **No audio-only option for YouTube links** is available compliantly, so a link has no safe
   media at all and cannot be started by Next track.
4. **Visual review** exists only for videos the screening blocked (BLOCKED or CAUTION): moderators and administrators,
   after confirming they aren't photosensitive, through `/admin/shield/review/<id>` with a signed grant bound to the person
   and the file. An administrator's override is stored on that screening row, so a new file, scan or profile drops it, and
   `decide()` still applies every other condition. Videos that passed can't be viewed for other reasons (explicit imagery etc.).
5. **OBS WebSocket guard** is implemented as a cover layer that needs setup in her OBS (OBS_SETUP.md)
   and has only been tested against a fake server, not real OBS.
6. **No validation oracle.** No reference sequences or professional analyser (e.g. Harding FPA /
   PEAT) were available, so detection has **not** been compared with one. Hence video playback is
   shipped **disabled**; see VALIDATION.md.
7. **Unsupported in v1 (fail closed):** HDR / BT.2020, interlaced, multiple video streams, > 20 min.
8. **Hardware decode.** VideoToolbox is available only natively on macOS, not inside the Docker VM.
   Software decode measured at ~5× realtime (Enhanced, 1080p30) on the dev machine.
