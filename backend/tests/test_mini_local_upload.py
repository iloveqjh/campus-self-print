"""Exercise the embedded file page, short-lived bearer and Mini Program handoff."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import re
import sqlite3
from threading import Event

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from backend.app import main, mini_local_upload, wechat_mini_login
from backend.app.uploads import UploadConverter
from backend.tests.test_api import pdf_bytes
from backend.tests.test_miniprogram import local_client


ISSUE = "/api/mini/local-upload"
RESULT = ISSUE + "/result"
UPLOAD = ISSUE + "/file"
TICKET = "X-Print-Upload-Ticket"
CAPABILITIES = "/api/mini/capabilities"


def demo_session(client):
    return {"X-Session-Token": client.post("/api/mini/session").json()["token"]}


def ticket(client, account):
    response = client.post(ISSUE, headers=account)
    assert response.status_code == 201, response.text
    token = response.json()["ticket"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    return {TICKET: token}


def send(client, bearer, data=None, name="校园资料.pdf"):
    return client.post(UPLOAD, headers=bearer, files={"file": (name, pdf_bytes() if data is None else data)})


@pytest.fixture
def local_demo(tmp_path, monkeypatch):
    for name, value in {"CAMPUS_PRINT_MINI_DEMO": "1", "PRINT_PHYSICAL_TRIAL": "0", "WECHAT_PAY_LIVE_ENABLED": "0",
                        "PRINT_MINI_WECHAT_ENABLED": "0", "PRINT_MINI_HOST_MODE": "0",
                        "PRINT_MINI_LOCAL_UPLOAD_ENABLED": "0"}.items():
        monkeypatch.setenv(name, value)
    with local_client(tmp_path) as client:
        yield client


def test_local_demo_upload_and_use_exact_same_ownership(local_demo, tmp_path):
    client = local_demo
    assert client.get(CAPABILITIES).json()["local_upload_available"]
    assert client.post(ISSUE, headers={"X-Session-Token": "not-a-registered-demo-user"}).status_code == 403
    alice, bob = demo_session(client), demo_session(client)
    bearer = ticket(client, alice)
    assert client.get(RESULT, headers={**alice, **bearer}).json() == {"file": None}
    assert client.get(RESULT, headers={**bob, **bearer}).status_code == 404
    assert client.get(RESULT, headers=bearer).status_code == 401

    assert send(client, {}).status_code == 404
    assert send(client, {TICKET: "A" * 43}).status_code == 404
    assert send(client, bearer, b"broken", "坏文件.pdf").status_code == 400
    response = send(client, bearer)
    assert response.status_code == 201 and response.json() == {"uploaded": True}
    assert send(client, bearer).status_code == 409
    assert client.get(RESULT, headers={**bob, **bearer}).status_code == 404

    fetched = client.get(RESULT, headers={**alice, **bearer})
    assert fetched.headers["Cache-Control"] == "no-store"
    data = fetched.json()["file"]
    assert data["name"] == "校园资料.pdf" and data["page_count"] >= 2
    assert client.get("/api/files/" + data["id"], headers=alice).json() == data
    assert client.get(data["preview_url"], headers=bearer).status_code == 404
    assert client.get(data["preview_url"], headers=bob).status_code == 404
    assert client.get(data["preview_url"], headers=alice).content.startswith(b"%PDF-")
    quote = client.post("/api/quotes", headers=alice, json={"file_id": data["id"], "pages": "2", "duplex": True})
    assert quote.status_code == 201 and quote.json()["page_count"] == 1
    assert client.get(quote.json()["preview_url"], headers=alice).content.startswith(b"%PDF-")
    with sqlite3.connect(tmp_path / "print.sqlite3") as conn:
        assert bearer[TICKET] not in "\n".join(conn.iterdump())


def test_school_login_same_user_can_recover_after_session_refresh(tmp_path, monkeypatch):
    for name, value in {"PRINT_MINI_WECHAT_ENABLED": "1", "PRINT_MINI_WECHAT_APP_ID": "wx1234567890abcdef",
                        "PRINT_MINI_WECHAT_APP_SECRET": "offline-only", "PRINT_MINI_HOST_MODE": "0",
                        "PRINT_MINI_LOCAL_UPLOAD_ENABLED": "1"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(wechat_mini_login, "exchange_code", lambda appid, secret, code: code.split("_")[0])
    with TestClient(main.create_app(tmp_path), base_url="https://print.example.org") as client:
        def login(code):
            response = client.post("/api/mini/wechat/session", json={"code": code})
            assert response.status_code == 200
            return {"X-Session-Token": response.json()["token"]}

        assert client.get(CAPABILITIES).json()["local_upload_available"]
        assert not client.get("http://print.example.org" + CAPABILITIES).json()["local_upload_available"]
        assert client.post(ISSUE, headers={"X-Session-Token": "browser-guest-token"}).status_code == 403
        alice = login("alice_entry")
        bearer = ticket(client, alice)
        image = BytesIO()
        Image.new("RGB", (40, 50), "white").save(image, "PNG")
        upload = send(client, bearer, image.getvalue(), "课堂照片.png")
        assert upload.status_code == 201, upload.text
        assert client.get(RESULT, headers={**login("bob_entry"), **bearer}).status_code == 404
        found = client.get(RESULT, headers={**login("alice_return"), **bearer}).json()["file"]
        assert (found["name"], found["converted_to_pdf"], found["page_count"]) == ("课堂照片.png", True, 1)


def test_host_login_can_use_local_upload_without_physical_or_payment_config(tmp_path, monkeypatch):
    secret = "offline-school-host-bridge-secret-with-32-bytes"
    monkeypatch.setenv("PRINT_MINI_HOST_MODE", "1")
    monkeypatch.setenv("PRINT_HOST_BRIDGE_TOKEN", secret)
    monkeypatch.setenv("PRINT_MINI_LOCAL_UPLOAD_ENABLED", "1")
    with TestClient(main.create_app(tmp_path), base_url="https://print.example.org") as client:
        assert client.get(CAPABILITIES).json()["local_upload_available"]
        login = client.post("/api/mini/host/session", headers={"Authorization": f"Bearer {secret}"}, json={"subject": "student"})
        assert login.status_code == 200
        owner = {"X-Session-Token": login.json()["token"]}
        bearer = ticket(client, owner)
        assert send(client, bearer).status_code == 201
        assert client.get(RESULT, headers={**owner, **bearer}).json()["file"]["name"] == "校园资料.pdf"


def test_ticket_limit_is_per_account_and_releases_when_expired(local_demo, tmp_path, monkeypatch):
    client = local_demo
    monkeypatch.setattr(mini_local_upload, "MAX_ACTIVE_TICKETS", 2)
    alice = demo_session(client)
    ticket(client, alice)
    ticket(client, alice)
    assert client.post(ISSUE, headers=alice).status_code == 429
    ticket(client, demo_session(client))
    with sqlite3.connect(tmp_path / "print.sqlite3") as conn:
        conn.execute("UPDATE mini_local_upload_tickets SET expires_at='2000-01-01T00:00:00+00:00'")
    ticket(client, alice)


def test_expiry_and_bounded_multipart(local_demo, tmp_path, monkeypatch):
    client = local_demo
    owner = demo_session(client)
    expired = ticket(client, owner)
    with sqlite3.connect(tmp_path / "print.sqlite3") as conn:
        conn.execute("UPDATE mini_local_upload_tickets SET expires_at='2000-01-01T00:00:00+00:00'")
    assert send(client, expired).status_code == 410
    assert client.get(RESULT, headers={**owner, **expired}).status_code == 410

    bearer = ticket(client, owner)
    monkeypatch.setattr(mini_local_upload, "MAX_MULTIPART_BYTES", 512)

    # The iterator makes the client omit Content-Length. The stream limit is still enforced.
    prefix = b'--bounds\r\nContent-Disposition: form-data; name="file"; filename="file.pdf"\r\n\r\n'
    oversized = client.post(UPLOAD, headers={**bearer, "Content-Type": "multipart/form-data; boundary=bounds"},
                            content=iter((prefix, b"A" * 513, b"\r\n--bounds--\r\n")))
    assert oversized.status_code == 413, oversized.text
    assert client.get(RESULT, headers={**owner, **bearer}).json() == {"file": None}


def test_concurrent_delivery_creates_one_file(local_demo, tmp_path, monkeypatch):
    client = local_demo
    owner = demo_session(client)
    bearer = ticket(client, owner)
    converting, continue_conversion = Event(), Event()
    actual = UploadConverter.format

    def block(self, data, extension):
        converting.set()
        assert continue_conversion.wait(5)
        return actual(self, data, extension)

    monkeypatch.setattr(UploadConverter, "format", block)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(send, client, bearer)
        assert converting.wait(5)
        try:
            assert send(client, bearer).status_code == 425
            assert client.get(RESULT, headers={**owner, **bearer}).status_code == 425
        finally:
            continue_conversion.set()
        assert first.result(timeout=5).status_code == 201
        assert client.get(RESULT, headers={**owner, **bearer}).json()["file"]["name"] == "校园资料.pdf"
    with sqlite3.connect(tmp_path / "print.sqlite3") as conn:
        assert conn.execute("SELECT count(*) FROM files").fetchone() == (1,)


def test_upload_page_is_explicit_and_does_not_fall_back_to_spa(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ROOT", tmp_path)
    assets = tmp_path / "frontend" / "dist" / mini_local_upload.PAGE_DIRECTORY
    assets.mkdir(parents=True)
    (assets.parent / "index.html").write_text("main Vue page", encoding="utf-8")
    for name in mini_local_upload.PAGE_ASSETS:
        (assets / name).write_text(name, encoding="utf-8")

    monkeypatch.setenv("PRINT_MINI_LOCAL_UPLOAD_ENABLED", "0")
    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "0")
    with local_client(tmp_path / "disabled") as client:
        assert client.get("/mini-local-upload/index.html").status_code == 404
        assert client.get("/mini-local-upload/").status_code == 404

    monkeypatch.setenv("CAMPUS_PRINT_MINI_DEMO", "1")
    with local_client(tmp_path / "demo") as client:
        for name in mini_local_upload.PAGE_ASSETS:
            response = client.get("/mini-local-upload/" + name)
            assert response.status_code == 200 and response.text == name
            assert response.headers["Cache-Control"] == "no-store"
            assert response.headers["Referrer-Policy"] == "no-referrer"
            assert "https://res.wx.qq.com" in response.headers["Content-Security-Policy"]
            assert "connect-src 'self'" in response.headers["Content-Security-Policy"]
        assert client.get("/mini-local-upload/extra.html").status_code == 404
        (assets / "index.html").unlink()
        assert client.get("/mini-local-upload/index.html").status_code == 404
