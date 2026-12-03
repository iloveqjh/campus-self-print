from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import sqlite3
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.app.main import create_app
from backend.app import wechat_mini_codes, wechat_mini_login
from backend.tests.test_api import ADMIN, claim, make_quote, pdf_bytes, register, report


def local_client(tmp_path, origin="http://127.0.0.1", peer="127.0.0.1"):
    return TestClient(create_app(tmp_path), base_url=origin, client=(peer, 50000))


def test_mini_session_protects_upload_and_final_preview(tmp_path, monkeypatch):
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")
    with local_client(tmp_path) as client:
        session = client.post("/api/mini/session")
        assert session.headers["Cache-Control"] == "no-store"
        owner = {"X-Session-Token": session.json()["token"]}
        other = {"X-Session-Token": client.post("/api/mini/session").json()["token"]}
        upload = client.post("/api/files", headers=owner, data={"original_name": "班级资料.pdf"},
                             files={"file": ("wx-temporary-file", pdf_bytes(), "application/octet-stream")})
        assert upload.status_code == 201, upload.text
        assert upload.json()["name"] == "班级资料.pdf"
        quote = client.post("/api/quotes", headers=owner, json={"file_id": upload.json()["id"], "pages": "2"})
        url = quote.json()["preview_url"]
        assert client.get(url, headers=owner).content.startswith(b"%PDF-")
        assert client.get(url, headers=other).status_code == 404
        invalid = client.post("/api/files", headers=owner, data={"original_name": "资料.pdf"},
                              files={"file": ("wx-temp", b"not a PDF")})
        assert invalid.status_code == 400


def test_demo_sample_and_session_upgrade_preserve_uploaded_documents(tmp_path, monkeypatch):
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")
    with local_client(tmp_path) as client:
        assert client.get("/api/mini/capabilities").json()["demo_workspace_available"] is True
        # Historical tokens were generated on the server without a registration row.
        old = secrets.token_urlsafe(32)
        headers = {"X-Session-Token": old}
        _, previous_quote = make_quote(client, headers=headers)
        assert client.get("/api/mini/admin/access", headers=headers).status_code == 403
        assert client.post("/api/mini/demo/sample", headers=headers).status_code == 403
        assert client.post("/api/mini/session", headers=headers).json()["token"] == old
        assert client.get(previous_quote["preview_url"], headers=headers).status_code == 200
        assert client.get("/api/mini/admin/access", headers=headers).json() == {"allowed": True}
        assert client.post("/api/mini/session", headers=headers).json()["token"] == old
        invented = secrets.token_urlsafe(32)
        fresh = client.post("/api/mini/session", headers={"X-Session-Token": invented}).json()["token"]
        assert fresh != invented
        other = {"X-Session-Token": fresh}
        result = client.post("/api/mini/demo/sample", headers=headers)
        assert result.status_code == 201, result.text
        data = result.json()
        assert (data["name"], data["page_count"], data["converted_to_pdf"]) == ("自助打印示例.pdf", 3, False)
        assert data == client.get("/api/files/" + data["id"], headers=headers).json()
        assert client.get(data["preview_url"], headers=other).status_code == 404
        quote = client.post("/api/quotes", headers=headers, json={"file_id": data["id"], "pages": "2", "copies": 2})
        assert quote.status_code == 201 and quote.json()["page_count"] == 1
        assert client.get(quote.json()["preview_url"], headers=headers).content.startswith(b"%PDF-")
    with local_client(tmp_path, origin="http://192.168.4.1", peer="192.168.4.2") as remote:
        assert not remote.get("/api/mini/capabilities").json().get("demo_workspace_available")
        assert remote.get("/api/mini/admin/access", headers=headers).status_code == 403
        assert remote.post("/api/mini/demo/sample", headers=headers).status_code == 409
    monkeypatch.setenv("PRINT_MINI_WECHAT_ENABLED", "1")
    with local_client(tmp_path) as school:
        assert not school.get("/api/mini/capabilities").json().get("demo_workspace_available")
        assert school.get("/api/mini/admin/access", headers=headers).status_code == 403
        assert school.post("/api/mini/demo/sample", headers=headers).status_code == 409


@pytest.mark.parametrize(("switch", "origin", "peer", "live", "physical"), [
    ("0", "http://127.0.0.1", "127.0.0.1", "0", "0"),
    ("1", "https://print.example.org", "127.0.0.1", "0", "0"),
    ("1", "http://127.0.0.1", "192.168.1.6", "0", "0"),
    ("1", "http://127.0.0.1", "127.0.0.1", "1", "0"),
    ("1", "http://127.0.0.1", "127.0.0.1", "0", "1"),
])
def test_mini_demo_disabled(tmp_path, monkeypatch, switch, origin, peer, live, physical):
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", switch)
    monkeypatch.setenv("WECHAT_PAY_LIVE_ENABLED", live)
    monkeypatch.setenv("PRINT_PHYSICAL_TRIAL", physical)
    with local_client(tmp_path, origin, peer) as client:
        assert client.get("/api/mini/capabilities").json() == {
            "school_payment_available": False, "simulation_available": False, "wechat_login_available": False,
            "local_upload_available": False,
        }
        assert client.post("/api/mini/session").status_code == 409
        assert client.post("/api/mini/demo/sample").status_code == 409
        owner = {"X-Session-Token": "unprivileged-test-guest"}
        assert client.post("/api/mini/orders", headers=owner, json={"quote_id": "q", "device_id": "d"}).status_code == 409
        assert client.post("/api/mini/orders/example/pay-demo", headers=owner).status_code == 409


def test_mini_demo_idempotency_device_and_owner(tmp_path, monkeypatch):
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")
    monkeypatch.setenv("WECHAT_PAY_LIVE_ENABLED", "0")
    monkeypatch.setenv("PRINT_PHYSICAL_TRIAL", "0")
    with local_client(tmp_path) as client:
        assert client.get("/api/mini/capabilities").json()["simulation_available"]
        owner = {"X-Session-Token": client.post("/api/mini/session").json()["token"]}
        other = {"X-Session-Token": client.post("/api/mini/session").json()["token"]}
        _, quote = make_quote(client, headers=owner)
        fields = {"quote_id": quote["id"], "device_id": "sim-hp-01"}
        response = client.post("/api/mini/orders", headers=owner, json=fields)
        assert response.status_code == 201, response.text
        order = response.json()
        assert order["payment_provider"] == "simulated" and order["print_status"] == "awaiting_payment"
        assert client.post("/api/mini/orders", headers=owner, json=fields).json()["id"] == order["id"]
        assert client.post("/api/mini/orders", headers=owner, json={**fields, "device_id": "changed"}).status_code == 409
        checkout = f"/api/mini/orders/{order['id']}/pay-demo"
        assert client.post(checkout, headers=other).status_code == 404
        for _ in range(2):
            paid = client.post(checkout, headers=owner).json()
            assert (paid["payment_status"], paid["print_status"]) == ("simulated_paid", "queued")
        assert sum(event["type"] == "simulated_payment" for event in paid["events"]) == 1


def test_print_feedback_uses_original_order_and_existing_teacher_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")
    monkeypatch.setenv("WECHAT_PAY_LIVE_ENABLED", "0")
    monkeypatch.setenv("PRINT_PHYSICAL_TRIAL", "0")
    app = create_app(tmp_path, admin_token="test-admin-token", agent_token="test-agent-token")
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        printer = register(client)
        owner = {"X-Session-Token": client.post("/api/mini/session").json()["token"]}
        other = {"X-Session-Token": client.post("/api/mini/session").json()["token"]}
        _, quote = make_quote(client, headers=owner)
        created = client.post("/api/mini/orders", headers=owner,
                              json={"quote_id": quote["id"], "device_id": printer["device_id"]})
        assert created.status_code == 201, created.text
        order = created.json()
        detail_path = f"/api/orders/{order['id']}"
        feedback_path = f"/api/mini/orders/{order['id']}/feedback"
        issue = {"reason": "no_output"}
        assert order["feedback"] is None and order["feedback_allowed"] is False
        assert client.post(feedback_path, headers=owner, json=issue).status_code == 409
        assert client.post(feedback_path, headers=other, json=issue).status_code == 404
        assert client.post(feedback_path, json=issue).status_code == 401
        assert client.post(feedback_path, headers=owner, json={"reason": "invented"}).status_code == 422

        assert client.post(f"/api/mini/orders/{order['id']}/pay-demo", headers=owner).status_code == 200
        assert client.post(feedback_path, headers=owner, json=issue).status_code == 409
        task = claim(client, printer)
        assert report(client, printer, task, "running").status_code == 200
        assert report(client, printer, task, "completed").json()["print_status"] == "simulated"
        assert client.get(detail_path, headers=owner).json()["feedback_allowed"] is True

        expected = {"status": "open", **issue}
        def request_feedback(_):
            response = client.post(feedback_path, headers=owner, json=issue)
            assert response.status_code == 200, response.text
            return response.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(request_feedback, range(2))) == [expected, expected]
        assert client.post(feedback_path, headers=owner, json={"reason": "partial"}).json() == expected
        detail = client.get(detail_path, headers=owner).json()
        assert detail["feedback"] == expected and detail["feedback_allowed"] is False
        assert sum(event["type"] == "ticket_created" for event in detail["events"]) == 1
        assert client.get(detail_path, headers=other).status_code == 404

        mini_admin = "/api/mini/admin"
        overview = client.get(f"{mini_admin}/overview", headers=other).json()
        assert overview["attention_count"] == overview["pending_feedback_count"] == 1
        attention = client.get(f"{mini_admin}/orders?status=attention", headers=other).json()["orders"]
        assert [(item["id"], item["feedback"]) for item in attention] == [(order["id"], expected)]

        pending_path = "/api/admin/tickets?status=pending"
        assert client.get(pending_path, headers=owner).status_code == 401
        pending = client.get(pending_path, headers=ADMIN).json()
        assert pending["total"] == 1
        ticket = pending["tickets"][0]
        assert (ticket["order_id"], ticket["order_number"], ticket["device_location"], ticket["description"]) == (
            order["id"], order["number"], detail["device_location"], "没出纸")
        assert client.get("/api/admin/overview", headers=ADMIN).json()["stats"]["pending_feedback_count"] == 1
        resolution_path = f"/api/admin/tickets/{ticket['id']}/resolve"
        assert client.post(resolution_path, headers=ADMIN, json={"status": "in_progress", "resolution": "正在核实出纸"}).status_code == 200
        assert client.get(detail_path, headers=owner).json()["feedback"] == expected
        assert client.get(pending_path, headers=ADMIN).json()["total"] == 1
        assert client.post(resolution_path, headers=ADMIN, json={"status": "resolved", "resolution": "已检查设备"}).status_code == 200
        resolved = {"status": "resolved", **issue}
        assert client.get(detail_path, headers=owner).json()["feedback"] == resolved
        assert client.post(feedback_path, headers=owner, json=issue).json() == resolved
        assert client.get(pending_path, headers=ADMIN).json()["total"] == 0
        overview = client.get(f"{mini_admin}/overview", headers=other).json()
        assert overview["attention_count"] == overview["pending_feedback_count"] == 0
        assert claim(client, printer) is None


def test_host_identity_is_server_issued_scoped_and_expires(tmp_path, monkeypatch):
    secret = "isolated-test-host-backend-credential-1234"
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "1")
    monkeypatch.setenv("PRINT_HOST_BRIDGE_TOKEN", secret)
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")
    bridge = {"Authorization": "Bearer " + secret}
    endpoint = "/api/mini/host/session"
    with local_client(tmp_path) as client:
        assert client.post(endpoint, json={"subject": "a"}).status_code == 401
        assert client.post("/api/mini/session").status_code == 409
        assert client.get("/api/orders", headers={"X-Session-Token": "old-browser-guest-token"}).status_code == 401
        def exchange(subject):
            res = client.post(endpoint, headers=bridge, json={"subject": subject})
            assert res.status_code == 200, res.text
            assert res.headers["cache-control"] == "no-store" and res.json()["expires_in"] == 900
            return {"X-Session-Token": res.json()["token"]}
        first, second = exchange("campus-a"), exchange("campus-b")
        file, quote = make_quote(client, headers=first)
        refreshed = exchange("campus-a")
        assert first != refreshed
        assert client.get(file["preview_url"], headers=refreshed).status_code == 200
        assert client.get(quote["preview_url"], headers=second).status_code == 404
        for provider in ("simulated", "trial", "wechat_native"):
            res = client.post("/api/orders", headers=first, json={
                "quote_id": quote["id"], "device_id": "sim-hp-01", "payment_provider": provider,
            })
            assert res.status_code == 409
        with sqlite3.connect(tmp_path / "print.sqlite3") as conn:
            conn.execute("UPDATE mini_host_sessions SET expires_at='2000-01-01'")
        assert client.get(quote["preview_url"], headers=first).status_code == 401
        assert client.get("/api/orders", headers=refreshed).status_code == 401
    with local_client(tmp_path, origin="http://print.example.org", peer="192.168.1.15") as client:
        assert client.post(endpoint, headers=bridge, json={"subject": "campus-a"}).status_code == 403


def test_host_mode_missing_bridge_stays_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "1")
    monkeypatch.delenv("PRINT_HOST_BRIDGE_TOKEN", raising=False)
    monkeypatch.delenv("PRINT_MINI_WECHAT_APP_SECRET", raising=False)
    with local_client(tmp_path) as client:
        assert not client.get("/api/mini/capabilities").json()["wechat_login_available"]
        assert client.post("/api/mini/wechat/session", json={"code": "unused"}).status_code == 503
        assert client.post("/api/mini/host/session", json={"subject": "a"}).status_code == 503
        assert client.get("/api/orders").status_code == 401


def test_wechat_login_only_uses_provider_verified_identities(tmp_path, monkeypatch):
    app_id = "wx0123456789abcdef"
    app_secret = "synthetic-secret-for-test"
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "1")
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_ID", app_id)
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_SECRET", app_secret)

    class WechatConnection:
        status = 200

        def __init__(self, hostname, timeout):
            assert hostname == "api.weixin.qq.com" and timeout > 0

        def request(self, method, route, *, headers):
            assert method == "GET"
            parts = urlsplit(route)
            assert parts.path == "/sns/jscode2session"
            fields = parse_qs(parts.query)
            self.code = fields.pop("js_code")[0]
            assert fields == {"appid": [app_id], "secret": [app_secret], "grant_type": ["authorization_code"]}
            assert headers == {"Accept": "application/json"}

        def getresponse(self):
            if self.code == "redirect":
                self.status = 302
            return self

        def read(self, max_bytes):
            if self.code == "expired":
                return b'{"errcode":40029}'
            if self.code == "invalid-shape":
                return b"[]"
            if self.code == "huge":
                return b"x" * max_bytes
            openid = "openid-b" if self.code == "code-b" else "openid-a"
            return json.dumps({"openid": openid, "session_key": "never-send-session-key"}).encode()

        def close(self):
            pass

    monkeypatch.setattr(wechat_mini_login, "HTTPSConnection", WechatConnection)
    endpoint = "/api/mini/wechat/session"
    with local_client(tmp_path, "https://print.example.org", "192.168.1.6") as client:
        assert client.get("/api/mini/capabilities").json()["wechat_login_available"]
        assert client.post("/api/mini/session").status_code == 409
        first = client.post(endpoint, json={"code": "code-a"})
        assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
        assert set(first.json()) == {"token", "account_key", "expires_in", "expires_at"}
        assert first.json()["expires_in"] == 900
        assert "openid-a" not in first.text and "never-send" not in first.text
        renewed = client.post(endpoint, json={"code": "renewed-code-a"}).json()
        second = client.post(endpoint, json={"code": "code-b", "openid": "openid-a"}).json()
        assert first.json()["token"] != renewed["token"]
        assert first.json()["account_key"] == renewed["account_key"] != second["account_key"]
        first_header = {"X-Session-Token": first.json()["token"]}
        _, quote = make_quote(client, headers=first_header)
        assert client.get(quote["preview_url"], headers={"X-Session-Token": renewed["token"]}).status_code == 200
        assert client.get(quote["preview_url"], headers={"X-Session-Token": second["token"]}).status_code == 404
        assert client.get(quote["preview_url"], headers={"X-Session-Token": renewed["account_key"]}).status_code == 401
        assert client.post("/api/orders", json={"quote_id": quote["id"], "device_id": "sim-hp-01"},
                           headers=first_header).status_code == 409
        for code, expected in [("expired", 401), ("invalid-shape", 503), ("redirect", 503), ("huge", 503)]:
            failure = client.post(endpoint, json={"code": code})
            assert failure.status_code == expected
            assert app_secret not in failure.text
    with local_client(tmp_path, "http://print.example.org", "192.168.1.6") as client:
        assert client.post(endpoint, json={"code": "code-a"}).status_code == 403


def test_school_mini_login_keeps_existing_web_guests_and_cannot_create_unpaid_jobs(tmp_path, monkeypatch):
    guest = {"X-Session-Token": "legacy-browser-token-1234567890"}
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "0")
    monkeypatch.delenv("PRINT_MINI_WECHAT_ENABLED", raising=False)
    with local_client(tmp_path) as client:
        assert client.post("/api/guest/session", headers=guest).status_code == 200
        _, guest_quote = make_quote(client, headers=guest)

    monkeypatch.setenv("PRINT_MINI_WECHAT_ENABLED", "1")
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_ID", "wx0123456789abcdef")
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_SECRET", "isolated-wechat-fixture")
    monkeypatch.setattr(wechat_mini_login, "exchange_code", lambda *_: "authenticated-student")
    with local_client(tmp_path) as client:
        assert client.get("/api/guest/session", headers=guest).status_code == 200
        assert client.get(guest_quote["preview_url"], headers=guest).status_code == 200
        old_lane = client.post("/api/orders", headers=guest, json={
            "quote_id": guest_quote["id"], "device_id": "sim-hp-01", "payment_provider": "simulated",
        })
        assert old_lane.status_code == 201, old_lane.text

        signed = client.post("/api/mini/wechat/session", json={"code": "verified-fixture"})
        assert signed.status_code == 200, signed.text
        student = {"X-Session-Token": signed.json()["token"]}
        _, mini_quote = make_quote(client, headers=student)
        assert client.get(guest_quote["preview_url"], headers=student).status_code == 404
        assert client.get(mini_quote["preview_url"], headers=guest).status_code == 404
        assert client.get(mini_quote["preview_url"], headers=student).status_code == 200
        assert client.get("/api/orders", headers=student).json()["total"] == 0
        for provider in ("simulated", "trial", "wechat_native"):
            res = client.post("/api/orders", headers=student, json={
                "quote_id": mini_quote["id"], "device_id": "sim-hp-01", "payment_provider": provider,
            })
            assert res.status_code == 409
        assert client.post("/api/mini/orders", headers=student, json={
            "quote_id": mini_quote["id"], "device_id": "sim-hp-01",
        }).status_code == 409


def test_admin_downloads_official_code_for_the_selected_device_only(tmp_path, monkeypatch):
    app_id, secret = "wx0123456789abcdef", "isolated-app-secret"
    monkeypatch.setenv("PRINT_MINI_WECHAT_ENABLED", "1")
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_ID", app_id)
    monkeypatch.setenv("PRINT_MINI_WECHAT_APP_SECRET", secret)
    image = BytesIO()
    Image.new("RGB", (430, 430), (255, 255, 255)).save(image, format="JPEG")
    calls = []

    def post(path, payload, limit):
        calls.append((path, payload))
        if path == "/cgi-bin/stable_token":
            return b'{"access_token":"fake-stable-token"}'
        assert path == "/wxa/getwxacodeunlimit?access_token=fake-stable-token"
        return image.getvalue()

    monkeypatch.setattr(wechat_mini_codes, "post_wechat", post)
    app = create_app(tmp_path, admin_token="local-admin-test", agent_token="local-agent-test")
    admin = {"Authorization": "Bearer local-admin-test"}
    agent = {"Authorization": "Bearer local-agent-test"}
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        registration = client.post("/api/agent/register", headers=agent,
                                   json={"agent_id": "mini-code-queue", "mode": "windows", "name": "校内打印点"})
        assert registration.status_code == 200, registration.text
        point_id = registration.json()["device_id"]
        route = f"/api/admin/mini-code/{point_id}"
        assert client.get(route).status_code == 401
        assert client.get("/api/admin/mini-code/sim-hp-01", headers=admin).status_code == 404
        assert client.get(route + "?version=develop", headers=admin).status_code == 422
        assert not calls
        for version in ("trial", "release"):
            result = client.get(route + "?version=" + version, headers=admin)
            assert result.status_code == 200, result.text
            assert result.headers["content-type"] == "image/png"
            assert result.headers["cache-control"] == "no-store"
            assert result.content.startswith(b"\x89PNG\r\n\x1a\n")
            assert calls[-2][1] == {"grant_type": "client_credential", "appid": app_id, "secret": secret,
                                    "force_refresh": False}
            assert calls[-1][1] == {"page": "campus-print/pages/print/index", "scene": "d=" + point_id,
                                    "env_version": version, "check_path": version == "release", "width": 430}
        monkeypatch.setattr(wechat_mini_codes, "post_wechat", lambda *_: b'{"access_token":"fake-stable-token"}')
        assert client.get(route, headers=admin).status_code == 502
