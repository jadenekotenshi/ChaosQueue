# ChaosShield troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| Panel says engine OFFLINE | worker not running / crashed | Docker: `docker compose logs app`; the app restarts the worker every ~5 s. Video is locked meanwhile (by design) |
| Everything is "Awaiting Scan" | worker offline or busy | check panel (Pending jobs); machine load may be throttling it (`SHIELD_MAX_LOAD_PER_CORE`) |
| "Scan Failed: Decoder reported ..." | corrupt/truncated file | ask submitter for a new file (Send back) |
| "Unsupported Media" | HDR/BT.2020, interlaced, >20 min, odd container, link | ask for an SDR progressive MP4/MOV/WebM/MKV |
| Video won't show though PASSED | not armed / video disabled in config / engine offline / not approved | panel "Reasons" line says which |
| Video LOCKED after changing profile | re-scan pending | wait for Pending jobs to clear |
| Video hides after restart | restart disarms on purpose | Arm video again |
| Player shows backdrop only | wrong/missing `key=` or nothing playing | check `SHIELD_PLAYER_TOKEN` and "Now playing" |
| Scan slow while streaming | load throttle | expected; lower `SHIELD_THREADS` or leave it |
| Kill API returns 401/404 | token missing/wrong | set `SHIELD_API_TOKEN`; use `Authorization: Bearer ...` |
