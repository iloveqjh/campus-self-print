"""Exercise the Native order, signed notification, and physical queue boundary offline."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import base64
import json
import sqlite3
import threading
import time
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
import pytest

from backend.app.main import create_app
from backend.app.native_checkout import NativeCheckoutConfig, NOTIFY_PATH, hold_native_payments_after_restore
from backend.app.payments_gateway import GatewayError, WechatPayV3
from backend.tests.test_api import ADMIN, STUDENT, OTHER_STUDENT, make_quote
from backend.tests.test_gateway import config, keys, signed_reply


ORIGIN = "https://print.example.com"
AGENT_ID = "test-trial-agent"
TRIAL_TOKEN = {"Authorization": "Bearer a-separate-test-physical-token-at-least-32"}


class MerchantStub:
    """Signed responses with state-controlled behavior and no network fallback."""

    def __init__(self, keys):
        self.keys = keys
        self.calls = []
        self.created = None
        self.query_result = None
        self.create_error = False
        self.close_error = False
        self.before_create_reply = None
        self.after_query = None

    def __call__(self, method, path, body, headers):
        self.calls.append((method, path))
        timestamp = int(time.time())
        if path == "/v3/pay/transactions/native":
            self.created = json.loads(body)
            if self.before_create_reply:
                self.before_create_reply()
            if self.create_error:
                raise GatewayError("fixture timeout")
            return signed_reply(self.keys, {"code_url": "weixin://wxpay/bizpayurl?pr=offline-test"}, timestamp=timestamp)
        if method == "GET" and path.startswith("/v3/pay/transactions/out-trade-no/"):
            if self.after_query:
                self.after_query()
            return signed_reply(self.keys, self.query_result or self.transaction("NOTPAY"), timestamp=timestamp)
        if method == "POST" and path.endswith("/close"):
            if self.close_error:
                raise GatewayError("fixture close outcome lost")
            return signed_reply(self.keys, raw=b"", status=204, timestamp=timestamp)
        pytest.fail(f"unexpected merchant call {method} {path}")

    def transaction(self, state="SUCCESS", **values):
        request = self.created
        result = {
            "out_trade_no": request["out_trade_no"], "mchid": request["mchid"], "appid": request["appid"],
            "trade_state": state, "trade_type": "NATIVE", "amount": request["amount"],
            "transaction_id": uuid.uuid4().hex, "success_time": datetime.now(timezone.utc).isoformat(),
        }
        return result | values


def payment_path(order):
    return f"/api/orders/{order['id']}/payment/wechat-native"


def new_order(client, device, *, release_mode="immediate"):
    _, quote = make_quote(client)
    response = client.post("/api/orders", headers=STUDENT, json={
        "quote_id": quote["id"], "device_id": device["device_id"], "mode": "remote",
        "release_mode": release_mode, "payment_provider": "wechat_native",
    })
    assert response.status_code == 201, response.text
    return response.json()


def notification(client, keys, gateway, data, event_id=None, *, corrupt=False):
    nonce, aad = b"0123456789ab", b"transaction"
    encrypted = AESGCM(gateway.config.api_v3_key).encrypt(nonce, json.dumps(data).encode(), aad)
    document = {"id": event_id or uuid.uuid4().hex, "event_type": "TRANSACTION.SUCCESS",
                "resource_type": "encrypt-resource", "resource": {
                    "algorithm": "AEAD_AES_256_GCM", "nonce": nonce.decode(), "associated_data": aad.decode(),
                    "ciphertext": base64.b64encode(encrypted).decode(),
                }}
    reply = signed_reply(keys, document, timestamp=int(time.time()))
    raw = reply.body + b" " if corrupt else reply.body
    return client.post(NOTIFY_PATH, headers=reply.headers, content=raw)


def claim(client, device):
    response = client.post("/api/agent/tasks/claim", headers=TRIAL_TOKEN, json=device)
    assert response.status_code == 200, response.text
    return response.json()["task"]


@pytest.fixture
def live(tmp_path, monkeypatch, keys, config):
    monkeypatch.setenv("PRINT_PHYSICAL_TRIAL", "1")
    monkeypatch.setenv("PRINT_TRIAL_AGENT_ID", AGENT_ID)
    monkeypatch.setenv("PRINT_TRIAL_AGENT_TOKEN", TRIAL_TOKEN["Authorization"].split()[1])
    transport = MerchantStub(keys)
    gateway = WechatPayV3(replace(config, notify_url=ORIGIN + NOTIFY_PATH), transport=transport)
    app = create_app(tmp_path, admin_token="test-admin-token", agent_token="test-agent-token",
                     native_checkout_config=NativeCheckoutConfig(ORIGIN, AGENT_ID), native_gateway=gateway)
    with TestClient(app, base_url=ORIGIN) as client:
        setup = client.put("/api/admin/deployment", headers=ADMIN, json={"public_base_url": ORIGIN})
        assert setup.status_code == 200, setup.text
        response = client.post("/api/agent/register", headers=TRIAL_TOKEN, json={
            "agent_id": AGENT_ID, "name": "测试实体", "printer_name": "Windows APITest", "mode": "windows",
            "physical_ready": True,
        })
        assert response.status_code == 200, response.text
        device = {"agent_id": AGENT_ID, "device_id": response.json()["device_id"], "mode": "windows"}
        yield client, tmp_path / "print.sqlite3", transport, gateway, device


def test_disabled_app_exposes_no_live_side_effects(tmp_path, monkeypatch):
    monkeypatch.delenv("WECHAT_PAY_LIVE_ENABLED", raising=False)
    monkeypatch.delenv("WECHAT_PAY_PUBLIC_ORIGIN", raising=False)
    with TestClient(create_app(tmp_path, admin_token="test-admin-token", agent_token="test-agent-token")) as client:
        assert not client.get("/api/payment/wechat-native/capabilities").json()["available"]
        assert client.post(NOTIFY_PATH, content=b"{}").status_code == 503


def test_owner_only_and_public_https_origin_gate(live):
    client, _, transport, _, device = live
    order = new_order(client, device)
    path = payment_path(order)
    assert client.get(path, headers=OTHER_STUDENT).status_code == 404
    assert client.post(path, headers=OTHER_STUDENT).status_code == 404
    assert client.post("http://print.example.com" + path, headers=STUDENT).status_code == 503
    assert client.post("https://another.example.com" + path, headers=STUDENT).status_code == 503
    assert client.post(f"/api/orders/{order['id']}/pay-simulated", headers=STUDENT).status_code == 409
    assert client.get(f"/api/admin/payment/wechat-native/{order['id']}", headers=STUDENT).status_code == 401
    assert transport.calls == []


def test_intent_is_durable_and_concurrent_create_never_opens_two_transactions(live):
    client, database, transport, _, device = live
    order = new_order(client, device)
    path = payment_path(order)
    started, finish = threading.Event(), threading.Event()

    def delayed_response():
        with sqlite3.connect(database) as conn:
            row = conn.execute("SELECT status,amount_cents,out_trade_no FROM native_payments WHERE order_id=?", (order["id"],)).fetchone()
        assert row == ("creating", 90, transport.created["out_trade_no"])
        started.set()
        assert finish.wait(5)

    transport.before_create_reply = delayed_response
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.post, path, headers=STUDENT)
        try:
            assert started.wait(5)
            assert client.post(path, headers=STUDENT).json()["status"] == "creating"
            assert claim(client, device) is None
        finally:
            finish.set()
        result = first.result(timeout=5)
    assert result.status_code == 200 and result.json()["status"] == "pending"
    assert result.json()["code_url"].startswith("weixin://")
    assert client.get(path, headers=STUDENT).headers["cache-control"] == "no-store"
    assert transport.calls == [("POST", "/v3/pay/transactions/native")]


def test_timeout_keeps_the_original_intent_and_signed_query_can_recover(live):
    client, database, transport, _, device = live
    order = new_order(client, device, release_mode="on_arrival")
    path = payment_path(order)
    transport.create_error = True
    assert client.post(path, headers=STUDENT).json()["status"] == "unknown"
    merchant_number = transport.created["out_trade_no"]
    assert client.post(path, headers=STUDENT).json()["code_url"] is None
    assert claim(client, device) is None
    transport.query_result = transport.transaction()
    settled = client.post(path + "/reconcile", headers=STUDENT)
    assert settled.status_code == 200, settled.text
    assert settled.json()["status"] == "paid" and settled.json()["order_status"] == "held"
    assert client.post(path + "/reconcile", headers=STUDENT).status_code == 429
    assert claim(client, device) is None
    assert client.post(f"/api/orders/{order['id']}/release", headers=STUDENT).status_code == 200
    assert claim(client, device)["id"] == order["id"]
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT out_trade_no,status FROM native_payments").fetchall() == [(merchant_number, "paid")]
    assert [method for method, _ in transport.calls] == ["POST", "GET"]


def test_webhook_is_authenticated_and_idempotent_before_claim(live, keys):
    client, database, transport, gateway, device = live
    order = new_order(client, device)
    path = payment_path(order)
    assert client.post(path, headers=STUDENT).json()["status"] == "pending"
    payload = transport.transaction()
    assert notification(client, keys, gateway, payload, corrupt=True).status_code == 400
    assert client.get(path, headers=STUDENT).json()["payment_status"] == "unpaid"
    assert claim(client, device) is None
    event_id = uuid.uuid4().hex
    for event in (event_id, event_id, uuid.uuid4().hex):
        assert notification(client, keys, gateway, payload, event).status_code == 204
    status = client.get(path, headers=STUDENT).json()
    assert status["status"] == "paid" and status["payment_status"] == "wechat_paid" and status["code_url"] is None
    assert "transaction_id" not in status
    assert claim(client, device)["id"] == order["id"] and claim(client, device) is None
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM events WHERE type='wechat_payment_verified'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM native_payment_notices").fetchone()[0] == 2


def test_paid_spooler_handoff_allows_next_payment_to_print(live, keys):
    client, _, transport, gateway, device = live
    status = client.get("/api/physical-trial", headers=STUDENT).json()
    assert status["available"] and status["real_payment_available"] and not status["free_print_available"]
    first, second = [new_order(client, device) for _ in range(2)]
    for order in (first, second):
        assert client.post(payment_path(order), headers=STUDENT).json()["status"] == "pending"
        assert notification(client, keys, gateway, transport.transaction()).status_code == 204

    task = claim(client, device)
    assert task["id"] == first["id"]
    for step in ("running", "submitted"):
        result = client.post(f"/api/agent/tasks/{task['id']}/report", headers=TRIAL_TOKEN, json={
            "agent_id": device["agent_id"], "execution_id": task["execution_id"], "lease_token": task["lease_token"],
            "status": step, "simulation": False, "event_id": uuid.uuid4().hex,
        })
        assert result.status_code == 200 and result.json()["print_status"] == step
        if step == "running":
            assert claim(client, device) is None
    assert claim(client, device)["id"] == second["id"]
    first_state = client.get(f"/api/orders/{first['id']}", headers=STUDENT).json()
    assert first_state["print_status"] == "submitted" and not first_state["physical_printing_verified"]


@pytest.mark.parametrize("overrides", [
    {"mchid": "2222222222"}, {"appid": "wxdifferent0000000"}, {"trade_type": "MWEB"},
    {"amount": {"total": 1, "currency": "CNY"}}, {"amount": {"total": 90, "currency": "USD"}},
])
def test_signed_inconsistent_evidence_is_reviewable_but_cannot_dispatch(live, keys, overrides):
    client, _, transport, gateway, device = live
    order = new_order(client, device)
    path = payment_path(order)
    assert client.post(path, headers=STUDENT).status_code == 200
    assert notification(client, keys, gateway, transport.transaction(**overrides)).status_code == 409
    status = client.get(path, headers=STUDENT).json()
    assert status["status"] == "review" and status["payment_status"] == "wechat_review"
    assert status["order_status"] == "awaiting_payment" and status["code_url"] is None
    assert claim(client, device) is None


def test_late_success_keeps_the_verified_transaction_but_never_queues(live, keys):
    client, database, transport, gateway, device = live
    order = new_order(client, device)
    path = payment_path(order)
    assert client.post(path, headers=STUDENT).status_code == 200
    payload = transport.transaction()
    with sqlite3.connect(database) as conn:
        expires = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
        conn.execute("UPDATE native_payments SET expires_at=? WHERE order_id=?", (expires, order["id"]))
    assert notification(client, keys, gateway, payload).status_code == 204
    status = client.get(f"/api/admin/payment/wechat-native/{order['id']}", headers=ADMIN).json()
    assert status["transaction_id"] == payload["transaction_id"] and status["status"] == "review"
    assert claim(client, device) is None


def test_same_transaction_id_cannot_pay_two_orders(live, keys):
    client, _, transport, gateway, device = live
    first = new_order(client, device)
    assert client.post(payment_path(first), headers=STUDENT).status_code == 200
    original = transport.transaction()
    assert notification(client, keys, gateway, original).status_code == 204
    second = new_order(client, device)
    assert client.post(payment_path(second), headers=STUDENT).status_code == 200
    conflict = transport.transaction(transaction_id=original["transaction_id"])
    assert notification(client, keys, gateway, conflict).status_code == 409
    assert client.get(payment_path(second), headers=STUDENT).json()["status"] == "review"
    assert claim(client, device)["id"] == first["id"]


def test_valid_payment_when_device_pauses_becomes_finance_review(live, keys):
    client, _, transport, gateway, device = live
    order = new_order(client, device)
    assert client.post(payment_path(order), headers=STUDENT).status_code == 200
    assert client.get("/api/payment/wechat-native/capabilities").json()["available"]
    pause = client.post(f"/api/admin/devices/{device['device_id']}/pause", headers=ADMIN, json={"paused": True})
    assert pause.status_code == 200
    assert not client.get("/api/payment/wechat-native/capabilities").json()["available"]
    payload = transport.transaction()
    assert notification(client, keys, gateway, payload).status_code == 204
    review = client.get(f"/api/admin/payment/wechat-native/{order['id']}", headers=ADMIN).json()
    assert review["status"] == "review" and review["transaction_id"] == payload["transaction_id"]
    assert claim(client, device) is None


def test_close_requires_signed_unpaid_query_and_close_confirmation(live):
    client, _, transport, _, device = live
    order = new_order(client, device)
    assert client.post(payment_path(order), headers=STUDENT).status_code == 200
    close = client.post(payment_path(order) + "/close", headers=STUDENT)
    assert close.status_code == 200, close.text
    assert close.json()["status"] == "closed" and close.json()["payment_status"] == "wechat_closed"
    assert close.json()["order_status"] == "cancelled"
    assert [method for method, _ in transport.calls] == ["POST", "GET", "POST"]


def test_unconfirmed_close_hides_code_until_signed_query_resolves(live):
    client, database, transport, _, device = live
    order = new_order(client, device)
    assert client.post(payment_path(order), headers=STUDENT).json()["code_url"]
    transport.close_error = True
    unknown = client.post(payment_path(order) + "/close", headers=STUDENT).json()
    assert unknown["status"] == "unknown" and unknown["code_url"] is None
    assert unknown["payment_status"] == "unpaid" and unknown["order_status"] == "awaiting_payment"
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE native_payments SET last_query_at=NULL WHERE order_id=?", (order["id"],))
    assert client.post(payment_path(order) + "/close", headers=STUDENT).status_code == 409
    transport.query_result = transport.transaction("CLOSED")
    closed = client.post(payment_path(order) + "/reconcile", headers=STUDENT)
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "closed" and closed.json()["code_url"] is None
    assert [method for method, _ in transport.calls] == ["POST", "GET", "POST", "GET"]


def test_success_racing_close_is_reviewed_and_never_replaced_by_closed(live, keys):
    client, _, transport, gateway, device = live
    order = new_order(client, device)
    assert client.post(payment_path(order), headers=STUDENT).status_code == 200
    transport.after_query = lambda: notification(client, keys, gateway, transport.transaction())
    close = client.post(payment_path(order) + "/close", headers=STUDENT)
    assert close.status_code == 200, close.text
    assert close.json()["status"] == "review"
    assert [method for method, _ in transport.calls] == ["POST", "GET"]
    assert claim(client, device) is None


def test_restore_mutes_old_qr_and_holds_unfinished_payment(live):
    client, database, _, _, device = live
    order = new_order(client, device)
    assert client.post(payment_path(order), headers=STUDENT).json()["code_url"]
    with sqlite3.connect(database) as restored:
        hold_native_payments_after_restore(restored)
    result = client.get(payment_path(order), headers=STUDENT).json()
    assert result["status"] == "review" and result["code_url"] is None
    assert result["payment_status"] == "wechat_review"
