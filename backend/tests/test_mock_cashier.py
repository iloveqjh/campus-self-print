"""Local cashier integration. Only simulator tasks and synthetic PDFs are used."""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend.app import mock_cashier
from backend.app.main import create_app
from backend.tests.test_api import AGENT, OTHER_STUDENT, STUDENT, claim, make_quote, register


CASHIER = "/api/mini/cashier"


@pytest.fixture
def local_demo(monkeypatch):
    for name in ("PRINT_MINI_HOST_MODE", "PRINT_MINI_WECHAT_ENABLED", "WECHAT_PAY_LIVE_ENABLED", "PRINT_PHYSICAL_TRIAL"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")


def client_at(data, host="http://127.0.0.1", peer="127.0.0.1"):
    return TestClient(create_app(data, agent_token=AGENT["Authorization"][7:]), base_url=host, client=(peer, 50000))


def wait_for(fn, expected):
    timeout = time.monotonic() + 6
    while time.monotonic() < timeout:
        if fn() == expected:
            return
        time.sleep(.04)
    assert fn() == expected


def test_cashier_creates_once_checks_its_own_ledger_and_dispatches_after_restart(tmp_path, local_demo):
    # Stop before running the independent worker. The cashier API can record its
    # receipt, but no checkout response or student endpoint can move the order.
    offline_worker = client_at(tmp_path)
    device = register(offline_worker)
    _, quote = make_quote(offline_worker)
    payload = {"quote_id": quote["id"], "device_id": device["device_id"]}
    def create():
        request = offline_worker.post(CASHIER + "/orders", headers=STUDENT, json=payload)
        assert request.status_code == 201
        return request.json()
    with ThreadPoolExecutor(2) as pool:
        first, duplicate = pool.map(lambda _: create(), range(2))
    assert first == duplicate and first["token"].startswith("MCP1-")
    order_id = first["order_id"]
    status_path = CASHIER + "/orders/" + order_id
    checkout = CASHIER + "/mock/" + first["token"]
    assert offline_worker.get(status_path, headers=OTHER_STUDENT).status_code == 404
    assert offline_worker.get(checkout).json()["amount_cents"] == quote["amount_cents"]
    for path in ("/api/orders/" + order_id + "/pay-simulated", "/api/mini/orders/" + order_id + "/pay-demo",
                 "/api/orders/" + order_id + "/checkout-sessions"):
        assert offline_worker.post(path, headers=STUDENT, json={}).status_code == 409
    assert offline_worker.post("/api/mini/orders", headers=STUDENT, json=payload).status_code == 409
    assert offline_worker.post(CASHIER + "/orders", headers=OTHER_STUDENT, json=payload).status_code == 404
    with ThreadPoolExecutor(2) as pool:
        payments = list(pool.map(lambda _: offline_worker.post(checkout + "/pay").json(), range(2)))
    assert payments[0] == payments[1] and payments[0]["status"] == "paid"
    assert offline_worker.get(status_path, headers=STUDENT).json() == {"order_id": order_id, "token": None, "status": "confirming"}
    assert offline_worker.post("/api/orders/" + order_id + "/cancel", headers=STUDENT).status_code == 409
    assert claim(offline_worker, device) is None
    database = tmp_path / "print.sqlite3"
    def state():
        with sqlite3.connect(database) as conn:
            return conn.execute("SELECT payment_status,print_status FROM orders WHERE id=?", (order_id,)).fetchone()
    assert state() == ("unpaid", "awaiting_payment")
    offline_worker.close()

    with client_at(tmp_path) as restarted:
        # Observe SQLite directly: no student, cashier or agent HTTP polling.
        wait_for(state, ("simulated_paid", "queued"))
        assert restarted.get(status_path, headers=STUDENT).json() == {"order_id": order_id, "status": "paid", "token": None}
        assert restarted.post(CASHIER + "/orders", headers=STUDENT, json=payload).json() == {"order_id": order_id, "token": None}
        assert restarted.get("/api/orders/" + order_id, headers=STUDENT).json()["cashier_mode"] == "local_mock"
        assert claim(restarted, device)["id"] == order_id
        assert claim(restarted, device) is None
        assert restarted.post(checkout + "/pay").json()["status"] == "paid"
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM mock_cashier_receipts").fetchone()[0] == 1
        for event in ("queued", "simulated_payment"):
            assert conn.execute("SELECT COUNT(*) FROM events WHERE order_id=? AND type=?", (order_id, event)).fetchone()[0] == 1


@pytest.mark.parametrize("corruption", ["amount", "reference", "receipt", "currency"])
def test_mock_platform_mismatch_never_dispatches(tmp_path, local_demo, corruption):
    client = client_at(tmp_path)
    device = register(client)
    _, quote = make_quote(client)
    payload = {"quote_id": quote["id"], "device_id": device["device_id"]}
    created = client.post(CASHIER + "/orders", headers=STUDENT, json=payload).json()
    assert client.post(CASHIER + "/mock/" + created["token"] + "/pay").status_code == 200
    client.close()
    with sqlite3.connect(tmp_path / "print.sqlite3") as conn:
        if corruption == "amount":
            conn.execute("UPDATE mock_cashier_receipts SET amount_cents=amount_cents+1")
        elif corruption == "reference":
            conn.execute("UPDATE mock_cashier_receipts SET merchant_order_id='another-order'")
        elif corruption == "receipt":
            conn.execute("UPDATE mock_cashier_orders SET receipt_id='unknown-transaction'")
        else:
            conn.execute("UPDATE mock_cashier_receipts SET currency='USD'")
    with client_at(tmp_path) as restarted:
        status_path = CASHIER + "/orders/" + created["order_id"]
        wait_for(lambda: restarted.get(status_path, headers=STUDENT).json()["status"], "review")
        order = restarted.get("/api/orders/" + created["order_id"], headers=STUDENT).json()
        assert (order["print_status"], order["payment_status"]) == ("awaiting_payment", "unpaid")
        assert sum(e["type"] == "mock_cashier_review" for e in order["events"]) == 1
        assert restarted.get(status_path, headers=STUDENT).json()["token"] is None


def test_cashier_expiration_and_closed_environment(tmp_path, local_demo, monkeypatch):
    client = client_at(tmp_path)
    device = register(client)
    _, quote = make_quote(client)
    payload = {"quote_id": quote["id"], "device_id": device["device_id"]}
    result = client.post(CASHIER + "/orders", headers=STUDENT, json=payload).json()
    checkout = CASHIER + "/mock/" + result["token"]
    status_path = CASHIER + "/orders/" + result["order_id"]
    with sqlite3.connect(tmp_path / "print.sqlite3") as conn:
        conn.execute("UPDATE mock_cashier_orders SET expires_at='2000-01-01'")
    assert client.post(checkout + "/pay").json()["status"] == "expired"
    assert client.get(status_path, headers=STUDENT).json()["token"] is None
    client.close()
    for mode in ("remote-peer", "PRINT_MINI_WECHAT_ENABLED", "PRINT_MINI_HOST_MODE", "PRINT_PHYSICAL_TRIAL", "WECHAT_PAY_LIVE_ENABLED"):
        with monkeypatch.context() as change:
            if mode != "remote-peer":
                change.setenv(mode, "1")
            peer = "192.168.8.8" if mode == "remote-peer" else "127.0.0.1"
            with client_at(tmp_path, peer=peer) as closed:
                assert closed.post(CASHIER + "/orders", headers=STUDENT, json=payload).status_code == 409
                assert closed.get(status_path, headers=STUDENT).status_code == 409
                assert closed.get(checkout).status_code == 409
                assert closed.post(checkout + "/pay").status_code == 409


def test_cashier_creation_rolls_back_as_a_unit_and_preserves_legacy_orders(tmp_path, local_demo, monkeypatch):
    with client_at(tmp_path) as client:
        device = register(client)
        _, quote = make_quote(client)
        payload = {"quote_id": quote["id"], "device_id": device["device_id"]}
        with monkeypatch.context() as change:
            def fail_registration(*args):
                raise sqlite3.OperationalError("injected rollback test")
            change.setattr(mock_cashier, "register", fail_registration)
            with pytest.raises(sqlite3.OperationalError):
                client.post(CASHIER + "/orders", headers=STUDENT, json=payload)
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            assert [db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] for table in ("orders", "mock_cashier_orders")] == [0, 0]
        legacy = client.post("/api/mini/orders", headers=STUDENT, json=payload)
        assert legacy.status_code == 201 and "cashier_mode" not in legacy.json()
        assert client.post(CASHIER + "/orders", headers=STUDENT, json=payload).status_code == 409
        assert client.post("/api/mini/orders/" + legacy.json()["id"] + "/pay-demo", headers=STUDENT).status_code == 200


def test_duplicate_platform_order_is_retained_for_review_without_overwriting_the_first_receipt(tmp_path, local_demo):
    client = client_at(tmp_path)
    device = register(client)
    def create():
        _, quote = make_quote(client)
        return client.post(CASHIER + "/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": device["device_id"]}).json()
    first, other = create(), create()
    assert client.post(CASHIER + "/mock/" + first["token"] + "/pay").json()["status"] == "paid"
    with sqlite3.connect(tmp_path / "print.sqlite3") as db:
        db.execute("UPDATE mock_cashier_orders SET merchant_order_id=? WHERE order_id=?", (first["order_id"], other["order_id"]))
    assert client.post(CASHIER + "/mock/" + other["token"] + "/pay").json()["status"] == "review"
    client.close()
    with client_at(tmp_path) as restarted:
        for order, expected in ((first, "paid"), (other, "review")):
            wait_for(lambda: restarted.get(CASHIER + "/orders/" + order["order_id"], headers=STUDENT).json()["status"], expected)
    with sqlite3.connect(tmp_path / "print.sqlite3") as db:
        assert db.execute("SELECT merchant_order_id FROM mock_cashier_receipts").fetchall() == [(first["order_id"],)]


def test_timely_payment_survives_generic_expiry_and_a_temporarily_paused_simulator(tmp_path, local_demo):
    client = client_at(tmp_path)
    device = register(client)
    _, quote = make_quote(client)
    order = client.post(CASHIER + "/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": device["device_id"]}).json()
    assert client.post(CASHIER + "/mock/" + order["token"] + "/pay").json()["status"] == "paid"
    # A receipt arrived in time, but the service was stopped until after expiry.
    with sqlite3.connect(tmp_path / "print.sqlite3") as db:
        db.execute("UPDATE orders SET expires_at='2020-01-01T00:02:00+00:00'")
        db.execute("UPDATE mock_cashier_orders SET paid_at='2020-01-01T00:01:00+00:00',expires_at='2020-01-01T00:02:00+00:00'")
        db.execute("UPDATE mock_cashier_receipts SET paid_at='2020-01-01T00:01:00+00:00'")
        db.execute("UPDATE devices SET paused=1")
    client.close()
    with client_at(tmp_path) as restarted:
        assert restarted.get("/api/orders/" + order["order_id"], headers=STUDENT).json()["print_status"] == "awaiting_payment"
        assert restarted.get(CASHIER + "/orders/" + order["order_id"], headers=STUDENT).json()["status"] == "confirming"
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            db.execute("UPDATE devices SET paused=0")
        wait_for(lambda: restarted.get(CASHIER + "/orders/" + order["order_id"], headers=STUDENT).json()["status"], "paid")


def test_new_order_and_payment_recheck_the_print_point_without_replacing_the_order(tmp_path, local_demo):
    with client_at(tmp_path) as client:
        _, quote = make_quote(client)
        payload = {"quote_id": quote["id"], "device_id": "sim-hp-01"}
        assert client.post(CASHIER + "/orders", headers=STUDENT, json=payload).status_code == 409

        device = register(client)
        payload["device_id"] = device["device_id"]
        order = client.post(CASHIER + "/orders", headers=STUDENT, json=payload).json()
        checkout = CASHIER + "/mock/" + order["token"] + "/pay"
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            db.execute("UPDATE devices SET last_seen=NULL WHERE id=?", (device["device_id"],))
        assert client.post(checkout).status_code == 409
        assert client.post(CASHIER + "/orders", headers=STUDENT, json=payload).json() == order
        assert client.get("/api/orders/" + order["order_id"], headers=STUDENT).json()["payment_status"] == "unpaid"

        assert client.post("/api/agent/heartbeat", headers=AGENT, json=device).status_code == 200
        assert client.post(checkout).json()["status"] == "paid"
        wait_for(lambda: client.get(CASHIER + "/orders/" + order["order_id"], headers=STUDENT).json()["status"], "paid")
