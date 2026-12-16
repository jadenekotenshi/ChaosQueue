#!/bin/sh
# Emergency Kill Video: hides submitted video on the broadcast at once (audio keeps playing).
# Bind this to a global hotkey (see docs/chaosshield/OBS_SETUP.md). Runs on the same Mac as the app.
# The bearer token is read from .env and passed to curl on stdin, so it never appears in `ps`.
set -eu
DIR="$(cd "$(dirname "$0")/.." && pwd)"
TOKEN="$(sed -n 's/^SHIELD_API_TOKEN=//p' "$DIR/.env" | head -n1)"
[ -n "$TOKEN" ] || { echo "SHIELD_API_TOKEN not set in $DIR/.env" >&2; exit 1; }
if printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" |
   curl -sS --max-time 5 -o /dev/null -w '%{http_code}' -X POST -K - "${CHAOSQUEUE_LOCAL_URL:-http://127.0.0.1:8000}/shield/kill" | grep -q '^2'; then
  osascript -e 'display notification "Submitted video is now hidden." with title "ChaosShield: Kill Video"' >/dev/null 2>&1 || true
  echo "video killed"
else
  osascript -e 'display notification "Kill request FAILED. Hide the cover manually in OBS." with title "ChaosShield: Kill Video"' >/dev/null 2>&1 || true
  echo "kill request failed" >&2; exit 1
fi
