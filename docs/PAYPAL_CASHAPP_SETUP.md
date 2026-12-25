# Adding Cash App, PayPal and Venmo

Both work next to Stripe, so set Stripe up first ([STRIPE_SETUP.md](STRIPE_SETUP.md)) and keep `PAYMENT_MODE=stripe`
(or see "PayPal only" below).
They are independent: turn on either one, or both. Once there is more than one way to pay, the submit form shows a
**Pay with** choice when someone picks Skip or Priority Skip.

Keys go into `.env` on the server, typed by you. Never put them in the repo, chat or a ticket.

## Cash App (through Stripe)
Cash App Pay is part of Stripe, so there is no new account, key or webhook, and the money arrives with your other
Stripe payouts. It needs a US Stripe account and `CURRENCY=usd`, and only customers in the US can use it.

1. **Stripe dashboard (live mode)** → Settings → Payment methods → turn on **Cash App Pay**.
2. In `.env`: `STRIPE_CASHAPP=1`
3. Recreate the app (see below).

If step 1 is skipped, choosing Cash App says it is unavailable; cards keep working. Cash App may also appear on
Stripe's card page once it is on. Stripe allows Cash App refunds for 90 days after the payment; they can take up to
10 business days to arrive.

## PayPal
This uses your own PayPal **Business** account, and the money goes to that PayPal balance, not to Stripe.

1. **developer.paypal.com** → log in with the business account → Apps & Credentials. Choose **Sandbox** to test first,
   then **Live**. Create an app (type *Merchant*) and copy its **Client ID** and **Secret**.
2. In the same app, add a **webhook**: URL `https://queue.example.com/paypal/webhook` (your own address), events
   **Checkout order approved** and **Payment capture completed**. The webhook finishes payments for people who close
   the tab before coming back. There is no webhook secret to copy: the app does not believe the message, it asks PayPal.
3. In `.env`:
   ```
   PAYPAL_CLIENT_ID=...
   PAYPAL_CLIENT_SECRET=...
   PAYPAL_ENV=sandbox          # change to live, with the live keys, when testing is finished
   ```
4. Recreate the app. If only one of the two keys is set, PayPal stays hidden and the log says why.
5. **Cloudflare**: like `/stripe/webhook`, `/paypal/webhook` must not have Access, a challenge or Bot Fight Mode in
   front of it.

**While `PAYPAL_ENV=sandbox`, anyone with a PayPal sandbox account can get a skip with pretend money.** Test while the
queue is closed to the public, or on another copy of the site, and switch to `live` straight afterwards.

### Test it
Buy a Skip with a sandbox *personal* account: you should land back on your submission page showing the payment received.
Reject the song and press **Refund**; the refund should show in the sandbox business account. Then press *Cancel* on
PayPal's page for another song: it must stay unpaid and take no slot. Repeat once with a real, small live payment.

## Venmo (through PayPal)
Venmo uses the PayPal keys and webhook above, and the money arrives in the same PayPal balance. Set PayPal up first. It
needs a US PayPal Business account and `CURRENCY=usd`, and only customers in the US with the Venmo app can use it.

1. In `.env`: `PAYPAL_VENMO=1`
2. Recreate the app (see below). If the PayPal keys are missing or the currency isn't USD, Venmo stays hidden and the
   log says why.
3. Buy one Skip with Venmo, check it shows as paid, then refund it.

PayPal only supports Venmo through its own button, so choosing Venmo opens a short payment page on this site,
`/s/<private link>/venmo`, with the button on it. That page loads PayPal's script; it is the only page on the site that
loads a script from elsewhere. The song is marked paid only after the server has checked the payment with PayPal.

PayPal decides whether to show the button: Safari on an iPhone, Chrome on Android, or a major browser on a computer
(which shows a QR code to scan). Where it can't be shown, such as inside another app, the page says so and offers
**Pay with PayPal instead**. Someone who leaves without paying can come back through their private link.

## PayPal only, without Stripe
Set `PAYMENT_MODE=paypal` (with the two PayPal keys) and recreate the app. Card and Cash App disappear (Venmo stays, if it is on) from the submit
form and every skip is paid through PayPal. Buyers without a PayPal account may still be able to pay by card on
PayPal's own page; that depends on your PayPal account settings and the buyer's country.

**Leave the Stripe keys in `.env`** after switching: the Refund button needs them for songs paid through Stripe
earlier, and someone who was paying at that moment still gets marked as paid. Remove them once nothing paid through
Stripe is left to refund; after that, refund in the Stripe dashboard. The app will not start in this mode without the
PayPal keys. To go back, set `PAYMENT_MODE=stripe`.

## Recreating the app
A plain restart does not re-read `.env`:
```
docker compose -f docker-compose.yml -f docker-compose.tunnel.yml up -d app
```

## How a PayPal payment is checked
The app makes the order for the exact price. When the submitter comes back, or the webhook arrives, it takes the
payment and then asks PayPal for the order it stored. The song is marked paid only if the payment is **completed** and
its amount, currency and song number match. A song that was refused or removed before the payment finished is not
charged. Payments PayPal holds for review stay "not completed yet" until PayPal releases them.

## If a PayPal payment stays "not completed yet"
Look for `PayPal payment for submission` in `docker compose logs app`. Opening the submitter's private link with
`/paypal` added to the end checks again, and so does resending the webhook from PayPal's developer site.
