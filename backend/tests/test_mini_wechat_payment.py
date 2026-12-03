"""Run the school Mini Program cashier against signed offline WeChat evidence."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from backend.app import wechat_mini_login
from backend.app.main import create_app
from backend.app.native_checkout import NativeCheckoutConfig, NOTIFY_PATH
from backend.app.payments_gateway import GatewayError, WechatPayV3
from backend.tests.test_api import ADMIN, STUDENT, make_quote
from backend.tests.test_gateway import config, keys, signed_reply
from backend.tests.test_native_checkout import AGENT_ID, ORIGIN, TRIAL_TOKEN, MerchantStub, claim, notification


class MiniMerchantStub(MerchantStub):
    def __call__(self, method, path, body, headers):
        if path != "/v3/pay/transactions/jsapi":
            return super().__call__(method, path, body, headers)
        self.calls.append((method, path))
        self.created = json.loads(body)
        if self.create_error:
            raise GatewayError("offline test lost the create response")
        return signed_reply(self.keys, {"prepay_id": "offline-mini-prepay"}, timestamp=int(time.time()))

    def transaction(self, state="SUCCESS", **overrides):
        return super().transaction(state) | {
            "trade_type": "JSAPI",
            "payer": self.created["payer"],
        } | overrides


@pytest.fixture
def school_payment(tmp_path, monkeypatch, keys, config, request):
    mini_app_id = "wx1111111111111111" if getattr(request, "param", None) == "appid-mismatch" else config.appid
    for name, value in {
        "PRINT_PHYSICAL_TRIAL": "1",
        "PRINT_TRIAL_AGENT_ID": AGENT_ID,
        "PRINT_TRIAL_AGENT_TOKEN": TRIAL_TOKEN["Authorization"].split()[1],
        "PRINT_MINI_WECHAT_ENABLED": "1",
        "PRINT_MINI_WECHAT_APP_ID": mini_app_id,
        "PRINT_MINI_WECHAT_APP_SECRET": "offline-app-secret",
        "WECHAT_PAY_MINI_ENABLED": "0" if getattr(request, "param", None) == "disabled" else "1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(wechat_mini_login, "exchange_code", lambda appid, secret, code: "openid_" + code.split("_")[0])
    transport = MiniMerchantStub(keys)
    gateway = WechatPayV3(replace(config, notify_url=ORIGIN + NOTIFY_PATH), transport=transport)
    app = create_app(tmp_path, admin_token="test-admin-token", agent_token="test-agent-token",
                     native_checkout_config=NativeCheckoutConfig(ORIGIN, AGENT_ID, native_enabled=False),
                     native_gateway=gateway)
    with TestClient(app, base_url=ORIGIN) as client:
        profile = client.put("/api/admin/deployment", headers=ADMIN, json={"public_base_url": ORIGIN})
        assert profile.status_code == 200, profile.text
        registration = client.post("/api/agent/register", headers=TRIAL_TOKEN, json={
            "agent_id": AGENT_ID, "name": "测试实体", "printer_name": "Windows Test", "mode": "windows",
            "physical_ready": True,
        })
        assert registration.status_code == 200, registration.text
        device = {"device_id": registration.json()["device_id"], "agent_id": AGENT_ID, "mode": "windows"}
        yield client, transport, gateway, device, tmp_path / "print.sqlite3"


def login(client, name):
    response = client.post("/api/mini/wechat/session", json={"code": name + "_login"})
    assert response.status_code == 200, response.text
    return {"X-Session-Token": response.json()["token"]}


def order_input(client, owner, device):
    _, quote = make_quote(client, headers=owner)
    return {"quote_id": quote["id"], "device_id": device["device_id"], "payment_provider": "wechat_mini"}


def create_order(client, owner, device):
    fields = order_input(client, owner, device)
    response = client.post("/api/orders", headers=owner, json=fields)
    assert response.status_code == 201, response.text
    created = response.json()
    assert client.post("/api/orders", headers=owner, json=fields).json()["id"] == created["id"]
    return created, "/api/mini/payment/" + created["id"]


def test_signed_mini_payment_dispatches_once_and_only_after_verified(school_payment, keys):
    client, transport, gateway, device, database = school_payment
    owner, other = login(client, "alice"), login(client, "bob")
    assert client.get("/api/mini/capabilities").json()["school_payment_available"]
    assert not client.get("/api/payment/wechat-native/capabilities").json()["available"]
    point = next(row for row in client.get("/api/print-points").json()["devices"] if row["id"] == device["device_id"])
    assert point["mini_payment_available"] and not point["real_payment_available"]
    assert not client.get("http://print.example.com/api/mini/capabilities").json()["school_payment_available"]
    guest_fields = order_input(client, STUDENT, device)
    assert client.post("/api/orders", headers=STUDENT, json=guest_fields).status_code == 403
    order, path = create_order(client, owner, device)
    assert order["print_status"] == "awaiting_payment" and claim(client, device) is None
    assert client.post(path, headers=other, json={"code": "bob_pay"}).status_code == 404
    assert client.post(path, headers=owner, json={"code": "bob_pay"}).status_code == 403
    assert client.get(f"/api/orders/{order['id']}/payment/wechat-native", headers=owner).status_code == 409
    assert transport.calls == []

    for code in ("alice_pay", "alice_retry"):
        response = client.post(path, headers=owner, json={"code": code})
        assert response.status_code == 200, response.text
        params = response.json()["payment_parameters"]
        assert params["package"] == "prepay_id=offline-mini-prepay" and params["signType"] == "RSA"
        assert set(params) == {"timeStamp", "nonceStr", "package", "signType", "paySign"}
    assert client.get(path, headers=owner).json().get("payment_parameters") is None
    assert transport.calls == [("POST", "/v3/pay/transactions/jsapi")]
    assert transport.created["payer"] == {"openid": "openid_alice"}
    assert transport.created["amount"]["total"] == order["amount_cents"]
    assert claim(client, device) is None
    assert notification(client, keys, gateway, transport.transaction(), corrupt=True).status_code == 400
    assert claim(client, device) is None

    evidence = transport.transaction()
    for event_id in ("mini-payment-evidence", "mini-payment-evidence", "mini-repeat-evidence"):
        assert notification(client, keys, gateway, evidence, event_id).status_code == 204
    current = client.get("/api/orders/" + order["id"], headers=owner).json()
    assert (current["payment_status"], current["print_status"]) == ("wechat_paid", "queued")
    assert claim(client, device)["id"] == order["id"]
    assert claim(client, device) is None
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE type='wechat_payment_verified'").fetchone() == (1,)
        assert "openid_alice" not in "\n".join(conn.iterdump())


def test_unconfirmed_mini_create_does_not_start_another_charge(school_payment):
    client, transport, _, device, _ = school_payment
    owner = login(client, "alice")
    order, path = create_order(client, owner, device)
    transport.create_error = True
    for code in ("alice_pay", "alice_retry"):
        status = client.post(path, headers=owner, json={"code": code}).json()
        assert status["status"] == "unknown" and status.get("payment_parameters") is None
    assert claim(client, device) is None
    transport.query_result = transport.transaction()
    settled = client.post(path + "/reconcile", headers=owner)
    assert settled.status_code == 200, settled.text
    assert settled.json()["payment_status"] == "wechat_paid"
    assert claim(client, device)["id"] == order["id"]
    assert [call[0] for call in transport.calls] == ["POST", "GET"]


def test_scheduled_query_recovers_without_customer_page_or_callback(school_payment):
    client, transport, _, device, database = school_payment
    owner = login(client, "alice")
    order, path = create_order(client, owner, device)
    assert client.post(path, headers=owner, json={"code": "alice_pay"}).json()["status"] == "pending"
    assert claim(client, device) is None
    transport.query_result = transport.transaction()
    with sqlite3.connect(database, isolation_level=None) as conn:
        conn.row_factory = sqlite3.Row
        earlier = datetime.now(timezone.utc) - timedelta(seconds=40)
        conn.execute("UPDATE native_payments SET created_at=? WHERE order_id=?",
                     (earlier.isoformat(timespec="seconds"), order["id"]))
        worker = client.app.state.wechat_checkout
        assert worker.reconcile_pending_mini(conn) == 1
        assert worker.reconcile_pending_mini(conn) == 0
    assert claim(client, device)["id"] == order["id"]
    assert claim(client, device) is None
    assert [call[0] for call in transport.calls] == ["POST", "GET"]


@pytest.mark.parametrize("mismatch", [
    {"payer": {"openid": "openid_bob"}}, {"trade_type": "NATIVE"},
    {"amount": {"total": 1, "currency": "CNY"}},
])
def test_mini_callback_rejects_signed_wrong_payer_channel_or_amount(school_payment, keys, mismatch):
    client, transport, gateway, device, _ = school_payment
    owner = login(client, "alice")
    order, path = create_order(client, owner, device)
    assert client.post(path, headers=owner, json={"code": "alice_pay"}).status_code == 200
    assert notification(client, keys, gateway, transport.transaction(**mismatch)).status_code == 409
    assert client.get("/api/orders/" + order["id"], headers=owner).json()["payment_status"] == "wechat_review"
    assert claim(client, device) is None


@pytest.mark.parametrize("school_payment", ["disabled", "appid-mismatch"], indirect=True)
def test_mini_payment_stays_closed_until_explicit_enable_and_app_match(school_payment):
    client, transport, _, device, _ = school_payment
    owner = login(client, "alice")
    assert not client.get("/api/mini/capabilities").json()["school_payment_available"]
    created = client.post("/api/orders", headers=owner, json=order_input(client, owner, device))
    assert created.status_code == 503
    assert transport.calls == [] and claim(client, device) is None
