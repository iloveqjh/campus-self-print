import hashlib
import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from backend.app.domain import calculate_price, parse_pages
from backend.app.main import create_app


STUDENT = {"X-Session-Token": "student-session-0123456789"}
OTHER_STUDENT = {"X-Session-Token": "other-session-0123456789"}
ADMIN = {"Authorization": "Bearer test-admin-token"}
AGENT = {"Authorization": "Bearer test-agent-token"}


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, admin_token="test-admin-token", agent_token="test-agent-token")
    with TestClient(app) as result:
        result.test_storage = tmp_path
        yield result


def pdf_bytes(pages=3):
    result = io.BytesIO()
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    writer.write(result)
    return result.getvalue()


def make_quote(client, *, pages="all", copies=2, duplex=True, headers=STUDENT):
    upload = client.post("/api/files", headers=headers, files={"file": ("three-pages.pdf", pdf_bytes(), "application/pdf")})
    assert upload.status_code == 201, upload.text
    quote = client.post("/api/quotes", headers=headers, json={"file_id": upload.json()["id"], "pages": pages, "copies": copies, "duplex": duplex})
    assert quote.status_code == 201, quote.text
    return upload.json(), quote.json()


def make_order(client, *, release_mode="immediate", paid=True, device_id="sim-hp-01"):
    source, quote = make_quote(client)
    response = client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": device_id, "mode": "remote", "release_mode": release_mode})
    assert response.status_code == 201, response.text
    order = response.json()
    if paid:
        response = client.post(f"/api/orders/{order['id']}/pay-simulated", headers=STUDENT)
        assert response.status_code == 200, response.text
        order = response.json()
    return order, quote


def register(client, mode="simulator"):
    result = client.post("/api/agent/register", headers=AGENT,
                         json={"agent_id": "test-agent-" + mode, "name": "测试打印点", "printer_name": "测试设备", "mode": mode})
    assert result.status_code == 200, result.text
    return {"agent_id": result.json()["agent_id"], "device_id": result.json()["device_id"]}


def claim(client, identity):
    response = client.post("/api/agent/tasks/claim", headers=AGENT, json=identity)
    assert response.status_code == 200, response.text
    return response.json()["task"]


def report(client, identity, task, status, *, event_id=None, simulation=True):
    return client.post(f"/api/agent/tasks/{task['id']}/report", headers=AGENT, json={
        "agent_id": identity["agent_id"], "execution_id": task["execution_id"], "lease_token": task["lease_token"],
        "status": status, "event_id": event_id or f"event-{status}-{task['execution_id']}", "simulation": simulation,
    })


def test_odd_duplex_copies_start_on_separate_sheets():
    assert calculate_price(3, 2, True, 15) == {"faces": 6, "sheets": 4, "amount_cents": 90}
    assert calculate_price(3, 2, False, 20)["sheets"] == 6


@pytest.mark.parametrize("value", ["0", "4", "3-1", "1,,2", "1-5", "-1", "1.5"])
def test_bad_page_ranges_are_rejected(value):
    with pytest.raises(ValueError):
        parse_pages(value, 3)


def test_page_selection_keeps_order_without_double_charging():
    assert parse_pages("3,1-2,3", 3) == [2, 0, 1]


def test_full_simulated_workflow_uses_same_pdf_and_idempotent_payment(client):
    identity = register(client)
    order, quote = make_order(client)
    assert quote["faces"] == 6 and quote["sheets"] == 4 and quote["amount_cents"] == 90
    final = client.get(quote["preview_url"], headers=STUDENT)
    assert hashlib.sha256(final.content).hexdigest() == quote["sha256"]
    assert len(PdfReader(io.BytesIO(final.content)).pages) == 3
    assert client.post(f"/api/orders/{order['id']}/pay-simulated", headers=STUDENT).status_code == 200
    task = claim(client, identity)
    assert task["id"] == order["id"]
    assert task["settings"] == {"copies": 2, "duplex": True, "page_range": "all", "paper": "A4"}
    assert client.get(task["download_url"], headers=AGENT).content == final.content
    assert report(client, identity, task, "running").json()["print_status"] == "running"
    response = report(client, identity, task, "completed")
    assert response.json()["print_status"] == "simulated"
    assert report(client, identity, task, "completed").json()["duplicate"] is True
    assert claim(client, identity) is None
    details = client.get(f"/api/orders/{order['id']}", headers=STUDENT).json()
    assert sum(event["type"] == "simulated_payment" for event in details["events"]) == 1


def test_unpaid_and_held_orders_cannot_be_claimed(client):
    identity = register(client)
    make_order(client, paid=False)
    held, _ = make_order(client, release_mode="on_arrival")
    assert claim(client, identity) is None
    assert client.post(f"/api/orders/{held['id']}/release", headers=STUDENT).json()["print_status"] == "queued"
    assert claim(client, identity)["id"] == held["id"]


def test_student_cannot_access_other_students_documents_or_orders(client):
    source, quote = make_quote(client)
    order = client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": "sim-hp-01"}).json()
    assert client.get(source["preview_url"], headers=OTHER_STUDENT).status_code == 404
    assert client.get(quote["preview_url"], headers=OTHER_STUDENT).status_code == 404
    assert client.get(f"/api/orders/{order['id']}", headers=OTHER_STUDENT).status_code == 404
    assert client.post(f"/api/orders/{order['id']}/pay-simulated", headers=OTHER_STUDENT).status_code == 404
    assert client.get("/api/orders", headers=OTHER_STUDENT).json()["orders"] == []
    assert client.get(quote["preview_url"], headers=ADMIN).status_code == 200
    assert client.get("/api/orders").status_code == 401


def test_invalid_pdf_encrypted_pdf_and_selection_are_rejected(client):
    assert client.post("/api/files", headers=STUDENT, files={"file": ("fake.pdf", b"not a PDF")}).status_code == 400
    stream = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.encrypt("password")
    writer.write(stream)
    assert client.post("/api/files", headers=STUDENT, files={"file": ("locked.pdf", stream.getvalue())}).status_code == 400
    source, _ = make_quote(client)
    assert client.post("/api/quotes", headers=STUDENT, json={"file_id": source["id"], "pages": "1-4"}).status_code == 400
    assert client.post("/api/quotes", headers=STUDENT, json={"file_id": source["id"], "copies": 0}).status_code == 422


def test_selection_is_materialized_and_price_snapshot_is_immutable(client):
    source, quote = make_quote(client, pages="3,1", copies=1, duplex=False)
    assert quote["page_count"] == 2 and quote["amount_cents"] == 40
    assert len(PdfReader(io.BytesIO(client.get(quote["preview_url"], headers=STUDENT).content)).pages) == 2
    assert client.put("/api/admin/pricing", headers=ADMIN, json={"simplex_cents": 99, "duplex_cents": 98}).status_code == 200
    order = client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": "sim-hp-01", "amount_cents": 1}).json()
    assert order["amount_cents"] == 40
    duplicate = client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": "sim-hp-01"}).json()
    assert order["id"] == duplicate["id"]


def test_paused_device_stops_new_orders_payment_and_claim(client):
    identity = register(client)
    queued, _ = make_order(client)
    unpaid, quote = make_order(client, paid=False)
    pause = client.post("/api/admin/devices/sim-hp-01/pause", headers=ADMIN, json={"paused": True})
    assert pause.status_code == 200
    assert claim(client, identity) is None
    assert client.post(f"/api/orders/{unpaid['id']}/pay-simulated", headers=STUDENT).status_code == 409
    _, next_quote = make_quote(client)
    assert client.post("/api/orders", headers=STUDENT, json={"quote_id": next_quote["id"], "device_id": "sim-hp-01"}).status_code == 409
    client.post("/api/admin/devices/sim-hp-01/pause", headers=ADMIN, json={"paused": False})
    assert claim(client, identity)["id"] == queued["id"]


def test_claim_is_atomic_for_two_concurrent_pollers(client):
    identity = register(client)
    make_order(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = list(pool.map(lambda _: claim(client, identity), range(2)))
    assert sum(task is not None for task in tasks) == 1


def test_expired_execution_is_never_reissued_and_late_reports_are_audited(client):
    identity = register(client)
    order, _ = make_order(client)
    task = claim(client, identity)
    assert report(client, identity, task, "running").status_code == 200
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE executions SET lease_expires_at='2000-01-01T00:00:00+00:00'")
    assert claim(client, identity) is None
    for status in ("running", "completed", "failed"):
        response = report(client, identity, task, status, event_id="late-" + status)
        assert response.status_code == 200
        assert response.json()["print_status"] == "needs_confirmation"
    detail = client.get(f"/api/admin/orders/{order['id']}", headers=ADMIN).json()
    assert sum(event["type"] == "late_report" for event in detail["events"]) == 3
    resolved = client.post(f"/api/admin/orders/{order['id']}/resolve", headers=ADMIN,
                           json={"outcome": "failed", "reason": "现场核实未出纸，保留记录"})
    assert resolved.json()["print_status"] == "failed"


def test_simulated_payment_cannot_dispatch_to_physical_printer(client):
    identity = register(client, mode="windows")
    _, quote = make_quote(client)
    response = client.post("/api/orders", headers=STUDENT, json={"quote_id": quote["id"], "device_id": identity["device_id"]})
    assert response.status_code == 409
    # A legacy paid task pointed at a real device must also remain undispatched.
    order, _ = make_order(client)
    with sqlite3.connect(client.test_storage / "print.sqlite3") as conn:
        conn.execute("UPDATE orders SET device_id=? WHERE id=?", (identity["device_id"], order["id"]))
    assert claim(client, identity) is None
    assert client.post(f"/api/orders/{order['id']}/pay-simulated", headers=STUDENT).status_code == 409


def test_held_cancellation_only_records_simulated_refund(client):
    held, _ = make_order(client, release_mode="on_arrival")
    result = client.post(f"/api/orders/{held['id']}/cancel", headers=STUDENT).json()
    assert result["print_status"] == "cancelled"
    assert result["payment_status"] == "simulated_refunded"
    assert client.post(f"/api/orders/{held['id']}/release", headers=STUDENT).status_code == 409


def test_admin_and_agent_authentication_required_and_unknown_api_is_404(client):
    assert client.get("/api/admin/overview").status_code == 401
    assert client.post("/api/agent/register", json={"agent_id": "test", "name": "test"}).status_code == 401
    assert client.get("/api/not-a-route").status_code == 404
    assert client.get("/api/health").json()["payment_mode"] == "simulated"


def test_manual_resolution_of_simulator_never_implies_physical_printing(client):
    identity = register(client)
    order, _ = make_order(client)
    task = claim(client, identity)
    assert report(client, identity, task, "needs_confirmation").status_code == 200
    result = client.post(f"/api/admin/orders/{order['id']}/resolve", headers=ADMIN,
                         json={"outcome": "completed", "reason": "已核实模拟执行记录"})
    assert result.json()["print_status"] == "simulated"
    assert result.json()["simulation"] is True
