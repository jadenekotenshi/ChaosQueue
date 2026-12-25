"""PayPal payments (Orders v2, redirect flow). Used next to Stripe when PAYPAL_CLIENT_ID and _SECRET are set,
or instead of it with PAYMENT_MODE=paypal.

1. `create_order` makes an order for the exact price and gives the PayPal page to send the submitter to.
2. The submitter approves it there. No money has moved yet.
3. `settle` takes the payment (a "capture") and says whether it is really paid. It runs when the submitter comes back,
   and again from PayPal's webhook, which covers people who close the tab first.

A webhook is only ever a hint to go and look: nothing in it is believed. `settle` asks PayPal's own API, with our
credentials, about the order id we stored, and checks the amount, currency and song before saying "paid". So a forged
webhook can do nothing except cause a lookup.

Venmo is the same order, capture and refund. Only step 2 differs: PayPal supports Venmo only through its own button
script, so the submitter approves on our page /s/<token>/venmo, which loads that script (see `venmo_policy`).

Captures and refunds carry a fixed request id, so repeating one is safe.
"""
import logging
import re
import threading
import time
from urllib.parse import quote, urlencode, urlparse

import httpx

from . import config

log = logging.getLogger("chaosqueue")
TIMEOUT = 20.0
ORDER_ID = re.compile(r"[A-Za-z0-9-]{5,64}")
_token: dict = {}
_lock = threading.Lock()


class PayPalError(RuntimeError):
    """The message is safe to log and to show to staff: never a credential or anything about the payer."""
    def __init__(self, what: str, issue: str = "", status: int = 0):
        super().__init__(f"{what} ({issue or status or 'no answer'})")
        self.issue, self.status = issue, status


def enabled() -> bool:
    return config.PAYMENT_MODE in ("stripe", "paypal") and bool(config.PAYPAL_CLIENT_ID and config.PAYPAL_CLIENT_SECRET)


def sandbox() -> bool:
    return config.PAYPAL_ENV != "live"


def api_base() -> str:
    return "https://api-m.sandbox.paypal.com" if sandbox() else "https://api-m.paypal.com"


def site() -> str:
    """Where the submitter approves the payment (also named in the page's form-action policy)."""
    return "https://www.sandbox.paypal.com" if sandbox() else "https://www.paypal.com"


def venmo_enabled() -> bool:
    return enabled() and config.PAYPAL_VENMO and config.CURRENCY.lower() == "usd"


def venmo_script() -> str:
    """PayPal's button script, for the Venmo page only."""
    q = {"client-id": config.PAYPAL_CLIENT_ID, "currency": config.CURRENCY.upper(), "intent": "capture", "commit": "true",
         "components": "buttons", "enable-funding": "venmo"}
    if sandbox():
        q["buyer-country"] = "US"                   # only allowed in the sandbox: shows Venmo to testers anywhere
    return "https://www.paypal.com/sdk/js?" + urlencode(q)


def venmo_policy(nonce: str) -> str:
    """Content-Security-Policy for the Venmo page: PayPal's published list, with a nonce instead of 'unsafe-inline'.
    Every other page keeps the strict policy, which allows no outside script at all."""
    pp = "https://*.paypal.com https://*.paypalobjects.com https://*.venmo.com"
    return (f"default-src 'none'; script-src 'self' 'nonce-{nonce}' {pp}; style-src 'self' 'nonce-{nonce}' {pp}; "
            f"img-src 'self' data: {pp}; connect-src 'self' {pp}; frame-src {pp}; child-src {pp}; "
            f"form-action 'self' {site()}; base-uri 'none'; frame-ancestors 'none'")


def startup_warnings() -> list[str]:
    """A half-finished set-up hides PayPal; it must never stop the show from starting."""
    out = []
    if bool(config.PAYPAL_CLIENT_ID) != bool(config.PAYPAL_CLIENT_SECRET):
        out.append("PayPal is not offered: PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET must both be set.")
    if config.PAYPAL_VENMO and not venmo_enabled():
        out.append("Venmo is not offered: it needs the PayPal keys and CURRENCY=usd.")
    if enabled() and sandbox():
        out.append("*** PayPal is in SANDBOX mode: skips can be bought with pretend money. Set PAYPAL_ENV=live before real use. ***")
    return out


def _send(method: str, path: str, what: str, **kw) -> dict:
    try:
        r = httpx.request(method, api_base() + path, timeout=TIMEOUT, follow_redirects=False, **kw)
    except httpx.HTTPError as e:
        raise PayPalError(what, type(e).__name__)
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if r.status_code >= 300:
        details = body.get("details") or [{}]
        issue = (details[0].get("issue") if isinstance(details[0], dict) else "") or body.get("name") or body.get("error") or ""
        raise PayPalError(what, re.sub(r"[^A-Za-z0-9_]", "", str(issue))[:60], r.status_code)
    return body


def _access_token() -> str:
    who = (config.PAYPAL_CLIENT_ID, config.PAYPAL_CLIENT_SECRET, api_base())
    with _lock:
        if _token.get("who") == who and _token.get("until", 0) > time.monotonic():
            return _token["value"]
        body = _send("POST", "/v1/oauth2/token", "PayPal sign-in failed", data={"grant_type": "client_credentials"},
                     auth=(config.PAYPAL_CLIENT_ID, config.PAYPAL_CLIENT_SECRET))
        value = str(body.get("access_token") or "")
        if not value:
            raise PayPalError("PayPal sign-in failed", "no_token")
        _token.update(who=who, value=value, until=time.monotonic() + max(0, int(body.get("expires_in") or 0) - 120))
        return value


def _call(method: str, path: str, what: str, body: dict | None = None, request_id: str = "") -> dict:
    for attempt in (1, 2):
        headers = {"Authorization": f"Bearer {_access_token()}"}
        if request_id:
            headers["PayPal-Request-Id"] = request_id
        if method == "POST":
            headers["Prefer"] = "return=representation"
        try:
            return _send(method, path, what, headers=headers, **({"json": body or {}} if method == "POST" else {}))
        except PayPalError as e:
            if e.status != 401 or attempt == 2:
                raise
            _token.clear()                                  # the token was withdrawn early: get a new one, once
    raise AssertionError("unreachable")


def amount(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def approval_url(order_id: str) -> str:
    return f"{site()}/checkoutnow?token={quote(order_id, safe='')}"


def create_order(sub) -> str:
    """Make the order, remember its id on the submission and return the page to send the submitter to:
    PayPal's, or our own Venmo page."""
    venmo = sub.payment_method == "venmo"
    here = f"{config.BASE_URL}/s/{sub.edit_token}"
    order = _call("POST", "/v2/checkout/orders", "PayPal could not start the payment", {
        "intent": "CAPTURE",
        "purchase_units": [{
            "custom_id": str(sub.id),
            "description": f"{config.SHOW_NAME}: {sub.tier_label} for \"{sub.title or 'your song'}\""[:127],
            "amount": {"currency_code": config.CURRENCY.upper(), "value": amount(sub.price_cents)},
        }],
        "payment_source": {"venmo": {"experience_context": {
            "brand_name": config.SHOW_NAME[:127], "user_action": "PAY_NOW", "shipping_preference": "NO_SHIPPING"}}} if venmo else {"paypal": {"experience_context": {
            "brand_name": config.SHOW_NAME[:127], "user_action": "PAY_NOW", "shipping_preference": "NO_SHIPPING",
            "payment_method_preference": "IMMEDIATE_PAYMENT_REQUIRED",      # no eChecks that clear days later
            "return_url": f"{here}/paypal", "cancel_url": here}}},
    }, request_id=f"{'venmo' if venmo else 'order'}-{sub.edit_token}")
    oid = str(order.get("id") or "")
    if not ORDER_ID.fullmatch(oid):
        raise PayPalError("PayPal could not start the payment", "no_order_id")
    sub.paypal_order_id = oid
    if venmo:
        return f"{here}/venmo"
    link = next((str(x.get("href")) for x in order.get("links") or [] if x.get("rel") in ("payer-action", "approve")), "")
    p = urlparse(link)
    return link if f"{p.scheme}://{p.netloc}" == site() else approval_url(oid)


def _paid_capture(order: dict, sub) -> str:
    """The id of a finished payment on this order for exactly this song, price and currency; otherwise ""."""
    for unit in order.get("purchase_units") or []:
        for cap in (unit.get("payments") or {}).get("captures") or []:
            if cap.get("status") != "COMPLETED":
                continue
            got = cap.get("amount") or {}
            song = str(cap.get("custom_id") or unit.get("custom_id") or "")
            if (order.get("id") == sub.paypal_order_id and song == str(sub.id)
                    and got.get("value") == amount(sub.price_cents)
                    and got.get("currency_code") == config.CURRENCY.upper()):
                return str(cap.get("id") or "")
            log.error("PayPal payment for submission #%s does not match its price or song; not marked paid", sub.id)
    return ""


def settle(sub) -> tuple[str, str]:
    """Take the payment if it was approved, and report ("paid", capture id), ("declined", ""), or ("waiting", "").
    Raises PayPalError when PayPal can't be reached; trying again later is safe."""
    if not ORDER_ID.fullmatch(sub.paypal_order_id or ""):
        return "waiting", ""
    path = f"/v2/checkout/orders/{sub.paypal_order_id}"
    order = _call("GET", path, "PayPal could not look up the payment")
    declined = False
    # A song that was refused or removed before the payment finished is not charged for.
    if order.get("status") == "APPROVED" and sub.status not in ("rejected", "removed") and not sub.erased_at:
        try:
            _call("POST", f"{path}/capture", "PayPal could not take the payment", request_id=f"capture-{sub.paypal_order_id}")
        except PayPalError as e:
            if not e.status or e.status >= 500:
                raise
            declined = e.issue == "INSTRUMENT_DECLINED"
            log.info("PayPal capture for submission #%s: %s", sub.id, e)
        order = _call("GET", path, "PayPal could not look up the payment")     # what really happened
    capture = _paid_capture(order, sub)
    if capture:
        return "paid", capture
    return ("declined" if declined else "waiting"), ""


def refund(sub) -> None:
    if not ORDER_ID.fullmatch(sub.paypal_capture_id or ""):
        raise PayPalError("No PayPal payment is recorded for this submission", "no_capture")
    r = _call("POST", f"/v2/payments/captures/{sub.paypal_capture_id}/refund", "PayPal refused the refund",
              request_id=f"refund-{sub.paypal_capture_id}")
    if r.get("status") not in ("COMPLETED", "PENDING"):       # pending = accepted, still on its way to the buyer
        raise PayPalError("PayPal did not complete the refund", str(r.get("status") or "unknown")[:40])


def webhook_order_id(event: dict) -> str:
    """Which order a webhook is about ("" = not something we handle)."""
    res = event.get("resource")
    if not isinstance(res, dict):
        return ""
    kind = str(event.get("event_type") or "")
    if kind == "CHECKOUT.ORDER.APPROVED":
        oid = res.get("id")
    elif kind == "PAYMENT.CAPTURE.COMPLETED":
        related = (res.get("supplementary_data") or {}).get("related_ids") or {}
        oid = related.get("order_id")
    else:
        return ""
    oid = str(oid or "")
    return oid if ORDER_ID.fullmatch(oid) else ""
