#!/bin/sh
# Install (or reinstall) a per-user launchd agent that starts Caddy at login and restarts it if it dies.
# macOS blocks background processes from reading ~/Documents, so the Caddyfile and the certificate/key are
# COPIED to ~/.chaosqueue-caddy (private, mode 700). Re-run this script after the certificate is renewed.
#   deploy/lan/install-launchagent.sh            install and start
#   deploy/lan/install-launchagent.sh uninstall  stop and remove
set -eu
LABEL=com.chaosqueue.caddy
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
UIDN=$(id -u)
DEST="$HOME/.chaosqueue-caddy"
if [ "${1:-}" = "uninstall" ]; then
  launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"; echo "removed $LABEL (certificate copies remain in $DEST; delete them if no longer needed)"; exit 0
fi
CADDY=$(command -v caddy || true)
[ -n "$CADDY" ] || { echo "caddy not found; run: brew install caddy" >&2; exit 1; }
[ -f "$ROOT/certs/chaosqueue.angel.xebec.ws.crt" ] && [ -f "$ROOT/certs/chaosqueue.angel.xebec.ws.key" ] \
  || { echo "certificate/key missing in $ROOT/certs" >&2; exit 1; }
umask 077
mkdir -p "$DEST"; chmod 700 "$DEST"
cp "$ROOT/deploy/lan/Caddyfile" "$DEST/Caddyfile"
cp "$ROOT/certs/chaosqueue.angel.xebec.ws.crt" "$ROOT/certs/chaosqueue.angel.xebec.ws.key" "$DEST/"
CERT_DIR="$DEST" "$CADDY" validate --config "$DEST/Caddyfile" >/dev/null
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$CADDY</string><string>run</string><string>--config</string><string>$DEST/Caddyfile</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>CERT_DIR</key><string>$DEST</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/chaosqueue-caddy.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/chaosqueue-caddy.log</string>
</dict></plist>
PL
chmod 644 "$PLIST"
# bootout is asynchronous: starting the new agent straight away can fail with "Input/output error".
# Wait for the old one to go, then retry the start a few times before giving up (and say so loudly,
# because a failed start leaves Caddy stopped).
launchctl bootout "gui/$UIDN/$LABEL" 2>/dev/null || true
i=0; while launchctl print "gui/$UIDN/$LABEL" >/dev/null 2>&1 && [ $i -lt 20 ]; do sleep 1; i=$((i+1)); done
n=0
until launchctl bootstrap "gui/$UIDN" "$PLIST" 2>/dev/null; do
  n=$((n+1))
  [ $n -lt 6 ] || { echo "FAILED to start $LABEL; Caddy is NOT running. Check: launchctl print gui/$UIDN/$LABEL" >&2; exit 1; }
  sleep 2
done
launchctl kickstart -k "gui/$UIDN/$LABEL"
echo "installed $LABEL (logs: ~/Library/Logs/chaosqueue-caddy.log)"
