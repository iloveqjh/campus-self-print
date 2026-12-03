"""Verify supervisor recovery in a private fixture; never touch ports 8000/8010."""
from __future__ import annotations

import json
import argparse
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    if port in (8000, 8010):
        return free_port()
    return port


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lan", action="store_true", help="Verify the explicitly opted-in LAN binding.")
    args = parser.parse_args()
    fixture = ROOT / "runtime" / "qa" / (("监督器 LAN 验收 " if args.lan else "监督器 独立验收 ") + uuid.uuid4().hex[:10])
    fixture.mkdir(parents=True)
    ignore = shutil.ignore_patterns("data", ".state*", "__pycache__", "tests")
    shutil.copytree(ROOT / "backend", fixture / "backend", ignore=ignore)
    shutil.copytree(ROOT / "agent", fixture / "agent", ignore=ignore)
    shutil.copytree(ROOT / "frontend" / "dist", fixture / "frontend" / "dist")
    (fixture / "scripts").mkdir()
    shutil.copy2(ROOT / "VERSION", fixture / "VERSION")
    for name in ("check_delivery.py", "start.py", "stop_demo.py", "process_control.py", "school_printer.py"):
        shutil.copy2(ROOT / "scripts" / name, fixture / "scripts" / name)
    environment_path = ROOT / ".venv"
    if not environment_path.is_dir():
        raise AssertionError("Install candidate dependencies before supervisor verification.")
    link = fixture / ".venv"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    if os.name == "nt":
        junction = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(environment_path)],
                                  capture_output=True, creationflags=flags, timeout=15)
        if junction.returncode:
            raise AssertionError("Unable to create an isolated fixture environment junction.")
        python = link / "Scripts" / "python.exe"
    else:
        link.symlink_to(environment_path, target_is_directory=True)
        python = link / "bin" / "python"
    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith("PRINT_") or key in ("ADMIN_TOKEN", "AGENT_TOKEN"):
            env.pop(key, None)
    env.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1", PRINT_DATA_DIR=str(fixture / "backend" / "data"),
               PRINT_AGENT_STATE_DIR=str(fixture / "agent" / ".state"), PRINT_AGENT_POLL_SECONDS="0.2")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    session = str(uuid.uuid4())
    secret = ""
    supervisor = None
    owned_pids = set()
    launcher_log = (fixture / "supervisor-qa.log").open("w", encoding="utf-8")

    def state():
        try:
            value = json.loads((fixture / "runtime" / "service-state.json").read_text(encoding="utf-8"))
            if value.get("base_url") != base:
                return {}
            owned_pids.update(value.get("components", {}).values())
            return value
        except (OSError, ValueError):
            return {}

    def request(path, payload=None, *, expected=200, admin=False, raw=None, content_type=None):
        headers = {"X-Session-Token": session}
        if admin:
            headers["Authorization"] = "Bearer " + secret
        data = raw
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(base + path, data=data, headers=headers)
        try:
            with opener.open(req, timeout=2) as response:
                if response.status != expected:
                    raise AssertionError(f"Unexpected HTTP status for {path}: {response.status}")
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise AssertionError(f"Unexpected HTTP status for {path}: {exc.code}") from None

    def wait_until(predicate, label, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if supervisor and supervisor.poll() is not None:
                raise AssertionError("Supervisor exited before: " + label)
            try:
                value = predicate()
                if value:
                    return value
            except (OSError, urllib.error.URLError, ValueError):
                pass
            time.sleep(0.15)
        raise AssertionError("Timed out waiting for: " + label)

    def kill_owned_component(name):
        snapshot = state()
        pid = snapshot["components"][name]
        if pid not in owned_pids or pid in (os.getpid(), supervisor.pid):
            raise AssertionError("Refusing to stop an unowned process.")
        if os.name == "nt":
            result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                                    creationflags=flags, timeout=15)
            if result.returncode:
                raise AssertionError("Unable to stop fixture component: " + name)
        else:
            os.kill(pid, 15)
        return pid

    def assert_retained(order_id):
        order = request("/api/orders/" + order_id)
        if order["print_status"] != "held" or order["payment_status"] != "simulated_paid":
            raise AssertionError("Held order changed during process recovery.")
        if request("/api/pricing")["duplex_cents"] != 25:
            raise AssertionError("Configured price was not retained.")

    try:
        command = [str(python), "scripts/check_delivery.py", "--launch", "--no-open", "--port", str(port)] + (["--lan"] if args.lan else [])
        supervisor = subprocess.Popen(command, cwd=fixture,
                                      env=env, stdout=launcher_log, stderr=launcher_log, creationflags=flags)
        wait_until(lambda: state().get("status") == "running" and request("/api/health")["version"] == "1.0.0-rc.3", "initial health")
        expected_host = "0.0.0.0" if args.lan else "127.0.0.1"
        if state().get("listen_host") != expected_host or state().get("network_mode") != ("lan" if args.lan else "local"):
            raise AssertionError("Supervisor did not record the requested network binding.")
        if os.name == "nt":
            listening = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                f"@(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction Stop | Select-Object -ExpandProperty LocalAddress) | ConvertTo-Json -Compress"],
                capture_output=True, text=True, encoding="utf-8", timeout=15, creationflags=flags)
            if listening.returncode or expected_host not in json.loads(listening.stdout):
                raise AssertionError("Operating-system socket binding differs from the requested network mode.")
        print("PASS: state and socket binding match explicit " + ("LAN opt-in." if args.lan else "loopback default."), flush=True)
        wait_until(lambda: any(row["online"] for row in request("/api/devices")["devices"]), "initial simulated agent")
        for line in (fixture / ".local.env").read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("ADMIN_TOKEN="):
                secret = line.split("=", 1)[1]
        if not secret:
            raise AssertionError("Fixture credentials were not initialized.")
        request("/api/guest/session", {})
        pdf = (ROOT / "samples" / "demo-3-pages.pdf").read_bytes()
        boundary = "supervisor-" + uuid.uuid4().hex
        multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="supervisor.pdf"\r\n'
                     'Content-Type: application/pdf\r\n\r\n').encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        upload = request("/api/files", expected=201, raw=multipart, content_type="multipart/form-data; boundary=" + boundary)
        quote = request("/api/quotes", {"file_id": upload["id"], "copies": 2, "duplex": True}, expected=201)
        order = request("/api/orders", {"quote_id": quote["id"], "device_id": "sim-hp-01", "mode": "remote", "release_mode": "on_arrival"}, expected=201)
        request("/api/orders/" + order["id"] + "/pay-simulated", {})
        pricing_request = urllib.request.Request(base + "/api/admin/pricing", method="PUT",
            data=json.dumps({"simplex_cents": 30, "duplex_cents": 25}).encode(),
            headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
        with opener.open(pricing_request, timeout=2) as response:
            if response.status != 200:
                raise AssertionError("Unable to configure fixture pricing.")
        print("PASS: isolated supervisor and simulated agent started; held order and price persisted.", flush=True)

        backend_before = state()["components"]["backend"]
        agent_before = kill_owned_component("agent")
        wait_until(lambda: state().get("status") == "running" and state().get("components", {}).get("agent") not in (None, agent_before), "agent process restart")
        if state()["components"]["backend"] != backend_before:
            raise AssertionError("Agent crash unnecessarily restarted the backend.")
        assert_retained(order["id"])
        print("PASS: owned agent crash automatically recovered with a new process; data retained.", flush=True)

        backend_before = kill_owned_component("backend")
        wait_until(lambda: state().get("status") == "running" and state().get("components", {}).get("backend") not in (None, backend_before)
                   and request("/api/health")["version"] == "1.0.0-rc.3", "backend process restart")
        assert_retained(order["id"])
        print("PASS: owned backend process tree crash recovered; existing order and settings retained.", flush=True)

        credentials_before = (fixture / ".local.env").read_bytes()
        duplicate = subprocess.run([str(python), "scripts/start.py", "--port", str(free_port())], cwd=fixture, env=env,
                                   capture_output=True, text=True, encoding="utf-8", timeout=15, creationflags=flags)
        if duplicate.returncode != 1 or "启动器" not in duplicate.stdout:
            raise AssertionError("Duplicate supervisor was not refused by the directory lock.")
        if (fixture / ".local.env").read_bytes() != credentials_before:
            raise AssertionError("Duplicate invocation changed credentials.")
        print("PASS: duplicate launcher refused without changing credentials or running data.", flush=True)

        reopened = subprocess.run([str(python), "scripts/check_delivery.py", "--launch", "--no-open"],
                                  cwd=fixture, env=env, capture_output=True, text=True, encoding="utf-8",
                                  timeout=15, creationflags=flags)
        if reopened.returncode != 0 or base not in reopened.stdout or "已在运行" not in reopened.stdout:
            raise AssertionError("Normal shortcut did not reuse the active custom port: " + reopened.stdout)
        network_change = subprocess.run([str(python), "scripts/check_delivery.py", "--launch", "--no-open",
                                         "--local" if args.lan else "--lan"],
                                        cwd=fixture, env=env, capture_output=True, text=True, encoding="utf-8",
                                        timeout=15, creationflags=flags)
        if network_change.returncode != 1 or "停止候选版.cmd" not in network_change.stdout:
            raise AssertionError("Changing network mode bypassed the deliberate stop step.")
        if state()["listen_host"] != expected_host or (fixture / ".local.env").read_bytes() != credentials_before:
            raise AssertionError("Reusing or switching altered the running service or credentials.")
        print("PASS: normal shortcut reopened the active custom port; switching network requires a deliberate stop.", flush=True)

        (fixture / "runtime" / "stop.request").write_text(uuid.uuid4().hex, encoding="ascii")
        time.sleep(0.7)
        if supervisor.poll() is not None or request("/api/health")["status"] != "ok":
            raise AssertionError("An unrelated stop request stopped the fixture.")
        stopped = subprocess.run([str(python), "scripts/stop_demo.py"], cwd=fixture, env=env,
                                 capture_output=True, text=True, encoding="utf-8", timeout=20, creationflags=flags)
        if stopped.returncode != 0 or "已停止" not in stopped.stdout:
            raise AssertionError("The stop entry point did not confirm shutdown: " + stopped.stdout)
        if supervisor.wait(timeout=25) != 0:
            raise AssertionError("Supervisor returned a failure during requested shutdown.")
        if state().get("status") != "stopped":
            raise AssertionError("Supervisor did not record stopped state.")
        try:
            request("/api/health")
        except (OSError, urllib.error.URLError):
            pass
        else:
            raise AssertionError("HTTP listener survived supervisor shutdown.")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
        lock_path = fixture / "backend" / "data" / "server.lock"
        with lock_path.open("r+b") as lock:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        connection = sqlite3.connect(fixture / "backend" / "data" / "print.sqlite3", timeout=1)
        try:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT print_status FROM orders WHERE id=?", (order["id"],)).fetchone()[0] != "held":
                raise AssertionError("Stored order changed after stop.")
            connection.rollback()
        finally:
            connection.close()
        print("PASS: stop shortcut ignored an unrelated request and stopped its own processes, releasing HTTP and SQLite locks.", flush=True)
        print("Fixture retained:", fixture, flush=True)
    finally:
        if supervisor and supervisor.poll() is None:
            subprocess.run([str(python), "scripts/stop_demo.py"], cwd=fixture, env=env,
                           capture_output=True, timeout=20, creationflags=flags)
            try:
                supervisor.wait(timeout=15)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(supervisor.pid), "/T", "/F"], capture_output=True,
                                   creationflags=flags, timeout=15)
                else:
                    supervisor.kill()
                supervisor.wait(timeout=10)
        launcher_log.close()
        # Remove only this fixture's directory link, never the shared environment.
        if link.exists() and link.resolve() == environment_path.resolve():
            if os.name == "nt" and link.is_junction():
                os.rmdir(link)
            elif link.is_symlink():
                link.unlink()
        if not environment_path.is_dir():
            raise AssertionError("Shared candidate environment must remain intact.")


if __name__ == "__main__":
    main()
