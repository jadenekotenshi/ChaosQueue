"""Payments. Stripe Checkout in production, a fake pay page in "mock" mode."""
import stripe

from . import config
from .db import Submission


def configure() -> None:
    if config.PAYMENT_MODE == "stripe":
        if not config.STRIPE_SECRET_KEY:
            raise RuntimeError("PAYMENT_MODE=stripe requires STRIPE_SECRET_KEY")
        stripe.api_key = config.STRIPE_SECRET_KEY


def start_checkout(sub: Submission) -> str:
    """Return a URL to send the submitter to for payment. Sets stripe_session_id."""
    if config.PAYMENT_MODE == "mock":
        sub.stripe_session_id = f"mock_{sub.id}"
        return f"{config.BASE_URL}/mock-pay/{sub.id}"

    session = stripe.checkout.Session.create(
        mode="payment",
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
    if config.PAYMENT_MODE == "mock":
        return
    if not sub.stripe_payment_intent:
        raise RuntimeError("No payment intent recorded for this submission")
    stripe.Refund.create(payment_intent=sub.stripe_payment_intent)
