"""Real HTTP and separate-agent acceptance for rc2 sharing, refund and recovery."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

from process_control import stop_owned_process

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return free_port() if port in (8000, 8010) else port


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    scratch = ROOT / "runtime" / "qa" / ("跨设备 HTTP 验收 " + uuid.uuid4().hex[:10])
    scratch.mkdir(parents=True)
    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith("PRINT_") or key in ("ADMIN_TOKEN", "AGENT_TOKEN"):
            env.pop(key, None)
    env.update(PRINT_DATA_DIR=str(scratch / "data"), PRINT_AGENT_STATE_DIR=str(scratch / "agent"),
        PRINT_AGENT_ID="remote-http-integration", PRINT_AGENT_MODE="simulator", PRINT_SIMULATION_SECONDS="0",
        ADMIN_TOKEN=secrets.token_urlsafe(32), AGENT_TOKEN=secrets.token_urlsafe(32), PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    owner_token = str(uuid.uuid4())
    server = None
    base = ""
    active_port = None
    log = (scratch / "server.log").open("w", encoding="utf-8")
    agent_log = (scratch / "agent.log").open("w", encoding="utf-8")

    def request(path, payload=None, *, identity="owner", token=None, expected=200, method=None, raw=None, content_type=None, binary=False):
        headers = {}
        if identity == "owner":
            headers["X-Session-Token"] = owner_token
        elif identity == "payer":
            headers["Authorization"] = "Checkout " + (token or "")
        elif identity == "admin":
            headers["Authorization"] = "Bearer " + env["ADMIN_TOKEN"]
        data = raw
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        # Each call uses a new HTTP client, so payer has no owner cookie/header state.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            response = opener.open(req, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            if response.status != expected:
                raise AssertionError(f"Unexpected HTTP status for {path.split('?')[0]}: {response.status}, expected {expected}")
            body = response.read()
            if path.startswith("/api/checkout"):
                if response.headers.get("Cache-Control") != "no-store" or response.headers.get("Referrer-Policy") != "no-referrer":
                    raise AssertionError("Checkout response is missing privacy headers.")
            return body if binary else json.loads(body)

    def start(data_dir):
        nonlocal server, base, active_port
        env["PRINT_DATA_DIR"] = str(data_dir)
        active_port = free_port()
        base = f"http://127.0.0.1:{active_port}"
        env["PRINT_API_URL"] = base
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", str(active_port), "--no-access-log"],
            cwd=ROOT, env=env, stdout=log, stderr=log, creationflags=flags)
        for _ in range(100):
            if server.poll() is not None:
                raise AssertionError("Isolated rc2 HTTP server exited during startup.")
            try:
                if request("/api/health", identity="none")["version"] == "1.0.0-rc.3":
                    return
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(0.15)
        raise AssertionError("Isolated rc2 HTTP server did not become ready.")

    def stop():
        nonlocal server, active_port
        stop_owned_process(server)
        server = None
        if active_port is not None:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", active_port))
            active_port = None

    def agent_once():
        process = subprocess.Popen([sys.executable, "-m", "agent.main", "--once"], cwd=ROOT, env=env,
            stdout=agent_log, stderr=agent_log, creationflags=flags)
        try:
            if process.wait(timeout=30) != 0:
                raise AssertionError("Independent simulated agent failed; private log retained.")
        finally:
            stop_owned_process(process)

    def make_order(file_id, *, pay=False, release="immediate"):
        quote = request("/api/quotes", {"file_id": file_id, "copies": 2, "duplex": True}, expected=201)
        order = request("/api/orders", {"quote_id": quote["id"], "device_id": "sim-hp-01", "mode": "remote", "release_mode": release}, expected=201)
        if pay:
            order = request(f"/api/orders/{order['id']}/pay-simulated", {})
        return order, quote

    def make_checkout(order):
        return request(f"/api/orders/{order['id']}/checkout-sessions", {"ttl_minutes": 10}, expected=201)

    def payer_pay(token, key=None, expected=200):
        return request("/api/checkout/pay-simulated", {"idempotency_key": key or str(uuid.uuid4())}, identity="payer", token=token, expected=expected)

    def admin_refund(order, key, expected=200):
        return request(f"/api/admin/orders/{order['id']}/refund-simulated", {"reason": "独立HTTP验证全额模拟退款", "idempotency_key": key}, identity="admin", expected=expected)

    try:
        start(scratch / "data")
        request("/api/guest/session", {})
        sample = (ROOT / "samples" / "demo-3-pages.pdf").read_bytes()
        boundary = "remote-" + uuid.uuid4().hex
        multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="remote-demo.pdf"\r\n'
            'Content-Type: application/pdf\r\n\r\n').encode() + sample + f"\r\n--{boundary}--\r\n".encode()
        upload = request("/api/files", expected=201, raw=multipart, content_type="multipart/form-data; boundary=" + boundary)
        agent_once()  # Registers the independent simulator before public scan discovery.
        request("/api/admin/deployment", {"public_base_url": "https://print.example.edu"}, identity="admin", method="PUT")
        entry = request("/api/print-points/sim-hp-01/entry", identity="none")
        if entry["entry_path"] != "/?device=sim-hp-01" or not entry["available"] or entry["entry_url"] != "https://print.example.edu/?device=sim-hp-01":
            raise AssertionError("Public scan entry does not identify the configured print point.")
        original, quote = make_order(upload["id"])
        session = make_checkout(original)
        token = session["token"]
        minimal = request("/api/checkout", identity="payer", token=token)
        expected_fields = {"order_number", "device_name", "amount_cents", "currency", "payment_status", "order_status", "session_status", "expires_at", "simulation", "payment_mode", "real_payment_available"}
        if set(minimal) != expected_fields or minimal["amount_cents"] != 90:
            raise AssertionError("Payer received excessive or incorrect information.")
        request(quote["preview_url"], identity="payer", token=token, expected=404)
        request(f"/api/orders/{original['id']}", identity="payer", token=token, expected=401)
        request("/api/guest/session", identity="payer", token=token, expected=401)
        request("/api/admin/overview", identity="payer", token=token, expected=401)
        key = str(uuid.uuid4())
        payer_pay(token, key)
        payer_pay(token, key)
        agent_once()
        result = request(f"/api/orders/{original['id']}")
        if result["print_status"] != "simulated" or sum(event["type"] == "simulated_payment" for event in result["events"]) != 1:
            raise AssertionError("Cross-device payment was not idempotently simulated.")
        with closing(sqlite3.connect(scratch / "data" / "print.sqlite3")) as db:
            if db.execute("SELECT COUNT(*) FROM guest_sessions").fetchone()[0] != 1:
                raise AssertionError("Payer unexpectedly initialized or inherited guest identity.")
        print("PASS: scan entry, configured origin, isolated payer scope and independent simulated printing.", flush=True)

        revoked, _ = make_order(upload["id"])
        revoked_session = make_checkout(revoked)
        request(f"/api/orders/{revoked['id']}/checkout-sessions/{revoked_session['session_id']}/revoke", {})
        payer_pay(revoked_session["token"], expected=410)
        cancelled, _ = make_order(upload["id"])
        cancelled_session = make_checkout(cancelled)
        request(f"/api/orders/{cancelled['id']}/cancel", {})
        payer_pay(cancelled_session["token"], expected=410)
        expiring, _ = make_order(upload["id"])
        expiring_session = make_checkout(expiring)
        with closing(sqlite3.connect(scratch / "data" / "print.sqlite3")) as db:
            db.execute("UPDATE checkout_sessions SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (expiring_session["session_id"],))
            db.commit()
        payer_pay(expiring_session["token"], expected=410)
        print("PASS: revoked, cancelled and expired checkout tokens cannot pay.", flush=True)

        concurrent, _ = make_order(upload["id"])
        concurrent_session = make_checkout(concurrent)
        key = str(uuid.uuid4())
        def confirm(index):
            if index < 5:
                return payer_pay(concurrent_session["token"], key)
            return request(f"/api/orders/{concurrent['id']}/pay-simulated", {})
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(confirm, range(8)))
        detail = request(f"/api/orders/{concurrent['id']}")
        if sum(event["type"] == "simulated_payment" for event in detail["events"]) != 1:
            raise AssertionError("Concurrent owner/payer requests duplicated payment.")
        agent_once()
        if request(f"/api/orders/{concurrent['id']}")["print_status"] != "simulated":
            raise AssertionError("Concurrent confirmation did not yield one executable task.")
        print("PASS: concurrent owner and payer confirmation produces one payment event and one task.", flush=True)

        queued, _ = make_order(upload["id"], pay=True)
        key = str(uuid.uuid4())
        first_refund = admin_refund(queued, key)
        if admin_refund(queued, key)["id"] != first_refund["id"]:
            raise AssertionError("Repeated refund did not return its original record.")
        admin_refund(queued, str(uuid.uuid4()), expected=409)
        agent_once()
        queue_detail = request(f"/api/orders/{queued['id']}")
        if queue_detail["print_status"] != "cancelled" or len(queue_detail["refunds"]) != 1 or any(event["type"] == "leased" for event in queue_detail["events"]):
            raise AssertionError("Refunded queued task was executed or duplicate-refunded.")
        admin_refund(original, str(uuid.uuid4()))
        if request(f"/api/orders/{original['id']}")["print_status"] != "simulated":
            raise AssertionError("Refund altered a finished print result.")
        if request("/api/admin/refunds", identity="admin")["total"] != 2:
            raise AssertionError("Independent full refund records were not preserved.")
        print("PASS: full simulated refund is idempotent, cancels queued work and preserves finished output.", flush=True)

        unpaid_restore, _ = make_order(upload["id"])
        surviving_session = make_checkout(unpaid_restore)
        pending_restore, _ = make_order(upload["id"], pay=True)
        backup = request("/api/admin/maintenance/backups", {"reason": "验证结账会话恢复撤销与防重印"}, identity="admin")
        archive = scratch / "remote-backup.zip"
        archive.write_bytes(request(backup["download_url"], identity="admin", binary=True))
        stop()
        restored = scratch / "restored-data"
        restoration = subprocess.Popen([sys.executable, "scripts/restore_backup.py", "--backup", str(archive), "--data-dir", str(restored), "--confirm"],
            cwd=ROOT, env=env, stdout=log, stderr=log, creationflags=flags)
        try:
            if restoration.wait(timeout=30) != 0:
                raise AssertionError("Offline recovery failed; private log retained.")
        finally:
            stop_owned_process(restoration)
        env.update(PRINT_AGENT_STATE_DIR=str(scratch / "restored-agent"), PRINT_AGENT_ID="remote-restored-integration")
        start(restored)
        payer_pay(surviving_session["token"], expected=410)
        if request(f"/api/orders/{unpaid_restore['id']}")["payment_status"] != "unpaid":
            raise AssertionError("Recovery allowed an old checkout token to change payment.")
        if request(f"/api/orders/{pending_restore['id']}")["print_status"] != "needs_confirmation":
            raise AssertionError("Restored queued payment was not held for manual review.")
        agent_once()
        if request(f"/api/orders/{pending_restore['id']}")["print_status"] != "needs_confirmation":
            raise AssertionError("Restored pending work was automatically reprinted.")
        if not request("/api/devices", identity="none")["devices"][0]["paused"]:
            raise AssertionError("Recovered device was not paused.")
        print("PASS: offline recovery to a new directory revokes old checkout secrets and prevents task replay.", flush=True)
        stop()
        print("PASS: all isolated services and agent processes stopped; random ports released.", flush=True)
        print("Private fixture retained:", scratch, flush=True)
        (scratch / "remote-qa-result.json").write_text(json.dumps({"passed": True, "version": "1.0.0-rc.3", "real_payment": False,
            "independent_http": True, "independent_agent": True, "restored_checkout_revoked": True}, indent=2), encoding="utf-8")
    finally:
        stop()
        log.close()
        agent_log.close()


if __name__ == "__main__":
    main()
