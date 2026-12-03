"""Scan entry, narrowly scoped cross-device mock checkout and refund acceptance."""
import hashlib
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app, utc_now
from backend.app.maintenance import restore_backup
from backend.tests.test_api import ADMIN, STUDENT, OTHER_STUDENT, claim, make_order, register, report


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, admin_token="test-admin-token", agent_token="test-agent-token")) as result:
        result.test_storage = tmp_path
        yield result


def checkout(client, order):
    response = client.post(f"/api/orders/{order['id']}/checkout-sessions", headers=STUDENT, json={"ttl_minutes": 10})
    assert response.status_code == 201, response.text
    session = response.json()
    return session, {"Authorization": "Checkout " + session["token"]}


def refund(client, order, key=None):
    return client.post(f"/api/admin/orders/{order['id']}/refund-simulated", headers=ADMIN,
        json={"reason": "管理员核实后全额模拟退款", "idempotency_key": key or str(uuid.uuid4())})


def test_public_point_entry_contains_only_device_id_and_service_capabilities(client):
    register(client)
    configured = client.put("/api/admin/deployment", headers=ADMIN, json={"public_base_url": "https://Print.Example.edu:443/"})
    assert configured.status_code == 200 and configured.json()["public_base_url"] == "https://print.example.edu"
    entry = client.get("/api/print-points/sim-hp-01/entry").json()
    assert entry["entry_path"] == "/?device=sim-hp-01" and entry["entry_url"] == "https://print.example.edu/?device=sim-hp-01"
    assert entry["available"] is True and entry["device"]["capabilities"]["formats"] == ["pdf"]
    assert not {"agent_id", "last_error", "active_execution_id", "owner", "token"}.intersection(entry["device"])
    client.post("/api/admin/devices/sim-hp-01/pause", headers=ADMIN, json={"paused": True})
    assert client.get("/api/print-points/sim-hp-01/entry").json()["available"] is False
    assert client.get("/api/print-points/missing/entry").status_code == 404
    assert client.put("/api/admin/deployment", json={"public_base_url": "https://example.edu"}).status_code == 401


@pytest.mark.parametrize("value", ["javascript:alert(1)", "ftp://example.edu", "https://user:secret@example.edu", "https://example.edu/path",
    "https://example.edu?token=secret", "https://example.edu#secret", "https://example.edu?", "https://example.edu#", "http://example.edu",
    "https://example.edu:99999", "https://example.edu:0", "https://example.edu\\other", " https://example.edu", "https://example.edu\n",
    "http://127.0.0.1.evil.edu", "http://169.254.1.1", "http://0.0.0.0:8010"])
def test_public_address_rejects_unsafe_or_unsupported_origins(client, value):
    assert client.put("/api/admin/deployment", headers=ADMIN, json={"public_base_url": value}).status_code == 400
    assert client.get("/api/admin/deployment", headers=ADMIN).json()["public_base_url"] == ""


@pytest.mark.parametrize("value", ["", "http://localhost:8010", "http://127.0.0.1:8010", "http://192.168.1.5:8010", "http://[::1]:8010"])
def test_public_address_allows_explicit_local_demo_origins_without_deploying(client, value):
    response = client.put("/api/admin/deployment", headers=ADMIN, json={"public_base_url": value})
    assert response.status_code == 200
    assert response.json()["publishing_performed"] is False and response.json()["reachability_verified"] is False


def test_checkout_secret_is_hashed_and_scope_has_no_file_or_identity_access(client):
    order, quote = make_order(client, paid=False)
    session, headers = checkout(client, order)
    assert session["checkout_path"] == "/checkout#" + session["token"] and session["checkout_url"] is None
    response = client.get("/api/checkout", headers=headers)
    allowed = {"order_number", "device_name", "amount_cents", "currency", "payment_status", "order_status", "session_status", "expires_at", "simulation", "payment_mode", "real_payment_available"}
    assert response.status_code == 200 and set(response.json()) == allowed
    assert response.json()["amount_cents"] == 90 and response.json()["real_payment_available"] is False
    assert response.headers["cache-control"] == "no-store" and response.headers["referrer-policy"] == "no-referrer"
    for path in (f"/api/orders/{order['id']}", quote["preview_url"], "/api/orders", "/api/admin/overview"):
        assert client.get(path, headers=headers).status_code in (401, 404)
    assert client.post("/api/guest/recovery/rotate", headers=headers).status_code == 401
    assert client.get("/api/checkout?token=" + session["token"]).status_code == 400
    assert client.get("/api/checkout", headers={"X-Session-Token": session["token"]}).status_code == 410
    listing = client.get(f"/api/orders/{order['id']}/checkout-sessions", headers=STUDENT).json()["sessions"]
    assert all("token" not in item and "token_hash" not in item for item in listing)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        stored = db.execute("SELECT token_hash FROM checkout_sessions WHERE id=?", (session["session_id"],)).fetchone()[0]
        dump = "\n".join(db.iterdump())
    assert stored == hashlib.sha256(session["token"].encode()).hexdigest() and session["token"] not in dump


def test_checkout_owner_authority_revoke_expiry_and_cancel_are_enforced(client):
    order, _ = make_order(client, paid=False)
    session, headers = checkout(client, order)
    assert client.post(f"/api/orders/{order['id']}/checkout-sessions", headers=OTHER_STUDENT, json={}).status_code == 404
    assert client.get(f"/api/orders/{order['id']}/checkout-sessions", headers=OTHER_STUDENT).status_code == 404
    revoke_path = f"/api/orders/{order['id']}/checkout-sessions/{session['session_id']}/revoke"
    assert client.post(revoke_path, headers=OTHER_STUDENT).status_code == 404
    assert client.post(revoke_path, headers=STUDENT).json()["status"] == "revoked"
    assert client.post(revoke_path, headers=STUDENT).status_code == 200
    invalid = client.get("/api/checkout", headers=headers)
    assert invalid.status_code == 410 and invalid.headers["referrer-policy"] == "no-referrer"
    session, headers = checkout(client, order)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        db.execute("UPDATE checkout_sessions SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (session["session_id"],))
    assert client.get("/api/checkout", headers=headers).status_code == 410
    session, headers = checkout(client, order)
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=STUDENT).status_code == 200
    assert client.post("/api/checkout/pay-simulated", headers=headers, json={"idempotency_key": str(uuid.uuid4())}).status_code == 410
    assert client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()["payment_status"] == "unpaid"


def test_new_checkout_revokes_old_session_and_deadline_never_outlives_order(client):
    order, _ = make_order(client, paid=False)
    first, first_headers = checkout(client, order)
    second, second_headers = checkout(client, order)
    assert first["token"] != second["token"] and second["expires_at"] <= order["expires_at"]
    assert client.get("/api/checkout", headers=first_headers).status_code == 410
    assert client.get("/api/checkout", headers=second_headers).status_code == 200


def test_checkout_and_owner_confirmation_are_concurrently_idempotent(client):
    identity = register(client)
    order, _ = make_order(client, paid=False)
    session, headers = checkout(client, order)
    key = str(uuid.uuid4())
    def pay(index):
        if index < 6:
            return client.post("/api/checkout/pay-simulated", headers=headers, json={"idempotency_key": key})
        return client.post(f"/api/orders/{order['id']}/pay-simulated", headers=STUDENT)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(pay, range(8)))
    assert all(response.status_code == 200 for response in responses)
    detail = client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()
    assert detail["payment_status"] == "simulated_paid" and sum(event["type"] == "simulated_payment" for event in detail["events"]) == 1
    assert client.post("/api/checkout/pay-simulated", headers=headers, json={"idempotency_key": str(uuid.uuid4())}).status_code == 200
    assert claim(client, identity)["id"] == order["id"] and claim(client, identity) is None
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM checkout_receipts WHERE order_id=?", (order["id"],)).fetchone()[0] <= 1


def test_checkout_cannot_select_a_different_order_or_be_used_on_a_real_device(client):
    first, _ = make_order(client, paid=False)
    second, _ = make_order(client, paid=False)
    _, headers = checkout(client, first)
    result = client.post("/api/checkout/pay-simulated", headers=headers,
        json={"idempotency_key": str(uuid.uuid4()), "order_id": second["id"]})
    assert result.status_code == 200
    assert client.get(f"/api/orders/{second['id']}", headers=STUDENT).json()["payment_status"] == "unpaid"
    _, second_headers = checkout(client, second)
    physical = register(client, mode="windows")
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        db.execute("UPDATE orders SET device_id=? WHERE id=?", (physical["device_id"], second["id"]))
    assert client.post("/api/checkout/pay-simulated", headers=second_headers, json={"idempotency_key": str(uuid.uuid4())}).status_code == 409
    assert claim(client, physical) is None


def test_checkout_poll_rate_is_bounded_and_failure_responses_are_private(client):
    order, _ = make_order(client, paid=False)
    _, headers = checkout(client, order)
    for _ in range(60):
        assert client.get("/api/checkout", headers=headers).status_code == 200
    limited = client.get("/api/checkout", headers=headers)
    assert limited.status_code == 429 and limited.headers["retry-after"] == "5"
    assert limited.headers["cache-control"] == "no-store" and limited.headers["referrer-policy"] == "no-referrer"


def test_admin_refund_cancels_queued_task_once_and_retry_returns_same_record(client):
    identity = register(client)
    order, _ = make_order(client)
    key = str(uuid.uuid4())
    first = refund(client, order, key)
    assert first.status_code == 200 and first.json()["amount_cents"] == 90
    assert refund(client, order, key).json()["id"] == first.json()["id"]
    assert refund(client, order).status_code == 409 and claim(client, identity) is None
    detail = client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()
    assert detail["print_status"] == "cancelled" and detail["payment_status"] == "simulated_refunded" and len(detail["refunds"]) == 1
    stats = client.get("/api/admin/overview", headers=ADMIN).json()["stats"]
    assert stats["paid_amount_cents"] == 0 and stats["refunded_amount_cents"] == 90
    assert client.get("/api/admin/refunds", headers=ADMIN).json()["total"] == 1


@pytest.mark.parametrize("state", ["leased", "running", "submitted", "needs_confirmation"])
def test_refund_requires_resolution_of_running_or_uncertain_task(client, state):
    order, _ = make_order(client)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        db.execute("UPDATE orders SET print_status=? WHERE id=?", (state, order["id"]))
    assert refund(client, order).status_code == 409
    assert client.get("/api/admin/refunds", headers=ADMIN).json()["total"] == 0


def test_refund_preserves_finished_print_result_and_free_replacement_is_not_refundable(client):
    identity = register(client)
    order, _ = make_order(client)
    task = claim(client, identity)
    report(client, identity, task, "running")
    report(client, identity, task, "completed")
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=STUDENT).status_code == 409
    assert client.post(f"/api/admin/orders/{order['id']}/refund-simulated", headers=STUDENT,
        json={"reason": "不能由学生直接退款", "idempotency_key": str(uuid.uuid4())}).status_code == 401
    replacement = client.post(f"/api/admin/orders/{order['id']}/reprint", headers=ADMIN,
        json={"reason": "核实后补打演示", "idempotency_key": str(uuid.uuid4())}).json()
    assert refund(client, replacement).status_code == 409
    assert refund(client, order).status_code == 200
    assert client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()["print_status"] == "simulated"


def test_refund_and_agent_claim_share_atomic_task_transition(client):
    identity = register(client)
    order, _ = make_order(client)
    barrier = threading.Barrier(2)
    def do_refund():
        barrier.wait()
        return refund(client, order)
    def do_claim():
        barrier.wait()
        return claim(client, identity)
    with ThreadPoolExecutor(max_workers=2) as pool:
        refund_future, claim_future = pool.submit(do_refund), pool.submit(do_claim)
        refunded, task = refund_future.result(), claim_future.result()
    if task:
        assert refunded.status_code == 409
        assert client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()["payment_status"] == "simulated_paid"
    else:
        assert refunded.status_code == 200
        assert client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()["print_status"] == "cancelled"


def test_automatic_mock_refunds_have_separate_records_and_legacy_backfill_is_once(client):
    held, _ = make_order(client, release_mode="on_arrival")
    assert client.post(f"/api/orders/{held['id']}/cancel", headers=STUDENT).status_code == 200
    expiring, _ = make_order(client, release_mode="on_arrival")
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        db.execute("UPDATE orders SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (expiring["id"],))
    assert client.get(f"/api/orders/{expiring['id']}", headers=STUDENT).json()["payment_status"] == "simulated_refunded"
    records = client.get("/api/admin/refunds", headers=ADMIN).json()["refunds"]
    assert {record["source"] for record in records} == {"student_cancel", "expiry"}
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        db.execute("DELETE FROM refunds WHERE order_id=?", (held["id"],))
    for _ in range(2):
        create_app(client.test_storage, admin_token="test-admin-token", agent_token="test-agent-token")
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM refunds WHERE order_id=?", (held["id"],)).fetchone()[0] == 1


def test_nonmock_provider_is_not_locally_closed_confirmed_refunded_or_claimed(client):
    identity = register(client)
    unpaid, _ = make_order(client, paid=False)
    paid, _ = make_order(client)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as db:
        db.execute("UPDATE orders SET payment_provider='wechat',expires_at='2000-01-01T00:00:00+00:00'")
    assert client.get(f"/api/orders/{unpaid['id']}", headers=STUDENT).json()["print_status"] == "awaiting_payment"
    assert client.post(f"/api/orders/{unpaid['id']}/cancel", headers=STUDENT).status_code == 409
    assert client.post(f"/api/orders/{unpaid['id']}/pay-simulated", headers=STUDENT).status_code == 409
    assert refund(client, paid).status_code == 409 and claim(client, identity) is None


def test_restore_revokes_checkout_secret_even_when_unpaid_order_survives(client):
    order, _ = make_order(client, paid=False)
    _, headers = checkout(client, order)
    backup = client.post("/api/admin/maintenance/backups", headers=ADMIN, json={"reason": "验证恢复撤销结账凭据"}).json()
    archive = client.test_storage / "checkout-restore-test.zip"
    archive.write_bytes(client.get(backup["download_url"], headers=ADMIN).content)
    restored = client.test_storage / "restored-checkout-test"
    restore_backup(archive, restored)
    with TestClient(create_app(restored, admin_token="test-admin-token", agent_token="test-agent-token")) as recovered:
        assert recovered.get("/api/checkout", headers=headers).status_code == 410
        detail = recovered.get(f"/api/orders/{order['id']}", headers=STUDENT).json()
        assert detail["payment_status"] == "unpaid" and detail["print_status"] == "awaiting_payment"
