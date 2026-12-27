"""Approving a skip whose payment never arrived, as a free song."""
import os, tempfile
os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery",
                  PAYMENT_MODE="mock", BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)
from types import SimpleNamespace as NS
import pytest
from app import main, payments
from test_admin_edit import get
from test_linkfetch import H, _song_with, c          # noqa: F401

WAIT = dict(tier="super", price_cents=1500, payment_status="pending", stripe_session_id="cs_live_1", payment_method="card")
Session = payments.stripe.checkout.Session


def go(c, sid, **data):
    return c.post(f"/admin/{sid}/approve-free", data=data, headers=H, follow_redirects=False).headers["location"]


def stripe(monkeypatch, expire=None, status="expired", paid="unpaid"):
    seen = []
    def ex(i):
        seen.append(i)
        if expire: raise expire
    monkeypatch.setattr(payments.stripe, "api_key", "sk_test_x")
    monkeypatch.setattr(Session, "expire", staticmethod(ex))
    monkeypatch.setattr(Session, "retrieve", staticmethod(lambda i: NS(status=status, payment_status=paid)))
    return seen


def test_unpaid_skip_becomes_a_free_song_that_can_be_moved(c, monkeypatch):
    seen = stripe(monkeypatch)
    sid, _ = _song_with("pending", **WAIT)
    assert f"/admin/{sid}/approve-free" in c.get("/admin").text
    assert c.post(f"/admin/{sid}/approve", headers=H).status_code == 409          # the normal button still insists on payment
    assert "ok=" in go(c, sid, warn="1", warning_note="strobe")
    x = get(sid)
    assert (x.tier, x.price_cents, x.payment_status, x.warning, x.warning_note) == ("free", 0, "none", 1, "strobe")
    assert x.status == "approved" and seen == ["cs_live_1"]
    assert "ok=" in c.post(f"/admin/{sid}/promote", data={"back_to": "/admin"}, headers=H, follow_redirects=False).headers["location"]
    assert get(sid).tier in ("skip", "super")
    a = c.get("/admin/audit").text
    assert "Approved an unpaid skip as a free song" in a and "15.00 never received" in a


@pytest.mark.parametrize("status,paid,result", [("expired", "unpaid", "free"), ("complete", "paid", "super"), ("complete", "unpaid", "warn")])
def test_what_stripe_says_about_the_old_checkout(c, monkeypatch, status, paid, result):
    stripe(monkeypatch, RuntimeError("no"), status, paid)
    sid, _ = _song_with("pending", **WAIT)
    where = go(c, sid)
    x = get(sid)
    if result == "super":                       # the money did arrive: nothing changes, so the webhook can record it
        assert "error=" in where and (x.status, x.tier, x.price_cents, x.payment_status) == ("pending", "super", 1500, "pending")
    else:
        assert "ok=" in where and (x.status, x.tier) == ("approved", "free") and ("late" in where) == (result == "warn")


def test_late_payments_do_not_change_it_and_are_logged(c, monkeypatch, caplog):
    stripe(monkeypatch)
    sid, _ = _song_with("pending", **WAIT)
    go(c, sid)
    monkeypatch.setattr(payments, "stripe_webhook_on", lambda: True)
    monkeypatch.setattr(payments, "parse_webhook", lambda p, s: {"type": "checkout.session.completed", "data": {"object": {
        "id": "cs_live_1", "payment_status": "paid", "amount_total": 1500, "currency": "usd", "metadata": {"submission_id": str(sid)}}}})
    assert c.post("/stripe/webhook", content=b"{}").status_code == 200
    assert get(sid).payment_status == "none" and "refund it in the Stripe dashboard" in caplog.text


def test_paypal_and_venmo_can_no_longer_be_charged(c, monkeypatch):
    monkeypatch.setattr(main.paypal, "settle", lambda s: pytest.fail("must not take the money"))
    monkeypatch.setattr(main.paypal, "enabled", lambda: True)
    monkeypatch.setattr(main.paypal, "webhook_order_id", lambda e: "O1")
    sid, tok = _song_with("pending", **{**WAIT, "stripe_session_id": "", "payment_method": "paypal", "paypal_order_id": "O1"})
    assert "ok=" in go(c, sid)
    assert c.post("/paypal/webhook", json={}).status_code == 200
    c.get(f"/s/{tok}/paypal", follow_redirects=False)
    assert get(sid).payment_status == "none"


@pytest.mark.parametrize("fields", [dict(tier="skip", price_cents=700, payment_status="paid"), dict(tier="free")])
def test_only_for_songs_waiting_for_payment(c, fields):
    sid, _ = _song_with("pending", **fields)
    assert "approve-free" not in c.get("/admin").text
    assert "error=" in go(c, sid) and get(sid).status == "pending"


def test_needs_a_moderator(c):
    sid, _ = _song_with("pending", **WAIT)
    c.post("/logout", headers=H)
    c.post(f"/admin/{sid}/approve-free", headers=H, follow_redirects=False)
    assert get(sid).status == "pending"
