# Hosting ChaosQueue on the Mac Studio behind a Cloudflare Tunnel

The Mac makes an **outbound** connection to Cloudflare; visitors reach Cloudflare, which relays to the app.
No router port-forwarding, and the home IP isn't exposed. Cloudflare's dashboard wording changes from
time to time; the ideas below stay the same.

## What you need
- A domain whose DNS is on Cloudflare (free plan is fine). Example below: `queue.example.com`.
- Docker Desktop (or OrbStack/Colima) on the Mac Studio, this repo, and a Stripe account (live keys later).

### This deployment: `queue.angelwreck.com`, free-only at first
- **DNS must be on Cloudflare.** A tunnel's public hostname has to live in a zone in your Cloudflare account.
  `angelwreck.com` is currently served by GoDaddy nameservers (`*.domaincontrol.com`), so using it means moving
  the whole zone's DNS to Cloudflare. That affects everything on the domain (website, email MX/SPF/DKIM/DMARC,
  other subdomains). **Follow `docs/DNS_MOVE_CHECKLIST.md`**, which also keeps the existing GoDaddy forward to
  the Wix site working: in Cloudflare, add the site, check that **every** existing record was imported, then change
  the nameservers at GoDaddy. Do it at a quiet time, and keep the old records handy to roll back. If you would
  rather not move `angelwreck.com`, use a hostname under a domain that is already on Cloudflare instead.
- **Free-only launch:** set `PAYMENT_MODE=off`. Only the free queue is offered, no Stripe keys are needed, and
  the fake-payment mode is not used. Switch to `stripe` (with keys) when ready; nothing else changes.
- **Both addresses keep working:** `BASE_URL=https://queue.angelwreck.com` and
  `EXTRA_ORIGINS=https://chaosqueue.angel.xebec.ws` (the LAN name served by Caddy with your own CA).

## 1. Prepare the app
```
cp .env.example .env
```
Set in `.env`:
- `BASE_URL=https://queue.example.com`  (must be https; the app refuses to start in production otherwise).
  If you also serve the LAN name, set `EXTRA_ORIGINS=https://chaosqueue.angel.xebec.ws` so both can POST.
- `SECRET_KEY`, `ADMIN_PASSWORD` (long random values), `PAYMENT_MODE=stripe` with Stripe keys when ready
- `SHIELD_PLAYER_TOKEN`, `SHIELD_API_TOKEN` (long random values)
- `MAX_UPLOAD_MB=95`. **Cloudflare's Free and Pro plans cap request bodies at 100 MB**, so larger uploads
  fail at the edge. (Check the current limit for your plan.)
- Keep `SHIELD_VIDEO_PLAYBACK_ENABLED=0` until the validation checklist is done.

## 2. Create the tunnel (Cloudflare dashboard)
1. **Zero Trust -> Networks -> Tunnels -> Create a tunnel -> Cloudflared**; name it `chaosqueue`.
2. Choose the **Docker** install option and copy the **token** (the long string after `--token`).
   Do not run the command it shows; the compose file runs `cloudflared` for you.
3. Add a **Public hostname**: subdomain/domain `queue.example.com`, service type **HTTP**,
   URL `app:8000` (the app's name on the compose network).
4. Save the token:
   ```
   cp .env.tunnel.example .env.tunnel     # paste TUNNEL_TOKEN=...   (git-ignored)
   ```

## 3. Start it
```
docker compose -f docker-compose.yml -f docker-compose.tunnel.yml up -d --build
docker compose logs -f cloudflared       # look for "Registered tunnel connection"
```
Open `https://queue.example.com/queue`. The app itself still listens only on `127.0.0.1:8000` on the Mac.

## 4. Lock down what the public can reach (important)
**a) Block the OBS-only endpoints publicly.** OBS and Stream Deck run on the same Mac, so they should use
`http://127.0.0.1:8000`, never the public hostname. In **Cloudflare -> Security -> WAF -> Custom rules**
create a rule, action **Block**:
```
(http.host eq "queue.example.com" and
 (starts_with(http.request.uri.path, "/player") or starts_with(http.request.uri.path, "/shield/")))
```
Then in OBS use `http://127.0.0.1:8000/player?key=...`, and the kill shortcut becomes
`curl -X POST -H "Authorization: Bearer $SHIELD_API_TOKEN" http://127.0.0.1:8000/shield/kill`.

**b) Moderators and operators sign in over the internet; administrators cannot.** Moderator and operator accounts
work through the tunnel (operators so a co-host can run the queue remotely if something goes wrong; set
`OPERATOR_REMOTE_LOGIN=0` to keep them local-only). Administrator accounts are refused by the app for any request that
came through Cloudflare, so users, prices, exports, refunds, shows, terms, the audit trail and ChaosShield settings stay
LAN-only (see `docs/DEPLOY_LAN_HTTPS.md`). As belt and braces, also add a WAF **Block** rule for `/admin/users`,
`/admin/export`, `/admin/shows`, `/admin/audit`, `/admin/logins` and `/deck/` (the Stream Deck API already refuses anything
that carries Cloudflare headers). A remote operator controls the queue, overlays and
ChaosShield playback, but **Play** opens a link in *their* browser, not the window captured on the Mac running OBS.

**Recommended now that operators can sign in remotely: put staff behind Cloudflare Access (an extra login layer in
front of the app's own, with a one-time code to the person's email).** Zero Trust -> Access -> Applications -> Add ->
**Self-hosted**: hostname `queue.example.com`, with these paths as destinations: `admin`, `operator`; policy **Allow**
only the moderators' and operators' emails. That protects the staff consoles themselves. Do **not** put `login`,
`register`, `my`, `verify`, `account` or `home` behind Access: ordinary submitters create accounts and sign in there
(they have no access to any console, which the app enforces on every staff route). Leave `/`, `/submit`, `/s/*`,
`/queue`, `/login`, `/register`, `/my*`, `/verify/*`, `/account/*`, `/overlay*`, `/queueoverlay`, `/nowoverlay`,
`/alertoverlay` and **`/stripe/webhook` and `/paypal/webhook` public** (Stripe and PayPal cannot log in to Access).

**c) Add a rate-limit rule** on `/submit`, `/login` and `/register` (WAF -> Rate limiting rules) as a second layer;
the app already limits these per visitor IP, using the real visitor IP from `CF-Connecting-IP`.

## 5. Stripe (when you go live; skip for a free-only launch with `PAYMENT_MODE=off`)
Webhook endpoint: `https://queue.example.com/stripe/webhook`, event `checkout.session.completed`;
put the signing secret in `STRIPE_WEBHOOK_SECRET`. Test with Stripe test keys first. Full steps: [STRIPE_SETUP.md](STRIPE_SETUP.md).

## 6. OBS on the same Mac
Follow `docs/chaosshield/OBS_SETUP.md`; the app reaches OBS via `SHIELD_OBS_URL=ws://host.docker.internal:4455`.

## 7. Keep the Mac reliable
- System Settings -> Energy: prevent automatic sleeping; Docker Desktop -> General: **Start when you sign in**,
  and enable automatic login or sign in before the show. Containers use `restart: unless-stopped`.
- Back up the data volume (submissions, uploads, DB) regularly:
  `docker run --rm -v chaosqueue_chaosqueue-data:/data -v "$PWD":/b alpine tar czf /b/chaosqueue-backup.tgz -C /data .`
- Update: `git pull`, then rerun the `up -d --build` command. Watch Cloudflare/cloudflared and macOS updates.

## 8. Security notes
- The tunnel token is a credential: anyone with it can run a tunnel to your account. It lives only in
  `.env.tunnel` and the cloudflared container. Rotate it in the dashboard if it leaks.
- Visitors' uploads are decoded on the machine she streams from. The app runs as a non-root user in a
  read-only container, screening is low priority, and ChaosShield treats files as untrusted, but keep the
  Mac updated and keep Docker/ffmpeg current.
- Cloudflare terminates TLS and can see traffic (including upload contents) in the clear; that is how the
  service works.
- To stop public access immediately: `docker compose stop cloudflared` (the site goes offline, the app keeps
  running locally for OBS).

## 7a. The "Shut down public access" button
Administrators (on the local network) get a button on the moderator page that cuts the public off in two clicks and
restores it in one. While it is off the app itself answers every request that came through Cloudflare with a
"Temporarily offline" page (HTTP 503, so Stripe retries its webhooks later), and a small helper on the Mac also stops
the `cloudflared` container. This network, OBS and the Stream Deck are unaffected. The switch is stored in the database,
so it survives restarts and deploys (a deploy that restarts `cloudflared` is undone by the helper within seconds, and
the app keeps the public out meanwhile).

One-time setup on the Mac that runs Docker:
1. Put a random `TUNNEL_CONTROL_TOKEN` (24+ characters) in `.env` and rebuild (`up -d --build`).
2. `deploy/tunnel/install-launchagent.sh` installs a per-user launchd agent that runs `tunnel-guard.sh`. It checks the
   app every 2 seconds, stops or starts only the `cloudflared` container, and reports back, so the page can say whether
   the tunnel is really stopped. (`deploy/tunnel/install-launchagent.sh uninstall` removes it.)

Without the helper the button still works at the app, but the page warns that the tunnel process itself may be running.

## Rolling back
`docker compose -f docker-compose.yml up -d` (without the tunnel file) removes `cloudflared`; delete the
tunnel and public hostname in the Cloudflare dashboard.
