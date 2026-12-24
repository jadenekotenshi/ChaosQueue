"""Payments. Stripe Checkout (cards, Cash App) and PayPal in production, a fake pay page in "mock" mode."""
import stripe

from . import config, paypal
from .db import Submission


def configure() -> None:
    if config.PAYMENT_MODE == "stripe":
        if not config.STRIPE_SECRET_KEY:
            raise RuntimeError("PAYMENT_MODE=stripe requires STRIPE_SECRET_KEY")
        stripe.api_key = config.STRIPE_SECRET_KEY


METHOD_LABELS = {"card": "Card", "cashapp": "Cash App", "paypal": "PayPal"}


def methods() -> dict[str, str]:
    """The ways to pay on offer right now, in the order shown. Empty when there is nothing to choose (mock or off)."""
    if config.PAYMENT_MODE != "stripe":
        return {}
    on = {"card": True, "cashapp": config.STRIPE_CASHAPP and config.CURRENCY.lower() == "usd", "paypal": paypal.enabled()}
    return {k: v for k, v in METHOD_LABELS.items() if on[k]}


def places() -> str:
    """Where the money is, for staff pages."""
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
    if config.PAYMENT_MODE != "stripe":
        return []
    return ["https://checkout.stripe.com"] + ([paypal.site()] if paypal.enabled() else [])


def start_checkout(sub: Submission) -> str:
    """Return a URL to send the submitter to for payment, by sub.payment_method. Records the session or order id."""
    if sub.payment_method == "paypal":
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


def parse_webhook(payload: bytes, sig_header: str) -> dict:
    """Verify Stripe's signature (and timestamp, against replays), then return the event as a plain dict.

    Newer stripe-python event objects are not dicts (no .get), so the handler works on the verified JSON itself.
    """
    import json
    stripe.Webhook.construct_event(payload, sig_header, config.STRIPE_WEBHOOK_SECRET)   # raises if not genuine
    return json.loads(payload)


def refund(sub: Submission) -> None:
    if sub.payment_method == "paypal":
        return paypal.refund(sub)
    if config.PAYMENT_MODE == "mock":
        return
    if not sub.stripe_payment_intent:
        raise RuntimeError("No payment intent recorded for this submission")
    stripe.Refund.create(payment_intent=sub.stripe_payment_intent)
