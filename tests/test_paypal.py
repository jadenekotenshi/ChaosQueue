"""PayPal and Cash App next to Stripe. PayPal is played by a fake server; nothing here uses the network."""
import json
import os
import tempfile

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="correct horse battery", PAYMENT_MODE="mock",
                  BASE_URL="http://localhost:8000", SECRET_KEY="x" * 40)

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

from app import config, db as d, export, logmask, main, payments, paypal

H = {"Origin": "http://localhost:8000"}


class FakePayPal:
    def __init__(self):
        self.orders, self.calls, self.refunds = {}, [], []
        self.down = self.decline = self.hold = self.expire_token = False
        self.tamper = {}

    def __call__(self, method, url, **kw):
        path = url.split("paypal.com", 1)[1]
        self.calls.append((method, path, kw))
        if self.down:
            raise httpx.ConnectError("down")
        def r(code, body): return httpx.Response(code, json=body, request=httpx.Request(method, url))
        if path == "/v1/oauth2/token":
            assert kw["auth"] == ("cid", "csecret")
            return r(200, {"access_token": "tok", "expires_in": 3600})
        assert kw["headers"]["Authorization"] == "Bearer tok"
        if self.expire_token:
            self.expire_token = False
            return r(401, {"error": "invalid_token"})
        if path == "/v2/checkout/orders":
            oid = f"ORDER{len(self.orders) + 1}"
            self.orders[oid] = {"id": oid, "status": "PAYER_ACTION_REQUIRED", "purchase_units": kw["json"]["purchase_units"]}
            return r(200, {"id": oid, "links": [{"rel": "payer-action", "href": f"https://www.paypal.com/checkoutnow?token={oid}"}]})
        if path.endswith("/refund"):
            self.refunds.append((path, kw["headers"]["PayPal-Request-Id"]))
            return r(201, {"status": "COMPLETED"})
        o = self.orders[path.split("/")[4]]
        if path.endswith("/capture"):
            if self.decline:
                return r(422, {"name": "UNPROCESSABLE_ENTITY", "details": [{"issue": "INSTRUMENT_DECLINED"}]})
            u = o["purchase_units"][0]
            o["status"] = "COMPLETED"
            u["payments"] = {"captures": [{"id": "CAP" + o["id"], "status": "PENDING" if self.hold else "COMPLETED",
                                           "amount": dict(u["amount"]), "custom_id": u["custom_id"], **self.tamper}]}
        return r(200, o)

    def approve(self, oid): self.orders[oid]["status"] = "APPROVED"
    def captures(self): return [c for c in self.calls if c[1].endswith("/capture")]


@pytest.fixture(scope="module")
def app_up():
    with TestClient(main.app, base_url="http://localhost:8000") as c:
        yield c


@pytest.fixture
def pp(app_up, monkeypatch):
    fake = FakePayPal()
    monkeypatch.setattr(httpx, "request", fake)
    for k, v in dict(PAYMENT_MODE="stripe", STRIPE_SECRET_KEY="sk_test_x", STRIPE_WEBHOOK_SECRET="whsec_x", STRIPE_CASHAPP=True,
                     PAYPAL_CLIENT_ID="cid", PAYPAL_CLIENT_SECRET="csecret", PAYPAL_ENV="live", SUBMIT_MIN_INTERVAL_S=0).items():
        monkeypatch.setattr(config, k, v)
    paypal._token.clear(); main.submit_limiter.hits.clear(); main.burst_limiter.hits.clear()
    s = d.SessionLocal(); s.query(d.Submission).delete(); s.commit(); s.close()
    return fake


def client(): return TestClient(main.app, base_url="http://localhost:8000", headers=H)


def send(c, **kw):
    s = d.SessionLocal(); version = main._terms_ctx(s)["terms"].version; s.close()
    data = dict(name="Ann", email="ann@example.com", youtube_username="@ann", title="Song", source_type="link",
                url="https://www.youtube.com/watch?v=abc", tier="skip", pay_with="paypal", agree="yes", terms_version=version)
    data.update(kw)
    return c.post("/submit", data=data, follow_redirects=False)


def last():
    s = d.SessionLocal(); x = s.scalars(select(d.Submission).order_by(d.Submission.id.desc())).first(); s.close(); return x


def hook(_, oid, kind="CHECKOUT.ORDER.APPROVED", **kw):
    res = {"id": oid} if kind == "CHECKOUT.ORDER.APPROVED" else {"id": "CAPX", "supplementary_data": {"related_ids": {"order_id": oid}}}
    return TestClient(main.app, base_url="http://localhost:8000").post("/paypal/webhook", content=json.dumps({"event_type": kind, "resource": res}), **kw)


def test_whole_payment(pp):
    c = client(); r = send(c)
    assert r.status_code == 303 and r.headers["location"] == "https://www.paypal.com/checkoutnow?token=ORDER1"
    x = last()
    assert (x.payment_status, x.payment_method, x.paypal_order_id, x.stripe_session_id) == ("pending", "paypal", "ORDER1", "")
    made = next(k["json"] for m, p, k in pp.calls if p == "/v2/checkout/orders")
    assert made["purchase_units"][0]["amount"] == {"currency_code": "USD", "value": "7.00"}
    assert "ann@example.com" not in json.dumps(made) and "Ann" not in json.dumps(made)     # only the title goes to PayPal
    # coming back without approving takes nothing
    c.get(f"/s/{x.edit_token}/paypal"); assert last().payment_status == "pending" and not pp.captures()
    pp.approve("ORDER1")
    r = c.get(f"/s/{x.edit_token}/paypal?token=SOMEONE-ELSES&PayerID=P1", follow_redirects=False)
    assert r.headers["location"] == f"/s/{x.edit_token}?paid=1"
    x = last(); assert (x.payment_status, x.paypal_capture_id) == ("paid", "CAPORDER1")
    n = len(pp.calls); c.get(f"/s/{x.edit_token}/paypal"); assert len(pp.calls) == n         # already paid: nothing to ask
    assert "Payment received" in c.get(f"/s/{x.edit_token}").text


def test_webhook_finishes_it_when_the_tab_was_closed(pp):
    send(client()); pp.approve("ORDER1")
    assert hook(None, "ORDER1").status_code == 200 and last().payment_status == "paid"
    assert hook(None, "ORDER1").status_code == 200 and len(pp.captures()) == 1               # sent twice: harmless


def test_forged_or_odd_webhooks_do_nothing(pp):
    send(client())
    assert hook(None, "ORDER1").status_code == 200 and last().payment_status == "pending"    # PayPal says: not approved
    assert hook(None, "ORDER1", "PAYMENT.CAPTURE.COMPLETED").status_code == 200 and last().payment_status == "pending"
    n = len(pp.calls)
    assert hook(None, "UNKNOWN99").status_code == 200 and hook(None, "../../x").status_code == 200 and hook(None, "").status_code == 200
    assert hook(None, "ORDER1", "SOMETHING.ELSE").status_code == 200 and len(pp.calls) == n
    c = TestClient(main.app, base_url="http://localhost:8000")
    assert c.post("/paypal/webhook", content=b"nope").status_code == 400
    assert c.post("/paypal/webhook", content=b"[1]").status_code == 200
    assert c.post("/paypal/webhook", content=b"x" * 300_000).status_code == 413


@pytest.mark.parametrize("tamper", [{"amount": {"currency_code": "USD", "value": "0.01"}}, {"amount": {"currency_code": "MXN", "value": "7.00"}},
                                    {"custom_id": "999999"}])
def test_wrong_amount_currency_or_song_is_not_paid(pp, tamper):
    send(client()); pp.approve("ORDER1"); pp.tamper = tamper
    hook(None, "ORDER1"); assert last().payment_status == "pending"


def test_held_payment_waits_then_completes(pp):
    send(client()); pp.approve("ORDER1"); pp.hold = True
    hook(None, "ORDER1"); assert last().payment_status == "pending"
    pp.orders["ORDER1"]["purchase_units"][0]["payments"]["captures"][0]["status"] = "COMPLETED"
    hook(None, "ORDER1", "PAYMENT.CAPTURE.COMPLETED"); assert last().payment_status == "paid" and len(pp.captures()) == 1


def test_declined_goes_back_to_paypal(pp):
    c = client(); send(c); pp.approve("ORDER1"); pp.decline = True
    r = c.get(f"/s/{last().edit_token}/paypal", follow_redirects=False)
    assert r.headers["location"] == "https://www.paypal.com/checkoutnow?token=ORDER1" and last().payment_status == "pending"


def test_paypal_unreachable(pp):
    c = client(); send(c); pp.approve("ORDER1"); pp.down = True
    assert c.get(f"/s/{last().edit_token}/paypal", follow_redirects=False).status_code == 303 and last().payment_status == "pending"
    assert hook(None, "ORDER1").status_code == 503                                          # so PayPal sends it again
    pp.down = False; assert hook(None, "ORDER1").status_code == 200 and last().payment_status == "paid"
    before = last().id; pp.down = True; paypal._token.clear()
    r = send(client(), title="Another"); assert r.status_code == 502 and "PayPal payment is unavailable" in r.text and "another way to pay" in r.text
    assert last().id == before


def test_expired_token_is_renewed_once(pp):
    send(client()); pp.approve("ORDER1"); pp.expire_token = True
    assert hook(None, "ORDER1").status_code == 200 and last().payment_status == "paid"


def test_refused_song_is_not_charged(pp):
    send(client()); pp.approve("ORDER1")
    s = d.SessionLocal(); s.get(d.Submission, last().id).status = "rejected"; s.commit(); s.close()
    hook(None, "ORDER1"); assert last().payment_status == "pending" and not pp.captures()


def test_refund_goes_to_paypal(pp, monkeypatch):
    monkeypatch.setattr(payments.stripe.Refund, "create", lambda **kw: pytest.fail("must not go to Stripe"))
    send(client()); pp.approve("ORDER1"); hook(None, "ORDER1"); x = last()
    payments.refund(x); payments.refund(x)
    assert pp.refunds == [("/v2/payments/captures/CAPORDER1/refund", "refund-CAPORDER1")] * 2    # same request id: refunded once
    x.paypal_capture_id = ""
    with pytest.raises(paypal.PayPalError): payments.refund(x)


def test_cash_app_and_card_use_stripe(pp, monkeypatch):
    seen = []
    class Fake: id, url = "cs_1", "https://checkout.stripe.com/c/pay/cs_1"
    monkeypatch.setattr(payments.stripe.checkout.Session, "create", staticmethod(lambda **kw: seen.append(kw) or Fake()))
    for how in ("cashapp", "card", ""):
        assert send(client(), pay_with=how).headers["location"] == Fake.url
    assert [k.get("payment_method_types") for k in seen] == [["cashapp"], None, None]
    s = d.SessionLocal(); assert [x.payment_method for x in s.scalars(select(d.Submission).order_by(d.Submission.id))] == ["cashapp", "card", "card"]; s.close()
    assert not pp.calls
    r = send(client(), pay_with="bitcoin"); assert r.status_code == 400 and "how to pay" in r.text
    assert send(client(), tier="free", pay_with="paypal").status_code == 303 and last().payment_method == ""


def test_form_offers_only_what_is_on(pp, monkeypatch):
    page = client().get("/"); csp = page.headers["content-security-policy"]
    assert all(f'name="pay_with" value="{k}"' in page.text for k in ("card", "cashapp", "paypal"))
    assert "form-action 'self' https://checkout.stripe.com https://www.paypal.com;" in csp
    priv = client().get("/privacy").text; assert "<strong>PayPal</strong>" in priv and "Cash App" in priv
    monkeypatch.setattr(config, "CURRENCY", "eur"); assert "cashapp" not in payments.methods(); monkeypatch.setattr(config, "CURRENCY", "usd")
    monkeypatch.setattr(config, "STRIPE_CASHAPP", False); monkeypatch.setattr(config, "PAYPAL_CLIENT_SECRET", "")
    page = client().get("/"); assert "pay_with" not in page.text and "paypal" not in page.headers["content-security-policy"]
    priv = client().get("/privacy").text; assert "PayPal" not in priv and "Cash App" not in priv
    assert hook(None, "ORDER1").status_code == 404
    assert any("must both be set" in w for w in paypal.startup_warnings())


def test_sandbox_is_loud_and_separate(pp, monkeypatch):
    assert not paypal.startup_warnings()
    monkeypatch.setattr(config, "PAYPAL_ENV", "sandbox")
    assert any("pretend money" in w for w in paypal.startup_warnings())
    assert paypal.api_base() == "https://api-m.sandbox.paypal.com" and "https://www.sandbox.paypal.com" in main.content_security_policy()


def test_errors_and_logs_hold_no_secrets(pp):
    pp.down = True
    with pytest.raises(paypal.PayPalError) as e: paypal._access_token()
    assert "csecret" not in str(e.value) and "cid" not in str(e.value)
    line = logmask.mask('GET /s/abcdefghijklmnopqrstuvwxyz/paypal?token=ORDER1&PayerID=PAYER77 HTTP/1.1')
    assert not any(x in line for x in ("abcdefgh", "ORDER1", "PAYER77"))


def test_old_database_gets_the_columns_and_export_names_the_method(pp):
    send(client()); pp.approve("ORDER1"); hook(None, "ORDER1")
    s = d.SessionLocal(); rows = export._rows(s); s.close(); assert "PayPal" in rows[-1]
    with d.engine.begin() as con:
        for col in ("payment_method", "paypal_order_id", "paypal_capture_id"):
            con.execute(text(f"ALTER TABLE submissions DROP COLUMN {col}"))
    d.engine.dispose()                 # an upgrade starts with fresh connections
    d._migrate(d.engine)
    assert {"payment_method", "paypal_order_id", "paypal_capture_id"} <= {c["name"] for c in inspect(d.engine).get_columns("submissions")}
    assert last().payment_method == ""


# ------------------------------------------------- PayPal only
def test_paypal_only_hides_stripe_everywhere(pp, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_MODE", "paypal")
    monkeypatch.setattr(payments.stripe.checkout.Session, "create", staticmethod(lambda **kw: pytest.fail("must not go to Stripe")))
    assert list(payments.methods()) == ["paypal"]                                          # STRIPE_CASHAPP is ignored too
    page = client().get("/")
    assert "pay_with" not in page.text and "paid with PayPal" in page.text and "Skip" in page.text
    assert "form-action 'self' https://www.paypal.com;" in page.headers["content-security-policy"]
    assert send(client(), pay_with="").headers["location"].startswith("https://www.paypal.com/") and last().payment_method == "paypal"
    assert send(client(), pay_with="card").status_code == 400                              # an old open tab: asked again, not charged elsewhere
    pp.approve("ORDER1"); hook(None, "ORDER1"); assert last().payment_status == "paid"
    priv = client().get("/privacy").text
    assert "handled by PayPal." in priv and "handled some earlier payments" in priv and "Cash App" not in priv


def test_paypal_only_still_refunds_and_finishes_earlier_stripe_payments(pp, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_MODE", "paypal"); calls = []
    monkeypatch.setattr(payments.stripe.Refund, "create", lambda **kw: calls.append(kw))
    old = d.Submission(payment_method="", stripe_payment_intent="pi_1", payment_status="paid")
    payments.configure(); assert payments.stripe.api_key == "sk_test_x"
    payments.refund(old); assert calls == [{"payment_intent": "pi_1"}] and not pp.refunds
    raw = TestClient(main.app, base_url="http://localhost:8000")
    assert raw.post("/stripe/webhook", content=b"{}").status_code == 400                   # still listening, still wants a signature
    monkeypatch.setattr(config, "STRIPE_WEBHOOK_SECRET", ""); assert raw.post("/stripe/webhook", content=b"{}").status_code == 404
    monkeypatch.setattr(config, "STRIPE_SECRET_KEY", "")
    with pytest.raises(RuntimeError, match="Stripe dashboard"): payments.refund(old)
    assert payments.places() == "PayPal"; payments.configure()                             # starts without any Stripe keys


def test_paypal_only_needs_its_keys(pp, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_MODE", "paypal"); monkeypatch.setattr(config, "PAYPAL_CLIENT_SECRET", "")
    with pytest.raises(RuntimeError, match="PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET"): payments.configure()
