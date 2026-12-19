#!/bin/sh
# Host helper for the "Shut down public access" button. Every few seconds it asks the app (on this machine only)
# whether the public should be let in, stops or starts the cloudflared container to match, and tells the app what it
# found. It can touch ONE thing: the container labelled as the compose service "cloudflared". The app never gets
# Docker access; it only states a wish.
#   Needs: CQ_TOKEN_FILE  (a file holding "Authorization: Bearer <TUNNEL_CONTROL_TOKEN>", mode 600)
#          CQ_URL         (default http://127.0.0.1:8000)
#          CQ_PROJECT     (compose project name, default chaosqueue)
set -u
URL=${CQ_URL:-http://127.0.0.1:8000}
PROJECT=${CQ_PROJECT:-chaosqueue}
HDR=${CQ_TOKEN_FILE:?CQ_TOKEN_FILE is required}
EVERY=${CQ_EVERY:-2}

ids() {   # container ids of the tunnel (all=1 includes stopped ones)
  docker ps ${1:+-a} -q --filter "label=com.docker.compose.project=$PROJECT" --filter "label=com.docker.compose.service=cloudflared"
}

while :; do
  body=$(curl -fsS -m 4 -H "@$HDR" "$URL/tunnel/state" 2>/dev/null) || { sleep "$EVERY"; continue; }   # app down or restarting: change nothing
  running=$(ids)
  case "$body" in
    *'"public_access":false'*)
      if [ -n "$running" ]; then docker stop $running >/dev/null 2>&1; running=$(ids); fi ;;
    *'"public_access":true'*)
      if [ -z "$running" ]; then
        all=$(ids all)
        [ -n "$all" ] && docker start $all >/dev/null 2>&1
        running=$(ids)
      fi ;;
  esac
  if [ -n "$running" ]; then state=true; else state=false; fi
  curl -fsS -m 4 -X POST -H "@$HDR" -H 'Content-Type: application/json' -d "{\"running\":$state}" "$URL/tunnel/ack" >/dev/null 2>&1
  sleep "$EVERY"
done
