"""Venmo, through PayPal. PayPal is played by the same fake server as in test_paypal."""
import json
import re

import pytest

from test_paypal import app_up, client, hook, last, pp, send  # noqa: F401  (fixtures; sets the environment first)

from app import config, db as d, export, main, payments, paypal


@pytest.fixture
def vm(pp, monkeypatch):
    monkeypatch.setattr(config, "PAYPAL_VENMO", True)
    return pp


def orders(pp): return [k for m, p, k in pp.calls if p == "/v2/checkout/orders"]


def test_off_by_default_and_needs_paypal_and_dollars(pp, monkeypatch):
    assert "venmo" not in payments.methods() and 'value="venmo"' not in client().get("/").text
    monkeypatch.setattr(config, "PAYPAL_VENMO", True)
    assert list(payments.methods()) == ["card", "cashapp", "paypal", "venmo"]
    monkeypatch.setattr(config, "CURRENCY", "eur")
    assert "venmo" not in payments.methods() and any("Venmo is not offered" in w for w in paypal.startup_warnings())
    monkeypatch.setattr(config, "CURRENCY", "usd"); monkeypatch.setattr(config, "PAYPAL_CLIENT_SECRET", "")
    assert "venmo" not in payments.methods() and any("Venmo is not offered" in w for w in paypal.startup_warnings())


def test_whole_payment_and_refund(vm):
    c = client(); r = send(c, pay_with="venmo"); x = last()
    assert r.status_code == 303 and r.headers["location"] == f"http://localhost:8000/s/{x.edit_token}/venmo"
    made = orders(vm)[0]["json"]
    assert made["purchase_units"][0]["amount"] == {"currency_code": "USD", "value": "7.00"}
    assert list(made["payment_source"]) == ["venmo"] and made["payment_source"]["venmo"]["experience_context"]["shipping_preference"] == "NO_SHIPPING"
    assert "ann@example.com" not in json.dumps(made) and x.edit_token not in json.dumps(made)
    page = c.get(f"/s/{x.edit_token}/venmo"); assert page.status_code == 200 and 'data-order="ORDER1"' in page.text
    assert "Finish paying with Venmo" in c.get(f"/s/{x.edit_token}").text
    c.get(f"/s/{x.edit_token}/paypal"); assert last().payment_status == "pending" and not vm.captures()   # not approved yet
    vm.approve("ORDER1"); c.get(f"/s/{x.edit_token}/paypal")
    x = last(); assert (x.payment_status, x.payment_method, x.paypal_capture_id) == ("paid", "venmo", "CAPORDER1")
    status = c.get(f"/s/{x.edit_token}").text; assert "Payment received" in status and "Finish paying" not in status
    assert c.get(f"/s/{x.edit_token}/venmo", follow_redirects=False).status_code == 303                   # nothing left to pay
    payments.refund(x); assert vm.refunds == [("/v2/payments/captures/CAPORDER1/refund", "refund-CAPORDER1")]


def test_webhook_finishes_it_when_the_tab_was_closed(vm):
    send(client(), pay_with="venmo"); vm.approve("ORDER1")
    assert hook(None, "ORDER1").status_code == 200 and last().payment_status == "paid"


@pytest.mark.parametrize("tamper", [{"amount": {"currency_code": "USD", "value": "0.01"}}, {"custom_id": "999999"}])
def test_wrong_amount_or_song_is_not_paid(vm, tamper):
    send(client(), pay_with="venmo"); vm.approve("ORDER1"); vm.tamper = tamper
    hook(None, "ORDER1"); assert last().payment_status == "pending"


def test_declined_comes_back_to_the_venmo_page(vm):
    c = client(); send(c, pay_with="venmo"); x = last(); vm.approve("ORDER1"); vm.decline = True
    r = c.get(f"/s/{x.edit_token}/paypal", follow_redirects=False)
    assert r.headers["location"] == f"/s/{x.edit_token}/venmo?declined=1"
    assert "nothing was charged" in c.get(r.headers["location"]).text and last().payment_status == "pending"


def test_only_the_venmo_page_lets_paypals_script_in(vm):
    c = client(); send(c, pay_with="venmo"); x = last()
    r = c.get(f"/s/{x.edit_token}/venmo"); csp = r.headers["content-security-policy"]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert r.text.count(f'nonce="{nonce}"') == 2 and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert nonce not in c.get(f"/s/{x.edit_token}/venmo").text                                            # new every time
    assert r.headers["referrer-policy"] == "strict-origin" and r.headers["cache-control"] == "no-store"
    assert "csecret" not in r.text and "enable-funding=venmo" in r.text and "buyer-country" not in r.text
    for path in ("/", "/queue", f"/s/{x.edit_token}", "/privacy"):
        p = c.get(path)
        assert "script-src 'self';" in p.headers["content-security-policy"] and "paypal.com/sdk" not in p.text


def test_paying_with_paypal_instead(vm):
    c = client(); send(c, pay_with="venmo"); x = last(); url = f"/s/{x.edit_token}/venmo/switch"
    r = c.post(url, follow_redirects=False)
    assert r.headers["location"] == "https://www.paypal.com/checkoutnow?token=ORDER2"
    x = last(); assert (x.payment_method, x.paypal_order_id) == ("paypal", "ORDER2")
    a, b = orders(vm); assert a["headers"]["PayPal-Request-Id"] != b["headers"]["PayPal-Request-Id"]
    vm.approve("ORDER1"); hook(None, "ORDER1"); assert not vm.captures() and last().payment_status == "pending"   # the old order is dead
    assert c.post(url, follow_redirects=False).headers["location"] == f"/s/{x.edit_token}" and len(orders(vm)) == 2


def test_switching_after_approving_in_venmo_uses_that_payment(vm):
    c = client(); send(c, pay_with="venmo"); x = last(); vm.approve("ORDER1")
    c.post(f"/s/{x.edit_token}/venmo/switch", follow_redirects=False)
    x = last(); assert (x.payment_status, x.payment_method) == ("paid", "venmo") and len(orders(vm)) == 1


def test_switch_when_paypal_is_down_keeps_the_venmo_order(vm):
    c = client(); send(c, pay_with="venmo"); x = last(); vm.down = True
    r = c.post(f"/s/{x.edit_token}/venmo/switch", follow_redirects=False)
    assert r.headers["location"] == f"/s/{x.edit_token}/venmo"
    x = last(); assert (x.payment_method, x.paypal_order_id) == ("venmo", "ORDER1")


def test_refused_song_cannot_be_paid(vm):
    c = client(); send(c, pay_with="venmo"); x = last(); vm.approve("ORDER1")
    s = d.SessionLocal(); s.get(d.Submission, x.id).status = "rejected"; s.commit(); s.close()
    assert c.get(f"/s/{x.edit_token}/venmo", follow_redirects=False).headers["location"] == f"/s/{x.edit_token}"
    c.post(f"/s/{x.edit_token}/venmo/switch"); hook(None, "ORDER1")
    assert not vm.captures() and last().payment_method == "venmo"


def test_no_venmo_page_for_other_payments_or_strangers(vm):
    c = client(); send(c); x = last()
    assert c.get(f"/s/{x.edit_token}/venmo", follow_redirects=False).headers["location"] == f"/s/{x.edit_token}"
    assert c.get("/s/" + "z" * 43 + "/venmo").status_code == 404


def test_words(vm, monkeypatch):
    c = client(); assert "Stripe, PayPal or Venmo to pay" in c.get("/").text and "Venmo payment page" in c.get("/privacy").text
    monkeypatch.setattr(config, "PAYMENT_MODE", "paypal")
    t = c.get("/").text; assert "PayPal or Venmo to pay" in t and "Stripe" not in t
    assert re.search(r'value="paypal" checked', t)                       # something is always chosen
    monkeypatch.setattr(config, "PAYPAL_VENMO", False); assert "Venmo" not in c.get("/").text + c.get("/privacy").text


def test_sandbox_script_shows_venmo_to_testers(vm, monkeypatch):
    monkeypatch.setattr(config, "PAYPAL_ENV", "sandbox")
    assert "buyer-country=US" in paypal.venmo_script()
