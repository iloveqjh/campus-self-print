"""Physical dispatch policy tests. No Windows driver or printer runs here."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import io
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from backend.app.main import create_app
from backend.app.maintenance import cleanup, restore_backup
from backend.tests.test_api import ADMIN, AGENT, OTHER_STUDENT, STUDENT, make_quote


TARGET = "test-school-hp-agent"
PHYSICAL_TOKEN = "test-physical-credential-32-characters-or-more"
PHYSICAL = {"Authorization": "Bearer " + PHYSICAL_TOKEN}
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0"


def app_for(storage):
    return create_app(storage, admin_token="test-admin-token", agent_token="test-agent-token")


@pytest.fixture
def physical_environment(monkeypatch):
    monkeypatch.setenv("PRINT_PHYSICAL_TRIAL", "1")
    monkeypatch.setenv("PRINT_TRIAL_AGENT_ID", TARGET)
    monkeypatch.setenv("PRINT_TRIAL_AGENT_TOKEN", PHYSICAL_TOKEN)
    monkeypatch.delenv("WECHAT_PAY_LIVE_ENABLED", raising=False)


@pytest.fixture
def running(tmp_path, physical_environment):
    with TestClient(app_for(tmp_path)) as client:
        yield client, tmp_path


def declare(client, *, agent_id=TARGET, queue="HP exact Windows queue", ready=True, headers=None, mode="windows"):
    return client.post("/api/agent/register", headers=PHYSICAL if headers is None else headers,
        json={"agent_id": agent_id, "name": "学校实体打印点", "printer_name": queue, "mode": mode, "physical_ready": ready})


def heartbeat(client, identity, ready=True):
    return client.post("/api/agent/heartbeat", headers=PHYSICAL, json={**identity, "physical_ready": ready})


def request_trial(client, target, *, pages="1", copies=1, duplex=False, trial_request=None, approval_quote=None,
                  headers=STUDENT, user_agent=BROWSER):
    quote = approval_quote or make_quote(client, pages=pages, copies=copies, duplex=duplex, headers=headers)[1]
    payload = {"quote_id": quote["id"], "device_id": target, "mode": "onsite", "release_mode": "on_arrival", "payment_provider": "trial"}
    if trial_request is not None:
        payload["trial_request"] = trial_request
    response = client.post("/api/orders", headers=headers | {"User-Agent": user_agent}, json=payload)
    return response, quote


def approve(client, order_id, *, headers=ADMIN, decision="approve"):
    return client.post(f"/api/admin/orders/{order_id}/trial-decision", headers=headers,
        json={"decision": decision, "reason": "现场确认打印机和试印范围"})


def seed_legacy_pending(client, storage, target, *, extra=False):
    """Reproduce an awaiting-approval record from before the free-print change."""
    created, quote = request_trial(client, target, pages="all" if extra else "1", copies=2 if extra else 1)
    order_id = created.json()["id"]
    with closing(sqlite3.connect(storage / "print.sqlite3")) as db, db:
        db.execute("DELETE FROM trial_decisions WHERE order_id=?", (order_id,))
        db.execute("DELETE FROM events WHERE order_id=? AND type='trial_auto_approved'", (order_id,))
        db.execute("UPDATE orders SET print_status='awaiting_trial_approval',expires_at=?,trial_request=? WHERE id=?",
                   (quote["expires_at"], int(extra), order_id))
    return order_id, quote


def claim(client, identity, headers=PHYSICAL):
    return client.post("/api/agent/tasks/claim", headers=headers, json=identity)


def report(client, identity, task, status, *, event_id=None, simulated=False, headers=PHYSICAL):
    return client.post(f"/api/agent/tasks/{task['id']}/report", headers=headers,
        json={"agent_id": identity["agent_id"], "execution_id": task["execution_id"], "lease_token": task["lease_token"],
            "status": status, "event_id": event_id or uuid.uuid4().hex, "simulation": simulated})


def test_trial_disabled_by_default_and_same_token_cannot_enable_trial(tmp_path, monkeypatch):
    monkeypatch.delenv("PRINT_PHYSICAL_TRIAL", raising=False)
    monkeypatch.delenv("PRINT_TRIAL_AGENT_ID", raising=False)
    monkeypatch.delenv("PRINT_TRIAL_AGENT_TOKEN", raising=False)
    with TestClient(app_for(tmp_path / "off")) as client:
        physical = declare(client, headers=AGENT).json()
        response, _ = request_trial(client, physical["device_id"])
        assert response.status_code == 409
        assert client.get("/api/physical-trial").json()["reason_code"] == "disabled"
        assert not client.get("/api/devices").json()["devices"][-1]["physical_ready"]
    ordinary = "same-ordinary-and-physical-test-token"
    monkeypatch.setenv("PRINT_PHYSICAL_TRIAL", "1")
    monkeypatch.setenv("PRINT_TRIAL_AGENT_ID", TARGET)
    monkeypatch.setenv("PRINT_TRIAL_AGENT_TOKEN", ordinary)
    with TestClient(create_app(tmp_path / "aliased", admin_token="test-admin-token", agent_token=ordinary)) as client:
        assert client.get("/api/physical-trial").json()["reason_code"] == "unconfigured"


def test_agent_scope_and_visible_availability_are_separate_from_simulator(running):
    client, storage = running
    assert client.get("/api/physical-trial").json()["reason_code"] == "agent_missing"
    assert declare(client, headers=AGENT).status_code == 403
    assert declare(client, agent_id="another-agent").status_code == 403
    assert declare(client, mode="simulator").status_code == 403
    normal = declare(client, agent_id="another-agent", headers=AGENT).json()
    assert claim(client, normal, headers=AGENT).json() == {"task": None}
    target = declare(client, ready=False).json()
    assert target["device_id"] not in ("sim-hp-01", normal["device_id"])
    status = client.get("/api/physical-trial").json()
    assert status["online"] and not status["physical_ready"] and status["reason_code"] == "agent_not_ready"
    assert heartbeat(client, target).status_code == 200
    status = client.get("/api/physical-trial").json()
    assert status["available"] and status["amount_cents"] == 0 and not status["real_payment_available"]
    assert "agent_id" not in status and PHYSICAL_TOKEN not in str(status)
    points = {point["id"]: point for point in client.get("/api/print-points").json()["devices"]}
    assert points[target["device_id"]]["physical_trial_available"]
    assert not points[target["device_id"]]["accepting"]
    assert not points["sim-hp-01"]["physical_trial_available"] and points["sim-hp-01"]["accepting"]
    client.post(f"/api/admin/devices/{target['device_id']}/pause", headers=ADMIN, json={"paused": True})
    assert client.get("/api/physical-trial").json()["reason_code"] == "agent_paused"
    client.post(f"/api/admin/devices/{target['device_id']}/pause", headers=ADMIN, json={"paused": False})
    with closing(sqlite3.connect(storage / "print.sqlite3")) as db, db:
        db.execute("UPDATE devices SET last_seen='2000-01-01T00:00:00+00:00' WHERE id=?", (target["device_id"],))
    assert client.get("/api/physical-trial").json()["reason_code"] == "agent_offline"
    assert claim(client, target).json() == {"task": None}
    assert client.get("/api/physical-trial").json()["reason_code"] == "agent_offline"


def test_physical_orders_require_designated_device_and_available_payment(running):
    client, _ = running
    target = declare(client).json()["device_id"]
    assert request_trial(client, "sim-hp-01")[0].status_code == 409
    _, quote = make_quote(client, pages="1", copies=1)
    for provider in ("simulated", "wechat_native"):
        result = client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": target, "payment_provider": provider})
        assert result.status_code == 409


def test_live_payment_switch_cannot_fall_back_to_free_if_merchant_unready(tmp_path, physical_environment, monkeypatch):
    monkeypatch.setenv("WECHAT_PAY_LIVE_ENABLED", "1")
    monkeypatch.delenv("WECHAT_PAY_PUBLIC_ORIGIN", raising=False)
    with TestClient(app_for(tmp_path)) as client:
        target = declare(client).json()
        status = client.get("/api/physical-trial", headers=STUDENT).json()
        assert status["available"]
        assert status["paid_print_required"]
        assert not status["free_print_available"] and not status["real_payment_available"]
        point = client.get(f"/api/print-points/{target['device_id']}/entry").json()["device"]
        assert point["physical_trial_available"] and not point["free_print_available"]
        denied, quote = request_trial(client, target["device_id"], pages="1-2", copies=2)
        assert denied.status_code == 409 and "付费打印" in denied.json()["detail"]
        paid = client.post("/api/orders", headers=STUDENT, json={
            "quote_id": quote["id"], "device_id": target["device_id"], "payment_provider": "wechat_native",
        })
        assert paid.status_code == 409
        assert client.get("/api/orders", headers=STUDENT).json()["orders"] == []
        assert claim(client, target).json() == {"task": None}


def test_direct_authorization_has_one_physical_lease_and_does_not_claim_output(running):
    client, storage = running
    target = declare(client).json()
    created, quote = request_trial(client, target["device_id"], pages="2")
    assert created.status_code == 201
    order = created.json()
    assert order["print_status"] == "queued" and order["payment_status"] == "not_required"
    assert order["amount_cents"] == 0 and order["release_mode"] == "immediate" and not order["simulation"]
    assert request_trial(client, target["device_id"], approval_quote=quote)[0].json()["id"] == order["id"]
    assert approve(client, order["id"], headers=OTHER_STUDENT).status_code == 401
    paths = ("/pay-simulated", "/checkout-sessions", "/release")
    for suffix in paths:
        assert client.post(f"/api/orders/{order['id']}{suffix}", headers=STUDENT, json={}).status_code == 409
    assert approve(client, order["id"], decision="reject").status_code == 409
    assert claim(client, target, headers=AGENT).status_code == 403
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: claim(client, target).json()["task"], range(2)))
    assert sum(task is not None for task in claims) == 1
    task = next(task for task in claims if task is not None)
    assert task["id"] == order["id"] and task["simulation"] is False and task["settings"]["copies"] == 1
    assert client.get(task["download_url"], headers=AGENT).status_code == 403
    document = client.get(task["download_url"], headers=PHYSICAL)
    assert document.status_code == 200 and hashlib.sha256(document.content).hexdigest() == quote["sha256"]
    assert report(client, target, task, "running", headers=AGENT).status_code == 403
    assert report(client, target, task, "running", simulated=True).status_code == 409
    assert report(client, target, task, "running").json()["print_status"] == "running"
    assert report(client, target, task, "completed").status_code == 409
    assert report(client, target, task, "submitted").json()["print_status"] == "submitted"
    pending = client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()
    assert pending["physical_printing_verified"] is False and pending["print_status"] == "submitted"
    assert client.post(f"/api/admin/orders/{order['id']}/resolve", headers=ADMIN,
        json={"outcome": "completed", "reason": "现场查看纸张一份已经输出"}).json()["print_status"] == "completed"
    assert claim(client, target).json() == {"task": None}
    assert client.post(f"/api/admin/orders/{order['id']}/reprint", headers=ADMIN,
        json={"reason": "试印不得借旧单补打", "idempotency_key": uuid.uuid4().hex}).status_code == 409
    assert client.post(f"/api/admin/orders/{order['id']}/refund-simulated", headers=ADMIN,
        json={"reason": "试印没有收取费用", "idempotency_key": uuid.uuid4().hex}).status_code == 409
    with closing(sqlite3.connect(storage / "print.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM executions WHERE task_id=?", (order["id"],)).fetchone()[0] == 1
        assert db.execute("SELECT actor FROM events WHERE order_id=? AND type='trial_auto_approved'", (order["id"],)).fetchall() == [("system",)]


def test_same_visitor_distinct_orders_queue_successively_and_cleanup(tmp_path, physical_environment, monkeypatch):
    # An upgraded installation can still carry either value of this unused flag.
    monkeypatch.setenv("PRINT_TRIAL_AUTO_RELEASE", "0")
    with TestClient(app_for(tmp_path)) as client:
        target = declare(client).json()
        status = client.get("/api/physical-trial", headers=STUDENT).json()
        assert not status["paid_print_required"]
        assert status["available"] and status["free_print_available"] and not status["real_payment_available"]
        assert status["browser_allowed"] and not status["wechat_only"] and not status["approval_required"]
        assert status["browser_block_reason"] is None and not status["daily_limit_used"]
        assert "daily_limit" not in status and "max_auto_sheets" not in status
        assert status["max_pages"] == 500 and status["max_copies"] == 100

        first, first_quote = request_trial(client, target["device_id"], pages="all", copies=2)
        second, second_quote = request_trial(client, target["device_id"], pages="2-3", copies=3, duplex=True)
        assert first.status_code == second.status_code == 201
        assert first.json()["id"] != second.json()["id"]
        for order, quote, copies, duplex, pages, sheets in (
            (first.json(), first_quote, 2, False, 3, 6),
            (second.json(), second_quote, 3, True, 2, 3),
        ):
            assert order["print_status"] == "queued" and order["amount_cents"] == 0
            assert order["expires_at"] is None and order["sheets"] == sheets
            assert order["payment_status"] == "not_required" and order["trial_request"] is False
            task = claim(client, target).json()["task"]
            assert task["id"] == order["id"]
            assert task["settings"] == {"copies": copies, "duplex": duplex, "page_range": "all", "paper": "A4"}
            document = client.get(task["download_url"], headers=PHYSICAL)
            assert document.status_code == 200 and len(PdfReader(io.BytesIO(document.content)).pages) == pages
            assert hashlib.sha256(document.content).hexdigest() == quote["sha256"]
            assert report(client, target, task, "running").json()["print_status"] == "running"
            assert claim(client, target).json() == {"task": None}
            assert report(client, target, task, "submitted").json()["print_status"] == "submitted"
            current = client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()
            assert current["print_status"] == "submitted" and current["physical_printing_verified"] is False
        assert claim(client, target).json() == {"task": None}
        assert client.get("/api/physical-trial", headers=STUDENT).json()["daily_limit_used"] is False

        too_many = client.post("/api/quotes", headers=STUDENT, json={"file_id": first_quote["final_file_id"], "copies": 101})
        assert too_many.status_code == 422

        database = tmp_path / "print.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE files SET created_at='2000-01-01T00:00:00+00:00'")
            db.execute("UPDATE quotes SET expires_at='2000-01-01T00:00:00+00:00'")
            db.execute("UPDATE orders SET updated_at='2000-01-01T00:00:00+00:00'")
        preview = cleanup(tmp_path, database)
        assert preview["eligible_count"] == 4 and preview["protected_count"] == 0


@pytest.mark.parametrize("user_agent", [
    "Mozilla/5.0 (Linux; Android 15) Mobile Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Safari/604.1",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MicroMessenger/8.0 WindowsWechat",
    "",
])
def test_ordinary_clients_and_older_request_shape_can_submit(running, user_agent):
    client, _ = running
    target = declare(client).json()["device_id"]
    created, quote = request_trial(client, target, pages="1-2", copies=2, trial_request=True, user_agent=user_agent)
    assert created.status_code == 201
    order = created.json()
    assert order["print_status"] == "queued" and order["trial_request"] is False

    def repeat(_):
        response, _ = request_trial(client, target, approval_quote=quote, user_agent=user_agent)
        assert response.status_code == 201
        return response.json()["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(repeat, range(2))) == [order["id"], order["id"]]


def test_uncertain_execution_blocks_next_job_until_resolved(running):
    client, _ = running
    target = declare(client).json()
    first, _ = request_trial(client, target["device_id"])
    task = claim(client, target).json()["task"]
    assert task["id"] == first.json()["id"]
    assert report(client, target, task, "running").json()["print_status"] == "running"
    assert report(client, target, task, "needs_confirmation").json()["print_status"] == "needs_confirmation"

    next_order, _ = request_trial(client, target["device_id"], pages="all", copies=3)
    assert next_order.status_code == 201
    assert claim(client, target).json() == {"task": None}
    resolved = client.post(f"/api/admin/orders/{task['id']}/resolve", headers=ADMIN,
        json={"outcome": "failed", "reason": "实际提交结果不明，已关闭任务"})
    assert resolved.json()["print_status"] == "failed"
    assert claim(client, target).json()["task"]["id"] == next_order.json()["id"]


def test_legacy_pending_orders_stay_pending_and_keep_existing_decisions(tmp_path, physical_environment):
    with TestClient(app_for(tmp_path)) as client:
        target = declare(client).json()
        denied, _ = seed_legacy_pending(client, tmp_path, target["device_id"])
        extra, quote = seed_legacy_pending(client, tmp_path, target["device_id"], extra=True)

    with TestClient(app_for(tmp_path)) as client:
        assert declare(client).json()["device_id"] == target["device_id"]
        assert claim(client, target).json() == {"task": None}
        for order_id in (denied, extra):
            current = client.get(f"/api/orders/{order_id}", headers=STUDENT).json()
            assert current["print_status"] == "awaiting_trial_approval"
        assert request_trial(client, target["device_id"], approval_quote=quote)[0].json()["id"] == extra
        assert approve(client, denied, decision="reject").json()["print_status"] == "cancelled"
        assert approve(client, extra, headers=STUDENT).status_code == 401
        approved = approve(client, extra).json()
        assert approved["print_status"] == "queued" and approved["trial_request"]
        assert approve(client, extra).status_code == 200
        task = claim(client, target).json()["task"]
        assert task["id"] == extra and task["settings"]["copies"] == 2


def test_pause_after_claim_prevents_submission_and_late_report_cannot_unblock(running):
    client, _ = running
    target = declare(client).json()
    order = request_trial(client, target["device_id"])[0].json()
    task = claim(client, target).json()["task"]
    assert task["id"] == order["id"]
    client.post(f"/api/admin/devices/{target['device_id']}/pause", headers=ADMIN, json={"paused": True})
    assert client.get(task["download_url"], headers=PHYSICAL).status_code == 409
    rejected = report(client, target, task, "running")
    assert rejected.status_code == 200 and rejected.json()["print_status"] == "needs_confirmation"
    client.post(f"/api/admin/devices/{target['device_id']}/pause", headers=ADMIN, json={"paused": False})
    assert report(client, target, task, "submitted").json()["print_status"] == "needs_confirmation"
    assert claim(client, target).json() == {"task": None}


def test_legacy_approval_stays_bound_to_windows_queue_and_honors_deadline(running):
    client, storage = running
    target = declare(client).json()
    order, _ = seed_legacy_pending(client, storage, target["device_id"])
    assert approve(client, order).status_code == 200
    with closing(sqlite3.connect(storage / "print.sqlite3")) as db, db:
        db.execute("UPDATE orders SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (order,))
    assert claim(client, target).json() == {"task": None}
    assert client.get(f"/api/orders/{order}", headers=STUDENT).json()["print_status"] == "expired"
    unapproved, _ = seed_legacy_pending(client, storage, target["device_id"])
    direct, _ = request_trial(client, target["device_id"])
    declare(client, queue="Different Windows queue")
    assert approve(client, unapproved).status_code == 409
    assert approve(client, unapproved, decision="reject").json()["print_status"] == "cancelled"
    assert claim(client, target).json() == {"task": None}
    current = client.get(f"/api/orders/{direct.json()['id']}", headers=STUDENT).json()
    assert current["print_status"] == "needs_confirmation"


def test_cancellation_stops_unclaimed_free_order(running):
    client, _ = running
    target = declare(client).json()
    order = request_trial(client, target["device_id"])[0].json()
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=STUDENT).json()["print_status"] == "cancelled"
    assert claim(client, target).json() == {"task": None}


def test_restore_cancels_pending_trial_and_marks_inflight_ambiguous(running):
    client, storage = running
    target = declare(client).json()
    running_order = request_trial(client, target["device_id"])[0].json()
    task = claim(client, target).json()["task"]
    assert report(client, target, task, "running").json()["print_status"] == "running"
    queued = request_trial(client, target["device_id"])[0].json()
    pending, _ = seed_legacy_pending(client, storage, target["device_id"])
    backup = client.post("/api/admin/maintenance/backups", headers=ADMIN, json={"reason": "验证实体试印恢复安全"}).json()
    archive = storage / "restore-trial-test.zip"
    archive.write_bytes(client.get(backup["download_url"], headers=ADMIN).content)
    restored = storage / "restored"
    restore_backup(archive, restored)
    with TestClient(app_for(restored)) as restored_client:
        for order_id in (queued["id"], pending):
            current = restored_client.get(f"/api/orders/{order_id}", headers=STUDENT).json()
            assert current["print_status"] == "cancelled"
        current = restored_client.get(f"/api/orders/{running_order['id']}", headers=STUDENT).json()
        assert current["print_status"] == "needs_confirmation"
        assert restored_client.get("/api/physical-trial").json()["available"] is False


def test_lan_address_is_runtime_fallback_and_not_persisted(running, monkeypatch):
    client, _ = running
    monkeypatch.setenv("PRINT_LAN_BASE_URL", "http://192.168.1.20:8010/")
    deployment = client.get("/api/admin/deployment", headers=ADMIN).json()
    assert deployment["public_base_url"] == "" and deployment["effective_base_url"] == "http://192.168.1.20:8010"
    assert deployment["address_source"] == "lan"
    assert client.get("/api/print-points/sim-hp-01/entry").json()["entry_url"] == "http://192.168.1.20:8010/?device=sim-hp-01"
    configure = client.put("/api/admin/deployment", headers=ADMIN, json={"public_base_url": "https://print.example.edu/"}).json()
    assert configure["effective_base_url"] == "https://print.example.edu" and configure["address_source"] == "configured"
    monkeypatch.setenv("PRINT_LAN_BASE_URL", "https://untrusted.example.edu")
    configure = client.put("/api/admin/deployment", headers=ADMIN, json={"public_base_url": ""}).json()
    assert configure["effective_base_url"] == "" and configure["address_source"] == "none"
    assert client.get("/api/print-points/sim-hp-01/entry").json()["entry_url"] is None
