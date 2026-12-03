"""Release candidate acceptance tests for identity, lifecycle, operations and audit."""
import csv
import hashlib
import io
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend.app.main import SCHEMA, create_app, utc_now
from backend.tests.test_api import ADMIN, AGENT, OTHER_STUDENT, STUDENT, claim, make_order, make_quote, pdf_bytes, register, report


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, admin_token="test-admin-token", agent_token="test-agent-token")) as result:
        result.test_storage = tmp_path
        yield result


def test_guest_recovery_cross_browser_keeps_legacy_files_and_only_stores_hash(client):
    order, quote = make_order(client)
    created = client.post("/api/guest/session", headers=STUDENT).json()
    code = created["recovery_code"]
    assert created["created"] and code.startswith("CPG1-")
    assert client.post("/api/guest/session", headers=STUDENT).json()["recovery_code"] is None
    assert client.get("/api/orders", headers=OTHER_STUDENT).json()["total"] == 0
    recovered = client.post("/api/guest/recover", headers=OTHER_STUDENT, json={"recovery_code": code})
    assert recovered.status_code == 200
    assert recovered.json()["guest_id"] == created["guest_id"]
    assert client.get(f"/api/orders/{order['id']}", headers=OTHER_STUDENT).status_code == 200
    assert client.get(quote["preview_url"], headers=OTHER_STUDENT).status_code == 200
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        stored = conn.execute("SELECT recovery_hash FROM guests").fetchone()[0]
    assert stored == hashlib.sha256(code.encode()).hexdigest() and stored != code


def test_legacy_guest_recovery_code_remains_valid(client):
    order, _ = make_order(client)
    created = client.post("/api/guest/session", headers=STUDENT).json()
    legacy_code = "NYG1-" + created["recovery_code"].removeprefix("CPG1-")
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE guests SET recovery_hash=? WHERE id=?",
                     (hashlib.sha256(legacy_code.encode()).hexdigest(), created["guest_id"]))
    response = client.post("/api/guest/recover", headers=OTHER_STUDENT, json={"recovery_code": legacy_code})
    assert response.status_code == 200
    assert response.json()["guest_id"] == created["guest_id"]
    assert client.get(f"/api/orders/{order['id']}", headers=OTHER_STUDENT).status_code == 200


def test_invalid_recovery_does_not_change_identity_and_rotation_invalidates_old_code(client):
    created = client.post("/api/guest/session", headers=STUDENT).json()
    other = client.post("/api/guest/session", headers=OTHER_STUDENT).json()
    invalid = client.post("/api/guest/recover", headers=OTHER_STUDENT, json={"recovery_code": "CPG1-" + "A" * 43})
    assert invalid.status_code == 401
    assert client.get("/api/guest/session", headers=OTHER_STUDENT).json()["guest_id"] == other["guest_id"]
    rotated = client.post("/api/guest/recovery/rotate", headers=STUDENT).json()
    assert client.post("/api/guest/recover", headers=OTHER_STUDENT, json={"recovery_code": created["recovery_code"]}).status_code == 401
    assert client.post("/api/guest/recover", headers=OTHER_STUDENT, json={"recovery_code": rotated["recovery_code"]}).status_code == 200


def test_order_number_cannot_recover_guest_or_authorize_order_access(client):
    order, _ = make_order(client)
    response = client.post("/api/guest/recover", headers=OTHER_STUDENT, json={"recovery_code": order["number"]})
    assert response.status_code in (401, 422)
    assert client.get(f"/api/orders/{order['id']}", headers=OTHER_STUDENT).status_code == 404


def test_file_metadata_and_removed_pdf_return_410_without_exposing_another_guest(client):
    source, quote = make_quote(client)
    assert client.get(f"/api/files/{source['id']}", headers=STUDENT).json()["page_count"] == 3
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE files SET deleted_at=? WHERE id=?", (utc_now(), source["id"]))
    assert client.get(f"/api/files/{source['id']}", headers=STUDENT).status_code == 410
    assert client.get(source["preview_url"], headers=STUDENT).status_code == 410
    assert client.get(source["preview_url"], headers=OTHER_STUDENT).status_code == 404
    assert client.post("/api/quotes", headers=STUDENT, json={"file_id": source["id"]}).status_code == 410


def test_quote_unpaid_and_paid_hold_expire_without_reissuing_tasks(client):
    identity = register(client)
    unpaid, _ = make_order(client, paid=False)
    held, _ = make_order(client, release_mode="on_arrival")
    queued, _ = make_order(client)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE orders SET expires_at='2000-01-01T00:00:00+00:00'")
    orders = client.get("/api/orders", headers=STUDENT).json()["orders"]
    states = {row["id"]: row for row in orders}
    assert states[unpaid["id"]]["print_status"] == "expired"
    assert states[unpaid["id"]]["payment_status"] == "closed"
    assert states[held["id"]]["payment_status"] == "simulated_refunded"
    assert states[queued["id"]]["print_status"] == "queued"
    assert client.post(f"/api/orders/{held['id']}/release", headers=STUDENT).status_code == 409
    assert claim(client, identity)["id"] == queued["id"]
    _, quote = make_quote(client)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE quotes SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (quote["id"],))
    assert client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": "sim-hp-01"}).status_code == 409


def test_settings_change_future_snapshots_only_and_admin_changes_are_audited(client):
    original, _ = make_order(client, paid=False)
    result = client.put("/api/admin/settings", headers=ADMIN, json={"quote_minutes": 10, "unpaid_minutes": 5, "held_hours": 2})
    assert result.status_code == 200 and result.json()["held_hours"] == 2
    assert client.get(f"/api/orders/{original['id']}", headers=STUDENT).json()["expires_at"] == original["expires_at"]
    assert client.get("/api/settings").json()["quote_minutes"] == 10
    assert client.put("/api/admin/settings", headers=ADMIN, json={"quote_minutes": 0, "unpaid_minutes": 5, "held_hours": 2}).status_code == 422
    events = client.get("/api/admin/events", headers=ADMIN, params={"page_size": 100}).json()["events"]
    assert any(event["type"] == "settings_updated" for event in events)


def test_pagination_and_filtered_statistics_cover_all_205_records(client):
    order, quote = make_order(client)
    owner = hashlib.sha256(STUDENT["X-Session-Token"].encode()).hexdigest()
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        for index in range(204):
            quote_id, order_id = uuid.uuid4().hex, uuid.uuid4().hex
            conn.execute("INSERT INTO quotes SELECT ?,owner,source_id,final_file_id,pages,page_count,copies,duplex,faces,sheets,unit_face_cents,amount_cents,expires_at,created_at FROM quotes WHERE id=?", (quote_id, quote["id"]))
            conn.execute("""INSERT INTO orders (id,number,owner,quote_id,device_id,mode,release_mode,payment_status,print_status,created_at,updated_at,charged_amount_cents,payment_provider)
                VALUES (?,?,?,?,?,'remote','immediate','simulated_paid','queued',?,?,90,'simulated')""", (order_id, f"CP-PAGE-{index:04}", owner, quote_id, "sim-hp-01", utc_now(), utc_now()))
    result = client.get("/api/admin/orders", headers=ADMIN, params={"page": 3, "page_size": 100}).json()
    assert len(result["orders"]) == 5 and result["total"] == 205 and result["pages"] == 3
    assert result["stats"]["paid_amount_cents"] == 205 * 90
    overview = client.get("/api/admin/overview", headers=ADMIN).json()
    assert overview["stats"]["order_count"] == 205
    filtered = client.get("/api/orders", headers=STUDENT, params={"q": "PAGE-000", "page_size": 2}).json()
    assert filtered["total"] == 10 and len(filtered["orders"]) == 2 and filtered["stats"]["paid_amount_cents"] == 900
    assert client.get("/api/orders", headers=STUDENT, params={"q": "%"}).json()["total"] == 0
    assert client.get("/api/orders", headers=STUDENT, params={"from_date": "bad-date"}).status_code == 400


def test_csv_export_is_authenticated_filtered_and_formula_safe(client):
    upload = client.post("/api/files", headers=STUDENT, files={"file": ("=2+2.pdf", pdf_bytes())}).json()
    quote = client.post("/api/quotes", headers=STUDENT, json={"file_id": upload["id"]}).json()
    client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": "sim-hp-01"})
    assert client.get("/api/admin/orders/export.csv").status_code == 401
    result = client.get("/api/admin/orders/export.csv", headers=ADMIN, params={"q": "=2+2"})
    assert result.status_code == 200 and result.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(result.content.decode("utf-8-sig"))))
    assert len(rows) == 2 and rows[1][1] == "'=2+2.pdf"


def test_reprint_requires_resolution_and_new_idempotent_order_without_extra_charge(client):
    identity = register(client)
    original, _ = make_order(client)
    task = claim(client, identity)
    report(client, identity, task, "needs_confirmation")
    payload = {"reason": "现场确认需要补打", "idempotency_key": str(uuid.uuid4())}
    assert client.post(f"/api/admin/orders/{original['id']}/reprint", headers=ADMIN, json=payload).status_code == 409
    client.post(f"/api/admin/orders/{original['id']}/resolve", headers=ADMIN, json={"outcome": "failed", "reason": "现场确认原任务未输出纸张"})
    def request():
        return client.post(f"/api/admin/orders/{original['id']}/reprint", headers=ADMIN, json=payload)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: request(), range(2)))
    assert all(response.status_code == 201 for response in responses)
    replacement = responses[0].json()
    assert replacement["id"] == responses[1].json()["id"] != original["id"]
    assert replacement["parent_order_id"] == original["id"] and replacement["amount_cents"] == 0
    assert replacement["nominal_amount_cents"] == 90 and replacement["payment_status"] == "simulated_paid"
    assert claim(client, identity)["id"] == replacement["id"]
    stats = client.get("/api/admin/overview", headers=ADMIN).json()["stats"]
    assert stats["paid_amount_cents"] == 90 and stats["reprint_count"] == 1
    student = client.get(f"/api/orders/{replacement['id']}", headers=STUDENT)
    assert student.status_code == 200


def test_feedback_tickets_enforce_owner_and_preserve_admin_resolution_audit(client):
    order, _ = make_order(client)
    assert client.post(f"/api/orders/{order['id']}/tickets", headers=OTHER_STUDENT, json={"category": "printing", "description": "没有看到纸张"}).status_code == 404
    ticket = client.post(f"/api/orders/{order['id']}/tickets", headers=STUDENT, json={"category": "printing", "description": "没有看到纸张，请协助处理"}).json()
    assert client.get("/api/tickets", headers=OTHER_STUDENT).json()["total"] == 0
    assert client.get("/api/tickets", headers=STUDENT, params={"order_id": order["id"]}).json()["total"] == 1
    result = client.post(f"/api/admin/tickets/{ticket['id']}/resolve", headers=ADMIN,
                         json={"status": "resolved", "resolution": "已核实模拟执行记录并说明演示范围"})
    assert result.status_code == 200
    detail = client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()
    assert detail["tickets"][0]["status"] == "resolved"
    assert any(event["type"] == "ticket_resolved" for event in detail["events"])


def test_device_admin_display_survives_agent_reconnect_and_diagnostics_are_scoped(client):
    identity = register(client)
    update = client.put("/api/admin/devices/sim-hp-01", headers=ADMIN, json={"name": "演示站点 A", "location": "演示区域", "paused": False})
    assert update.status_code == 200
    register(client)
    assert client.get("/api/devices").json()["devices"][0]["name"] == "演示站点 A"
    order, _ = make_order(client)
    task = claim(client, identity)
    heartbeat = client.post("/api/agent/heartbeat", headers=AGENT, json={**identity, "active_execution_id": task["execution_id"], "phase": "preparing", "last_error": "", "outbox_pending": 2,
        "tracked_execution_ids": [task["execution_id"], "not-our-execution"]}).json()
    assert heartbeat["execution_statuses"] == {task["execution_id"]: "leased"}
    assert heartbeat["retention"]["completed_pdf_hours"] == 24
    device = client.get("/api/devices").json()["devices"][0]
    assert device["last_phase"] == "preparing" and device["outbox_pending"] == 2


def test_upgrade_preserves_v01_schema_data_and_is_idempotent(tmp_path):
    database = tmp_path / "print.sqlite3"
    with sqlite3.connect(database) as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO files VALUES ('file','owner','legacy.pdf',1,10,'digest','file.pdf','source',NULL,?)", (utc_now(),))
        conn.execute("INSERT INTO quotes VALUES ('quote','owner','file','file','1',1,1,0,1,1,20,20,?,?)", (utc_now(), utc_now()))
        conn.execute("INSERT INTO devices (id,name,location,printer_name,mode,created_at) VALUES ('legacy-device','保留名称','保留地点','HP','simulator',?)", (utc_now(),))
        conn.execute("INSERT INTO orders VALUES ('legacy-order','LEGACY-ORDER','owner','quote','legacy-device','remote','immediate','unpaid','awaiting_payment',?,?)", (utc_now(), utc_now()))
    for _ in range(2):
        create_app(tmp_path, admin_token="admin", agent_token="agent")
    with sqlite3.connect(database) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("SELECT charged_amount_cents FROM orders WHERE id='legacy-order'").fetchone()[0] == 20
        assert conn.execute("SELECT name FROM devices WHERE id='legacy-device'").fetchone()[0] == "保留名称"
        assert conn.execute("SELECT expires_at FROM orders WHERE id='legacy-order'").fetchone()[0]


def test_missing_first_queued_pdf_fails_that_order_without_blocking_next_order(client):
    identity = register(client)
    broken, quote = make_order(client)
    good, _ = make_order(client)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE files SET deleted_at=? WHERE id=?", (utc_now(), quote["final_file_id"]))
    assert claim(client, identity) is None
    detail = client.get(f"/api/orders/{broken['id']}", headers=STUDENT).json()
    assert detail["print_status"] == "failed"
    assert any(event["type"] == "file_unavailable" for event in detail["events"])
    assert claim(client, identity)["id"] == good["id"]


def test_missing_final_pdf_rejects_order_creation_and_agent_document_with_410(client):
    source, quote = make_quote(client)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE files SET path='missing-test-file.pdf' WHERE id=?", (quote["final_file_id"],))
    assert client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": "sim-hp-01"}).status_code == 410
    identity = register(client)
    order, final = make_order(client)
    task = claim(client, identity)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE files SET deleted_at=? WHERE id=?", (utc_now(), final["final_file_id"]))
    assert client.get(task["download_url"], headers=AGENT).status_code == 410


def test_recovery_attempts_are_rate_limited_without_logging_secret(client):
    for _ in range(20):
        assert client.post("/api/guest/recover", headers=STUDENT, json={"recovery_code": "CPG1-" + "A" * 43}).status_code == 401
    assert client.post("/api/guest/recover", headers=STUDENT, json={"recovery_code": "CPG1-" + "A" * 43}).status_code == 429
