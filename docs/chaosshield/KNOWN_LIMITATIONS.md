# ChaosShield: known limitations

ChaosShield **reduces** risk. It is not a medical device, not certified, and does **not** guarantee that
a video is safe or that a seizure cannot be triggered. Photosensitivity varies by person, and many
triggers (including some patterns, colours, rapid scene changes and camera motion) are outside any
published criteria.

- Not validated against professional tools yet (see VALIDATION.md). Video playback ships disabled.
- Ofcom guidance not verified or encoded.
- HDR, BT.2020/wide-gamut, interlaced, multi-video-stream and > 20 minute videos are rejected, not analysed.
- YouTube and other links cannot be screened (no compliant frame access). They are locked, and no
  audio-only fallback exists unless a file is supplied.
- Submitted links are clickable in the moderator queue (opening in a new tab) and are **not screened**; anyone who clicks one is exposed to whatever the page contains. A photosensitive person should not click them.
- Shows played in tools **outside** `/player` are not protected by ChaosShield.
- Moderators cannot safely review video visually; no separate reviewer role exists yet.
- OBS control is a cover-layer guard needing manual OBS setup; untested against real OBS. Scenes without
  the cover source, and any other source playing media, are unprotected.
- Single worker, single machine; rate limits and heartbeat assume one app instance.
- Protection is only as strong as its operation: a manually armed system, a correct `.env`, and OBS
  configured to use only the `/player` source.
- Screening runs on a downscaled, area-averaged copy; tiny flashing regions can be diluted.
- Pattern detection is a heuristic approximation of an informative attachment, not a complete
  spatial-frequency model.
- Hardware decoding (VideoToolbox) is not available in the Docker VM and is untested.
