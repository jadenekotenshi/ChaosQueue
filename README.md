# ChaosQueue

Music submission queue: submit (link or audio file) → moderation → free / paid queue. Paid options: Skip ($7) and Super Skip ($15, front of paid queue). Export to CSV / XLSX / ODS from `/admin`.

**Play order:** Super Skips (oldest first) → Skips (oldest first) → Free (oldest first).
Payment is taken at submission; moderators can only approve paid items once payment is confirmed. Rejected paid items appear in a "refund due" list with a one-click Stripe refund.

## Local (Docker)
    cp .env.example .env   # set SECRET_KEY and ADMIN_PASSWORD
    docker compose up -d --build   # http://localhost:8000, moderator at /admin
Default `PAYMENT_MODE=mock` shows a fake pay button (refused unless BASE_URL is localhost).

## Production (DigitalOcean)
1. Point a DNS A record at the droplet; open ports 80/443 only (ufw).
2. In `.env`: `BASE_URL=https://your.domain`, `DOMAIN=your.domain`, `PAYMENT_MODE=stripe`, Stripe keys, 32+ char `SECRET_KEY`, 12+ char `ADMIN_PASSWORD`.
3. Stripe dashboard → webhook to `https://your.domain/stripe/webhook`, events `checkout.session.completed` and `checkout.session.async_payment_succeeded`; put its signing secret in `STRIPE_WEBHOOK_SECRET`.
4. `docker compose -f docker-compose.prod.yml up -d --build`
5. Back up the `chaosqueue-data` volume (SQLite DB + uploads).

## OBS overlay
In OBS add a **Browser Source** with URL `https://your.domain/overlay`, width 1920, height 1080 (the page background is transparent). It polls every 3 s and shows **Now playing** (the head of the queue, until a moderator presses Next track) and **Up next**. Options: `?count=5` (0-10 rows), `?pos=right`, `?scale=1.25`. It is public but only shows title, artist, submitter name and tier of approved songs.

## Branding
Button/header art lives in `app/static/img/` (supplied pack). Unused so far: `hold`, `pause`, `skip`, `end_show`.

## Security notes
Startup refuses insecure production config. CSRF origin check, login/submit rate limits, CSP and other headers, upload extension + magic-byte checks and size cap, randomised stored filenames, spreadsheet formula-injection neutralised in exports, Stripe webhook signature + amount check, non-root read-only container, app port not public in prod. Uploads are only served to logged-in moderators. Limits: single shared moderator password, in-memory rate limits (single worker).

## Tests
    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pytest
