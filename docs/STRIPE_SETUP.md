# Turning on Stripe payments (Skip / Priority Skip)

The app is already wired for Stripe Checkout; it only needs keys and a webhook. Do it in **test mode first**, and
switch to live only after a full test purchase and refund work. Stripe keys go into the Mac's `.env` by you; they are
never put in the repo, chat or a ticket.

## How it works
1. A submitter picks Skip ($7) or Priority Skip ($15). The app creates a Stripe Checkout session for exactly that
   amount (amounts come from `SKIP_PRICE_CENTS` / `SUPER_SKIP_PRICE_CENTS`, currency from `CURRENCY`) and redirects there.
   Card details are only ever entered on Stripe's page.
2. When Stripe confirms the payment it calls `POST /stripe/webhook`. The app verifies the signature, then marks the
   submission paid **only if** the session id, amount and currency match what it created. Only then can a
   moderator approve it. A song that was never paid for takes no queue slot.
3. A rejected or removed paid song shows a **Refund** button (administrators only) that refunds the payment in Stripe.

## Steps (test mode)
1. **Stripe dashboard (Test mode)** → Developers → API keys. Create a **restricted key** rather than using the full
   secret key: permissions *Checkout Sessions: Write* and *Refunds: Write* (everything else None). Copy it.
2. **Developers → Webhooks → Add endpoint**: URL `https://queue.angelwreck.com/stripe/webhook`; events
   `checkout.session.completed` and `checkout.session.async_payment_succeeded`. Copy its **signing secret** (`whsec_...`).
3. **On mewcat-studio** edit `~/ChaosQueue/.env` (keep it owner-only):
   ```
   PAYMENT_MODE=stripe
   STRIPE_SECRET_KEY=rk_test_...        # the restricted key (an sk_test_ key also works)
   STRIPE_WEBHOOK_SECRET=whsec_...
   ```
   Then restart: `docker compose -f docker-compose.yml -f docker-compose.tunnel.yml up -d` (the app refuses to start
   in stripe mode without both values).
4. **Cloudflare**: the webhook must reach the app. Do not put Access, a challenge or Bot Fight Mode in front of
   `/stripe/webhook` (Stripe cannot solve them); a WAF "skip" rule for that path is the safe way. Keep the rate limit
   rule off that path.
5. **Test purchase**: submit a Skip with Stripe's test card `4242 4242 4242 4242` (any future expiry, any CVC). You
   should land back on your submission page, and within a few seconds it shows as paid and a moderator can approve it.
   Then reject it and use **Refund**; confirm the refund appears in the Stripe dashboard.
6. **Failure checks**: use card `4000 0000 0000 0002` (declined) and close the Checkout tab: the song must stay
   unpaid and take no slot. In the dashboard's webhook page every delivery should be `200`.

## Going live
Repeat steps 1-3 in **Live mode** (separate keys, a separate webhook endpoint and signing secret), and make a real
small purchase and refund. Check the Terms wording about paid skips (`/admin/terms`) and your Stripe business and
payout details first. Leave `ALLOW_MOCK_PAYMENTS` unset.

## If "Submit a song" does nothing on a paid submission
The page's security policy (`form-action`) must allow the redirect to `https://checkout.stripe.com`; the app adds it
automatically when `PAYMENT_MODE=stripe` (and only then). If it ever regresses, the browser console says
"Sending form data ... violates ... form-action".

## If a payment goes through but the song stays "awaiting payment"
That means the webhook did not arrive or did not verify: look at the endpoint's recent deliveries in Stripe, and at
`docker compose logs app`. Fix the cause and use **Resend** on the event in Stripe; it is safe to deliver twice.
