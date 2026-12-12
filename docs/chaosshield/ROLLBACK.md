# ChaosShield rollback

ChaosShield is additive. To roll back:
1. `git revert` the ChaosShield commit(s) (or check out the previous commit) and rebuild:
   `docker compose up -d --build`.
2. The `screenings` table and the extra settings rows are ignored by older code; no data migration is
   needed. Uploaded video files remain in `/data/uploads` and are inert.
3. Rolling back **removes the protections**: older code serves uploads directly and shows links.
   Do not run video through a rolled-back build with the photosensitive operator present.
4. Quick disable without rollback: leave `SHIELD_VIDEO_PLAYBACK_ENABLED=0` (default). Video is then
   never shown by ChaosShield; audio-only still works.
