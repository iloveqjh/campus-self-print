"""Install and exercise an immutable candidate ZIP in a fresh private folder."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            result.update(chunk)
    return result.hexdigest()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return free_port() if port in (8000, 8010) else port


def verify_archive(archive, target):
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)):
            raise AssertionError("Package has duplicate archive paths.")
        roots = {PurePosixPath(name).parts[0] for name in names}
        if len(roots) != 1:
            raise AssertionError("Package must have one root directory.")
        prefix = roots.pop() + "/"
        hashes = {}
        manifest = version = None
        cmd_count = 0
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
                raise AssertionError("Unsafe archive path.")
            resolved = (target / Path(*path.parts)).resolve()
            if not resolved.is_relative_to(target.resolve()):
                raise AssertionError("Archive path escaped the private verification folder.")
            if entry.is_dir():
                continue
            relative = entry.filename[len(prefix):]
            parts = PurePosixPath(relative).parts
            forbidden_parts = {".venv", "venv", "node_modules", "runtime", ".state", "__pycache__", ".git", ".pytest_cache", "data", "restored-data"}
            if any(part in forbidden_parts for part in parts):
                raise AssertionError("Package contains a private environment/runtime directory.")
            basename = parts[-1].lower()
            if (basename in {".env", ".local.env", "service-state.json", "server.lock", "launcher.lock"}
                    or basename.endswith((".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm", ".log", ".pyc"))):
                raise AssertionError("Package contains private credentials, a database, or runtime output.")
            if basename.endswith(".cmd"):
                payload = bundle.read(entry)
                if b"\n" in payload.replace(b"\r\n", b"") or b"\r\r\n" in payload or payload.startswith(b"\xef\xbb\xbf"):
                    raise AssertionError("Windows command files must use strict CRLF without a UTF8 BOM.")
                cmd_count += 1
            if relative == "SHA256SUMS.txt":
                manifest = bundle.read(entry)
            elif relative == "VERSION":
                version = bundle.read(entry)
            with bundle.open(entry) as stream:
                hashes[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
        if manifest is None:
            raise AssertionError("Package lacks internal SHA256 checksums.")
        checksums = {}
        for line in manifest.decode("utf-8-sig").splitlines():
            if not line.strip():
                continue
            checksum, name = line.split("  ", 1)
            if not re.fullmatch(r"[0-9a-f]{64}", checksum) or name in checksums:
                raise AssertionError("Invalid internal checksum entry.")
            checksums[name] = checksum
        if set(checksums) != set(hashes) - {"SHA256SUMS.txt"}:
            raise AssertionError("Internal checksums do not cover the full package.")
        for name, checksum in checksums.items():
            if hashes[name] != checksum:
                raise AssertionError("Internal checksum mismatch: " + name)
        if (version or b"").decode("utf-8-sig").strip() != "1.0.0-rc.3":
            raise AssertionError("Unexpected package version.")
        bundle.extractall(target)
        return target / prefix.rstrip("/"), len(hashes), len(checksums), cmd_count


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT.parent / "交付候选版" / "校园自助打印_1.0.0-rc.3_候选包.zip")
    args = parser.parse_args()
    if not args.archive.is_file():
        raise AssertionError("Candidate ZIP was not found.")
    private = ROOT / "runtime" / "qa" / ("候选包 全新安装 " + uuid.uuid4().hex[:10])
    private.mkdir(parents=True)
    archive = private / "candidate-under-test.zip"
    shutil.copyfile(args.archive, archive)
    archive_hash = digest(archive)
    package, file_count, hash_count, cmd_count = verify_archive(archive, private / "完整 解压")
    print(f"PASS: package excludes private runtime data; {hash_count} internal hashes and {cmd_count} CRLF launchers verified.", flush=True)
    if (package / ".venv").exists():
        raise AssertionError("The package must not include an installed environment.")
    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith("PRINT_") or key in ("ADMIN_TOKEN", "AGENT_TOKEN", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
            env.pop(key, None)
    env.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1", PYTHONNOUSERSITE="1")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    install_log = private / "installation-qa.log"
    with install_log.open("w", encoding="utf-8") as stream:
        installed = subprocess.run([sys.executable, "scripts/setup_demo.py"], cwd=package, env=env,
                                   stdout=stream, stderr=stream, creationflags=flags, timeout=240)
    if installed.returncode:
        raise AssertionError("Fresh installation failed; private installation log retained.")
    python = package / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file() or (package / ".venv").is_symlink() or ((package / ".venv").is_junction() if os.name == "nt" else False):
        raise AssertionError("Fresh package environment was not independently created.")
    inspected = subprocess.run([str(python), "-c", "import sys,json,cryptography; import backend.app.payments_gateway; print(json.dumps({'prefix':sys.prefix,'version':sys.version.split()[0],'cryptography':cryptography.__version__}))"],
                               cwd=package, env=env, capture_output=True, text=True, encoding="utf-8", timeout=15, creationflags=flags)
    if inspected.returncode:
        raise AssertionError("Gateway cryptography runtime could not be imported in the fresh environment.")
    identity = json.loads(inspected.stdout)
    if Path(identity["prefix"]).resolve() != (package / ".venv").resolve():
        raise AssertionError("Interpreter is not using the new package environment.")
    checked = subprocess.run([str(python), "scripts/check_delivery.py", "--check"], cwd=package, env=env,
                             capture_output=True, text=True, encoding="utf-8", timeout=40, creationflags=flags)
    if checked.returncode:
        raise AssertionError("Fresh installed package did not pass its delivery checks.")
    print("PASS: setup_demo.py created and populated a new environment; delivery --check passed without Node.js.", flush=True)

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    session = str(uuid.uuid4())
    administrator = ""
    private_values = [session]
    process = None
    launch_log = (private / "launch-qa.log").open("w", encoding="utf-8")

    def request(path, payload=None, *, expected=200, raw=None, content_type=None, binary=False, admin=False, anonymous=False):
        headers = {} if anonymous else {"X-Session-Token": session}
        if admin:
            headers["Authorization"] = "Bearer " + administrator
        data = raw
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(base + path, data=data, headers=headers)
        try:
            response = opener.open(req, timeout=3)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            if response.status != expected:
                raise AssertionError(f"Unexpected status for {path}: {response.status}")
            if path.startswith("/api/checkout") and (response.headers.get("Cache-Control") != "no-store" or response.headers.get("Referrer-Policy") != "no-referrer"):
                raise AssertionError("Checkout response is missing privacy headers.")
            body = response.read()
            return body if binary else json.loads(body)

    def wait_until(predicate, label, timeout=35):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process and process.poll() is not None:
                raise AssertionError("Package launcher exited while waiting for " + label)
            try:
                value = predicate()
                if value:
                    return value
            except (OSError, urllib.error.URLError, ValueError):
                pass
            time.sleep(0.2)
        raise AssertionError("Timed out waiting for " + label)

    try:
        process = subprocess.Popen([str(python), "scripts/check_delivery.py", "--launch", "--no-open", "--port", str(port)],
                                   cwd=package, env=env, stdout=launch_log, stderr=launch_log, creationflags=flags)
        wait_until(lambda: request("/api/health").get("version") == "1.0.0-rc.3", "candidate HTTP health")
        for line in (package / ".local.env").read_text(encoding="utf-8-sig").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                if key.strip() in ("ADMIN_TOKEN", "AGENT_TOKEN") and value.strip():
                    private_values.append(value.strip())
                    if key.strip() == "ADMIN_TOKEN":
                        administrator = value.strip()
        if not administrator:
            raise AssertionError("Packaged startup did not create its private administrator credential.")
        capabilities = request("/api/payment-capabilities", anonymous=True)
        if capabilities.get("mode") != "simulated" or capabilities.get("real_money_enabled") is not False or capabilities.get("merchant_live_verified") is not False:
            raise AssertionError("Packaged application unexpectedly enabled or verified real collection.")
        if any(channel.get("available") for channel in capabilities.get("channels", []) if channel.get("id") != "simulated"):
            raise AssertionError("A real payment channel is unexpectedly available.")
        request("/api/checkout", anonymous=True, expected=410)
        deployment = request("/api/admin/deployment", admin=True)
        if deployment.get("publishing_performed") is not False or deployment.get("reachability_verified") is not False:
            raise AssertionError("Deployment configuration incorrectly claims an external publication.")
        print("PASS: fresh gateway crypto imports; real collection disabled, tokenless checkout denied and deployment readable.", flush=True)
        html = request("/", binary=True).decode("utf-8")
        if '<div id="app"' not in html:
            raise AssertionError("The packaged home page is not the built application.")
        assets = re.findall(r'(?:src|href)="(/assets/[^"?]+)(?:\?[^\"]*)?"', html)
        if len(assets) < 2:
            raise AssertionError("Built application scripts and styles were not referenced.")
        for path in assets:
            if not request(path, binary=True):
                raise AssertionError("Empty built asset: " + path)
        workers = list((package / "frontend" / "dist" / "assets").glob("*worker*.mjs"))
        if not workers or not request("/assets/" + workers[0].name, binary=True):
            raise AssertionError("Packaged PDF worker is unavailable.")
        wait_until(lambda: any(item["online"] and item["mode"] == "simulator" for item in request("/api/devices")["devices"]), "packaged simulated agent")
        print("PASS: candidate health, home page, compiled JS/CSS/PDF worker and simulated device are available.", flush=True)
        diagnosis = subprocess.run([str(python), "scripts/diagnose.py"], cwd=package, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=35, creationflags=flags)
        diagnostic_text = diagnosis.stdout + diagnosis.stderr
        if any(value and value in diagnostic_text for value in private_values):
            raise AssertionError("Read-only diagnosis disclosed a private credential; output withheld.")
        if diagnosis.returncode or "真实收款" not in diagnosis.stdout:
            raise AssertionError("Packaged read-only diagnosis failed; no diagnostic secrets were printed.")
        (private / "diagnosis-qa.log").write_text(diagnostic_text, encoding="utf-8")
        print("PASS: packaged read-only diagnosis completed without disclosing generated credentials.", flush=True)

        request("/api/guest/session", {})
        sample = package / "samples" / "demo-3-pages.pdf"
        if not sample.is_file():
            sample = package / "frontend" / "dist" / "demo-3-pages.pdf"
        boundary = "package-" + uuid.uuid4().hex
        multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="package-demo.pdf"\r\n'
                     'Content-Type: application/pdf\r\n\r\n').encode() + sample.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
        upload = request("/api/files", expected=201, raw=multipart, content_type="multipart/form-data; boundary=" + boundary)
        quote = request("/api/quotes", {"file_id": upload["id"], "copies": 2, "duplex": True}, expected=201)
        order = request("/api/orders", {"quote_id": quote["id"], "device_id": "sim-hp-01", "mode": "onsite", "release_mode": "immediate"}, expected=201)
        request("/api/orders/" + order["id"] + "/pay-simulated", {})
        completed = wait_until(lambda: (result if (result := request("/api/orders/" + order["id"]))["print_status"] == "simulated" else None), "independent simulated printing")
        if completed["amount_cents"] != 90 or completed["faces"] != 6 or completed["sheets"] != 4:
            raise AssertionError("Packaged quote/order totals differ from the verified business rules.")
        print("PASS: sample upload, quote, order, simulated payment and independent simulated completion.", flush=True)

        credentials = (package / ".local.env").read_bytes()
        duplicate = subprocess.run([str(python), "scripts/check_delivery.py", "--launch", "--no-open", "--port", str(port)],
                                   cwd=package, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20, creationflags=flags)
        if duplicate.returncode or "已在运行" not in duplicate.stdout or (package / ".local.env").read_bytes() != credentials:
            raise AssertionError("Same-folder service was not safely reused.")
        print("PASS: repeated launch authenticated and reused the same folder without changing credentials.", flush=True)
        stopped = subprocess.run([str(python), "scripts/stop_demo.py"], cwd=package, env=env,
                                 capture_output=True, text=True, encoding="utf-8", timeout=20, creationflags=flags)
        if stopped.returncode != 0:
            raise AssertionError("Packaged stop shortcut failed: " + stopped.stdout)
        if process.wait(timeout=30) != 0:
            raise AssertionError("Packaged supervisor returned a failure on stop request.")
        try:
            request("/api/health")
        except (OSError, urllib.error.URLError):
            pass
        else:
            raise AssertionError("Package HTTP server remained alive after shutdown.")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
        print("PASS: stop shortcut shut down packaged processes; HTTP disconnected and test port released.", flush=True)
        report = {"passed": True, "archive_sha256": archive_hash, "file_count": file_count, "verified_hashes": hash_count,
                  "crlf_cmd_count": cmd_count, "python": identity["version"], "new_environment": True,
                  "cryptography": identity["cryptography"], "gateway_imported": True, "real_money_enabled": False,
                  "tokenless_checkout_denied": True, "deployment_readable": True, "diagnosis_private": True,
                  "payment": "simulated", "printing": "simulated", "fixture": str(private)}
        (private / "package-qa-result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Tested ZIP SHA256:", archive_hash, flush=True)
        print("Private fixture retained:", private, flush=True)
    finally:
        if process and process.poll() is None:
            subprocess.run([str(python), "scripts/stop_demo.py"], cwd=package, env=env,
                           capture_output=True, timeout=20, creationflags=flags)
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                                   timeout=15, creationflags=flags)
                else:
                    process.kill()
                process.wait(timeout=10)
        launch_log.close()


if __name__ == "__main__":
    main()
