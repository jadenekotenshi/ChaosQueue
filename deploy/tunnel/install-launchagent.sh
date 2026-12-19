#!/bin/sh
# Install (or reinstall) the per-user launchd agent that runs tunnel-guard.sh at login and keeps it running.
# It reads TUNNEL_CONTROL_TOKEN from the app's .env and keeps a private copy (mode 600) outside ~/Documents, which
# macOS does not let background processes read. Re-run after changing the token.
#   deploy/tunnel/install-launchagent.sh            install and start
#   deploy/tunnel/install-launchagent.sh uninstall  stop and remove
set -eu
LABEL=com.chaosqueue.tunnelguard
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
UIDN=$(id -u)
DEST="$HOME/.chaosqueue-tunnel"
if [ "${1:-}" = "uninstall" ]; then
  launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"; echo "removed $LABEL (the cloudflared container is left as it is: start it with docker if it is stopped)"; exit 0
fi
DOCKER=$(command -v docker || true)
[ -n "$DOCKER" ] || { echo "docker not found on PATH" >&2; exit 1; }
TOKEN=$(sed -n 's/^TUNNEL_CONTROL_TOKEN=//p' "$ROOT/.env" | tr -d '"' | head -1)
[ "${#TOKEN}" -ge 24 ] || { echo "TUNNEL_CONTROL_TOKEN (24+ characters) is missing from $ROOT/.env" >&2; exit 1; }
umask 077
mkdir -p "$DEST"; chmod 700 "$DEST"
cp "$ROOT/deploy/tunnel/tunnel-guard.sh" "$DEST/tunnel-guard.sh"; chmod 700 "$DEST/tunnel-guard.sh"
printf 'Authorization: Bearer %s\n' "$TOKEN" > "$DEST/header"; chmod 600 "$DEST/header"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
DOCKER_DIR=$(dirname "$DOCKER")
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>$DEST/tunnel-guard.sh</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$DOCKER_DIR:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>CQ_TOKEN_FILE</key><string>$DEST/header</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/chaosqueue-tunnelguard.log</string>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/chaosqueue-tunnelguard.log</string>
</dict></plist>
PL
launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$UIDN" "$PLIST"
echo "installed $LABEL; it checks the app every 2 seconds"
