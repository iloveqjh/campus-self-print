import json
import sqlite3

from fastapi.testclient import TestClient

from backend.app import wechat_mini_login
from backend.app.main import create_app
from backend.tests.test_api import make_order
from backend.tests.test_physical_trial import app_for, claim, declare, physical_environment, report, request_trial


ROOT = "/api/mini/admin"


def login(client, code):
    response = client.post("/api/mini/wechat/session", json={"code": code})
    assert response.status_code == 200, response.text
    return {"X-Session-Token": response.json()["token"]}


def test_wechat_teacher_grant_scope_privacy_and_immediate_revocation(tmp_path, monkeypatch):
    # Seed historical orders using the ordinary student flow, before enabling school login.
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "0")
    monkeypatch.setenv("WECHAT_PAY_LIVE_ENABLED", "0")
    with TestClient(create_app(tmp_path)) as previous:
        queued, quote = make_order(previous)
        attention, _ = make_order(previous)
    with sqlite3.connect(tmp_path / "print.sqlite3") as db:
        db.execute("UPDATE orders SET print_status='submitted' WHERE id=?", (attention["id"],))

    bridge = "school-uses-this-only-on-its-server-12345"
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "1")
    monkeypatch.setenv("PRINT_HOST_BRIDGE_TOKEN", bridge)
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_ID", "wx0123456789abcdef")
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_SECRET", "only-for-the-test")
    monkeypatch.setattr(wechat_mini_login, "exchange_code", lambda app_id, secret, code: "openid-" + code)
    app = create_app(tmp_path, admin_token="browser-admin-test")
    permissions = tmp_path / "mini-admin-accounts.txt"
    with TestClient(app, base_url="https://school.example") as client:
        teacher, student = login(client, "teacher"), login(client, "student")
        assert client.get(ROOT + "/access", headers=teacher).json() == {"allowed": False}
        access = client.get(ROOT + "/access?pair=1", headers=teacher)
        assert access.status_code == 200 and access.headers["cache-control"] == "no-store"
        code = access.json()["pairing_code"]
        assert not access.json()["allowed"] and "openid" not in code
        assert code != client.get(ROOT + "/access?pair=1", headers=student).json()["pairing_code"]
        assert client.get(ROOT + "/overview", headers=teacher).status_code == 403
        assert client.get(ROOT + "/access", headers={"Authorization": "Bearer browser-admin-test"}).status_code == 401

        # The allowlist holds public identifiers, none of which can authenticate a request.
        permissions.write_text(code + "\n", encoding="utf-8-sig")
        assert client.get(ROOT + "/access?pair=1", headers=login(client, "teacher")).json() == {"allowed": True, "pairing_code": code}
        assert client.get(ROOT + "/access", headers={"X-Session-Token": code}).status_code == 401
        host = client.post("/api/mini/host/session", headers={"Authorization": "Bearer " + bridge}, json={"subject": code})
        assert host.status_code == 200
        assert client.get(ROOT + "/access", headers={"X-Session-Token": host.json()["token"]}).status_code == 403

        for path in ("/overview", "/orders", "/orders/" + attention["id"]):
            assert client.get(ROOT + path, headers=student).status_code == 403
            assert client.get(ROOT + path).status_code == 401
        overview = client.get(ROOT + "/overview", headers=teacher).json()
        assert (overview["queued_count"], overview["attention_count"]) == (1, 1)
        assert set(overview["devices"][0]) == {"id", "name", "location", "mode", "online", "paused", "status", "queue_count"}
        filtered = client.get(ROOT + "/orders", headers=teacher, params={"status": "attention", "q": attention["number"]}).json()
        assert (filtered["total"], filtered["pages"]) == (1, 1)
        detail_url = ROOT + "/orders/" + attention["id"]
        detail = client.get(detail_url, headers=teacher).json()
        row = filtered["orders"][0]
        assert {key: detail[key] for key in row} == row and detail["print_status"] == "submitted"
        assert set(row) == {"id", "number", "device_id", "device_name", "print_status", "updated_at", "created_at",
                            "page_count", "copies", "duplex", "sheets", "feedback"}
        assert row["feedback"] is None
        assert set(detail) == set(row) | {"simulation", "can_confirm_failed", "can_confirm_completed"}
        assert client.get(ROOT + "/orders", headers=teacher, params={"q": "three-pages.pdf"}).json()["total"] == 0
        assert client.get(ROOT + "/orders", headers=teacher, params={"page": 2, "page_size": 1}).json()["pages"] == 2
        narrowed = client.get(ROOT + "/orders", headers=teacher, params={"page": 2, "page_size": 1, "status": "attention"}).json()
        assert (narrowed["page"], narrowed["pages"], narrowed["orders"][0]["id"]) == (1, 1, attention["id"])
        empty = client.get(ROOT + "/orders", headers=teacher, params={"page": 2, "q": "no-such-order"}).json()
        assert (empty["page"], empty["pages"], empty["orders"]) == (1, 0, [])
        assert client.get(ROOT + "/orders/not-found", headers=teacher).status_code == 404
        assert client.get(quote["preview_url"], headers=teacher).status_code == 404
        assert client.get("/api/admin/orders", headers=teacher).status_code == 401
        assert client.post("/api/admin/orders/" + queued["id"] + "/refund-simulated", headers=teacher,
                           json={"reason": "无付款管理权限"}).status_code == 401
        path = ROOT + "/devices/" + queued["device_id"] + "/pause"
        assert client.post(path, headers=student, json={"paused": True}).status_code == 403
        for _ in range(2):
            assert client.post(path, headers=teacher, json={"paused": True}).json() == {"id": queued["device_id"], "paused": True}
        assert client.get(ROOT + "/overview", headers=teacher).json()["devices"][0]["paused"]
        assert client.post(path, headers=teacher, json={"paused": False}).json()["paused"] is False
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            audit = db.execute("SELECT type,metadata FROM events WHERE actor='mini_admin' ORDER BY rowid").fetchall()
            assert [row[0] for row in audit] == ["device_paused", "device_resumed"]
            assert all(json.loads(row[1]) == {"account_key": code, "device_id": queued["device_id"]} for row in audit)
            assert db.execute("SELECT print_status,payment_status FROM orders WHERE id=?", (queued["id"],)).fetchone() == ("queued", "simulated_paid")

        permissions.unlink()
        assert not client.get(ROOT + "/access", headers=teacher).json()["allowed"]
        assert client.get(detail_url, headers=teacher).status_code == 403
        assert client.post(path, headers=teacher, json={"paused": True}).status_code == 403
        permissions.write_text(code, encoding="utf-8")
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            db.execute("UPDATE mini_host_sessions SET expires_at='2000-01-01'")
        assert client.get(ROOT + "/access", headers=teacher).status_code == 401
        assert client.post(path, headers=teacher, json={"paused": True}).status_code == 401


def test_teacher_physical_confirmation_requires_evidence_and_keeps_payment_and_dispatch_unchanged(tmp_path, monkeypatch, physical_environment):
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "0")
    with TestClient(app_for(tmp_path)) as old_web:
        target = declare(old_web).json()
        created, _ = request_trial(old_web, target["device_id"])
        assert created.status_code == 201
        task = claim(old_web, target).json()["task"]
        assert report(old_web, target, task, "running").status_code == 200
        assert report(old_web, target, task, "submitted").status_code == 200
        other, _ = request_trial(old_web, target["device_id"])
        assert other.status_code == 201
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "1")
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_ID", "wx0123456789abcdef")
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_SECRET", "test-secret")
    monkeypatch.setattr(wechat_mini_login, "exchange_code", lambda *args: "openid-" + args[-1])
    with TestClient(app_for(tmp_path), base_url="https://school.example") as client:
        teacher, student = login(client, "t"), login(client, "s")
        pairing = client.get(ROOT + "/access?pair=1", headers=teacher).json()["pairing_code"]
        (tmp_path / "mini-admin-accounts.txt").write_text(pairing, "utf-8")
        url = ROOT + "/orders/" + task["id"]
        assert client.get(url, headers=teacher).json()["can_confirm_completed"]
        field = {"outcome": "completed", "reason": "现场确认已经出纸"}
        assert client.post(url + "/resolve", headers=student, json=field).status_code == 403
        assert client.post(url + "/resolve", headers=teacher, json={**field, "reason": "   "}).status_code == 400
        assert client.post(url + "/resolve", headers=teacher, json={**field, "outcome": "queued"}).status_code == 422
        no_evidence = ROOT + "/orders/" + other.json()["id"]
        assert client.post(no_evidence + "/resolve", headers=teacher, json=field).status_code == 409
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            db.execute("UPDATE orders SET print_status='failed' WHERE id=?", (other.json()["id"],))
        no_evidence_view = client.get(no_evidence, headers=teacher).json()
        assert no_evidence_view["can_confirm_failed"] and not no_evidence_view["can_confirm_completed"]
        assert client.post(no_evidence + "/resolve", headers=teacher, json=field).status_code == 409
        for _ in range(2):
            resolved = client.post(url + "/resolve", headers=teacher, json=field)
            assert resolved.status_code == 200 and resolved.json()["print_status"] == "completed"
            assert not resolved.json()["simulation"] and not resolved.json()["can_confirm_failed"]
            failed = client.post(no_evidence + "/resolve", headers=teacher, json={"outcome": "failed", "reason": "现场未出纸"})
            assert failed.status_code == 200 and not failed.json()["can_confirm_completed"]
        assert client.post(url + "/resolve", headers=teacher, json={**field, "outcome": "failed"}).status_code == 409
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            payments = db.execute("SELECT DISTINCT payment_status,charged_amount_cents FROM orders").fetchall()
            assert payments == [("not_required", 0)]
            assert db.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM events WHERE type='mini_admin_resolution' AND order_id IS NULL").fetchone()[0] == 2
            order_events = db.execute("SELECT metadata FROM events WHERE type='manual_resolution'").fetchall()
            assert len(order_events) == 2 and all(pairing not in metadata for (metadata,) in order_events)


def test_registered_demo_workbench_excludes_real_devices_and_orders_from_reads_and_writes(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "0")
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1", client=("127.0.0.1", 54000)) as client:
        unregistered = {"X-Session-Token": "a" * 43}
        assert client.get(ROOT + "/access", headers=unregistered).status_code == 403
        guest = {"X-Session-Token": client.post("/api/mini/session").json()["token"]}
        assert client.get(ROOT + "/access?pair=1", headers=guest).json() == {"allowed": True}
        assert client.get("/api/admin/orders", headers=guest).status_code in (401, 503)
        simulated, _ = make_order(client)
        physical, _ = make_order(client)
        paid_real, _ = make_order(client)
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            db.execute("""INSERT INTO devices (id,name,location,mode,printer_name,created_at)
                SELECT 'real','校内打印点',location,'windows',printer_name,created_at FROM devices WHERE id='sim-hp-01'""")
            db.execute("UPDATE orders SET device_id='real',print_status='running' WHERE id=?", (physical["id"],))
            db.execute("INSERT INTO executions VALUES ('physical-lease',?,'real','school','private','running','2000','2000','2000')", (physical["id"],))
            db.execute("UPDATE orders SET payment_provider='wechat_native',print_status='needs_confirmation' WHERE id=?", (paid_real["id"],))
            db.execute("UPDATE orders SET print_status='failed' WHERE id=?", (simulated["id"],))
        overview = client.get(ROOT + "/overview", headers=guest).json()
        assert [device["id"] for device in overview["devices"]] == ["sim-hp-01"]
        assert overview["attention_count"] == 1 and overview["queued_count"] == 0
        page = client.get(ROOT + "/orders", headers=guest).json()
        assert page["total"] == 1 and page["orders"][0]["id"] == simulated["id"]
        for hidden in (physical, paid_real):
            hidden_url = ROOT + "/orders/" + hidden["id"]
            assert client.get(hidden_url, headers=guest).status_code == 404
            assert client.post(hidden_url + "/resolve", headers=guest, json={"outcome":"failed","reason":"本机测试"}).status_code == 404
        assert client.post(ROOT + "/devices/real/pause", headers=guest, json={"paused": True}).status_code == 404
        assert client.post(ROOT + "/devices/sim-hp-01/pause", headers=guest, json={"paused": True}).json()["paused"]
        done = client.post(ROOT + "/orders/" + simulated["id"] + "/resolve", headers=guest,
                           json={"outcome": "completed", "reason": "模拟完成核实"})
        assert done.status_code == 200 and done.json()["print_status"] == "simulated"
        with sqlite3.connect(tmp_path / "print.sqlite3") as db:
            assert db.execute("SELECT status FROM executions WHERE id='physical-lease'").fetchone() == ("running",)
            assert db.execute("SELECT paused FROM devices WHERE id='real'").fetchone() == (0,)
