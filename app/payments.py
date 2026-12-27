"""Payments. Stripe Checkout (cards, Cash App) and PayPal (also Venmo) in production, a fake pay page in "mock" mode."""
import stripe

from . import config, paypal
from .db import Submission


def configure() -> None:
    if config.PAYMENT_MODE == "stripe":
        if not config.STRIPE_SECRET_KEY:
            raise RuntimeError("PAYMENT_MODE=stripe requires STRIPE_SECRET_KEY")
    if config.PAYMENT_MODE == "paypal" and not paypal.enabled():
        raise RuntimeError("PAYMENT_MODE=paypal requires PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET")
    if config.PAYMENT_MODE in ("stripe", "paypal"):       # PayPal only: still needed to refund earlier Stripe payments
        stripe.api_key = config.STRIPE_SECRET_KEY or None


METHOD_LABELS = {"card": "Card", "cashapp": "Cash App", "paypal": "PayPal", "venmo": "Venmo"}
VIA_PAYPAL = ("paypal", "venmo")


def methods() -> dict[str, str]:
    """The ways to pay on offer right now, in the order shown. Empty when there is nothing to choose (mock or off)."""
    if config.PAYMENT_MODE not in ("stripe", "paypal"):
        return {}
    cards = config.PAYMENT_MODE == "stripe"
    on = {"card": cards, "cashapp": cards and config.STRIPE_CASHAPP and config.CURRENCY.lower() == "usd", "paypal": paypal.enabled(),
          "venmo": paypal.venmo_enabled()}
    return {k: v for k, v in METHOD_LABELS.items() if on[k]}


def places() -> str:
    """Where the money is, for staff pages."""
    if config.PAYMENT_MODE == "paypal":
        return "PayPal, and in Stripe for earlier payments" if config.STRIPE_SECRET_KEY else "PayPal"
    return "Stripe and PayPal" if paypal.enabled() else "Stripe"


def check_method(chosen: str) -> str:
    """The way to pay to use; raises ValueError with a message for the submitter."""
    on = methods()
    if not on:
        return ""
    if not chosen:
        return next(iter(on))
    if chosen not in on:
        raise ValueError("Please choose how to pay.")
    return chosen


def checkout_sites() -> list[str]:
    """Every address the submit form may be redirected to (for the page's form-action policy)."""
    return ((["https://checkout.stripe.com"] if config.PAYMENT_MODE == "stripe" else [])
            + ([paypal.site()] if paypal.enabled() else []))


def stripe_webhook_on() -> bool:
    """Also in PayPal-only mode while the Stripe keys are still there: someone may have been paying as it was switched."""
    return config.PAYMENT_MODE == "stripe" or (config.PAYMENT_MODE == "paypal" and bool(config.STRIPE_WEBHOOK_SECRET))


def start_checkout(sub: Submission) -> str:
    """Return a URL to send the submitter to for payment, by sub.payment_method. Records the session or order id."""
    if sub.payment_method in VIA_PAYPAL:
        return paypal.create_order(sub)
    if config.PAYMENT_MODE == "mock":
        sub.stripe_session_id = f"mock_{sub.id}"
        return f"{config.BASE_URL}/mock-pay/{sub.id}"

    session = stripe.checkout.Session.create(
        mode="payment",
        # cards: leave the list to the methods switched on in Stripe's settings
        **({"payment_method_types": ["cashapp"]} if sub.payment_method == "cashapp" else {}),
        line_items=[
            {
                "quantity": 1,
                "price_data": {
                    "currency": config.CURRENCY,
                    "unit_amount": sub.price_cents,
                    "product_data": {
                        "name": f"{config.SHOW_NAME}: {sub.tier_label} for \"{sub.title or 'your song'}\""
                    },
                },
            }
        ],
        customer_email=sub.submitter_email or None,
        client_reference_id=str(sub.id),
        metadata={"submission_id": str(sub.id)},
        success_url=f"{config.BASE_URL}/s/{sub.edit_token}?paid=1",
        cancel_url=f"{config.BASE_URL}/s/{sub.edit_token}",
    )
    sub.stripe_session_id = session.id
    return session.url


def cancel_checkout(sub: Submission) -> str:
    """Close an unpaid Stripe payment page, so it can't be paid later. Returns closed | paid (the money did arrive) |
    unknown (Stripe didn't answer, or is still working on it). PayPal and Venmo need nothing: money only moves there
    when we ask for it, and we only ask while the song is waiting for payment."""
    if not sub.stripe_session_id.startswith("cs_") or not stripe.api_key:
        return "closed"
    try:
        stripe.checkout.Session.expire(sub.stripe_session_id)
        return "closed"
    except Exception:            # noqa: BLE001  (already expired, already paid, or Stripe is unreachable: ask which)
        try:
            now = stripe.checkout.Session.retrieve(sub.stripe_session_id)
        except Exception:        # noqa: BLE001
            return "unknown"
        return "closed" if now.status == "expired" else "paid" if now.payment_status == "paid" else "unknown"


def parse_webhook(payload: bytes, sig_header: str) -> dict:
    """Verify Stripe's signature (and timestamp, against replays), then return the event as a plain dict.

    Newer stripe-python event objects are not dicts (no .get), so the handler works on the verified JSON itself.
    """
    import json
    stripe.Webhook.construct_event(payload, sig_header, config.STRIPE_WEBHOOK_SECRET)   # raises if not genuine
    return json.loads(payload)


def refund(sub: Submission) -> None:
    if sub.payment_method in VIA_PAYPAL:
        return paypal.refund(sub)
    if config.PAYMENT_MODE == "mock":
        return
    if not sub.stripe_payment_intent:
        raise RuntimeError("No payment intent recorded for this submission")
    if not config.STRIPE_SECRET_KEY:
        raise RuntimeError("This was paid through Stripe, and the Stripe key is no longer set. Refund it in the Stripe dashboard.")
    stripe.Refund.create(payment_intent=sub.stripe_payment_intent)
