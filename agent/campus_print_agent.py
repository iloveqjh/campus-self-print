"""No third-party packages are needed. Run with ``python -m agent``."""

from __future__ import annotations

import argparse
import hashlib
from http.client import IncompleteRead
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib import error, parse, request
import uuid

LOG = logging.getLogger("campus-print-agent")


@dataclass(frozen=True)
class Config:
    api_url: str
    token: str
    state_dir: Path
    agent_id: str | None = None
    mode: str = "simulator"
    name: str = "本地模拟打印机"
    printer_name: str = ""
    sumatra_path: str = ""
    real_print_enabled: bool = False
    poll_seconds: float = 3
    simulation_seconds: float = 1
    print_timeout: float = 90
    max_pdf_bytes: int = 100 * 1024 * 1024
    request_timeout: float = 15
    download_timeout: float = 120
    download_attempts: int = 3
    min_free_bytes: int = 64 * 1024 * 1024
    heartbeat_seconds: float = 10
    reconnect_initial_seconds: float = 1
    reconnect_max_seconds: float = 60
    retention_hours: float = 24
    retention_override: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        config = cls(
            api_url=os.getenv("PRINT_API_URL", "http://127.0.0.1:8000").rstrip("/"),
            token=os.getenv("AGENT_TOKEN") or os.getenv("ADMIN_TOKEN", ""),
            state_dir=Path(os.getenv("PRINT_AGENT_STATE_DIR", str(Path(__file__).parent / ".state"))).resolve(),
            agent_id=os.getenv("PRINT_AGENT_ID") or None,
            mode=os.getenv("PRINT_AGENT_MODE", "simulator"),
            name=os.getenv("PRINT_AGENT_NAME", "本地模拟打印机"),
            printer_name=os.getenv("PRINT_PRINTER_NAME", ""),
            sumatra_path=os.getenv("PRINT_SUMATRA_PATH", ""),
            real_print_enabled=os.getenv("PRINT_REAL_PRINT_ENABLED", "") == "1",
            poll_seconds=float(os.getenv("PRINT_AGENT_POLL_SECONDS", "3")),
            simulation_seconds=float(os.getenv("PRINT_SIMULATION_SECONDS", "1")),
            print_timeout=float(os.getenv("PRINT_TIMEOUT_SECONDS", "90")),
            request_timeout=float(os.getenv("PRINT_REQUEST_TIMEOUT_SECONDS", "15")),
            download_timeout=float(os.getenv("PRINT_DOWNLOAD_TIMEOUT_SECONDS", "120")),
            download_attempts=int(os.getenv("PRINT_DOWNLOAD_ATTEMPTS", "3")),
            min_free_bytes=int(os.getenv("PRINT_MIN_FREE_BYTES", str(64 * 1024 * 1024))),
            heartbeat_seconds=float(os.getenv("PRINT_HEARTBEAT_SECONDS", "10")),
            reconnect_initial_seconds=float(os.getenv("PRINT_RECONNECT_INITIAL_SECONDS", "1")),
            reconnect_max_seconds=float(os.getenv("PRINT_RECONNECT_MAX_SECONDS", "60")),
            retention_hours=float(os.getenv("PRINT_PDF_RETENTION_HOURS", "24")),
            retention_override="PRINT_PDF_RETENTION_HOURS" in os.environ,
        )
        if not config.token:
            raise ValueError("请设置 AGENT_TOKEN 或 ADMIN_TOKEN，与后端保持一致")
        parsed = parse.urlsplit(config.api_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("PRINT_API_URL 必须是无内嵌凭据的 HTTP(S) 服务地址")
        if config.mode not in ("simulator", "windows"):
            raise ValueError("PRINT_AGENT_MODE 仅支持 simulator 或 windows")
        if not all(math.isfinite(value) for value in (
                config.poll_seconds, config.simulation_seconds, config.print_timeout, config.request_timeout,
                config.download_timeout, config.heartbeat_seconds, config.reconnect_initial_seconds,
                config.reconnect_max_seconds, config.retention_hours)):
            raise ValueError("时间配置必须为有限数字")
        if config.poll_seconds < 0.1 or not 0 <= config.simulation_seconds <= 60 or config.print_timeout <= 0:
            raise ValueError("轮询、模拟和打印超时配置无效")
        if (config.request_timeout <= 0 or config.download_timeout <= 0 or config.min_free_bytes < 0
                or config.heartbeat_seconds < 0.1 or config.reconnect_initial_seconds < 0.1
                or config.reconnect_max_seconds < config.reconnect_initial_seconds
                or not 0 <= config.retention_hours <= 24 * 365 or not 1 <= config.download_attempts <= 5):
            raise ValueError("网络重连、心跳、下载或文件保留配置无效")
        return config


class NoRedirect(request.HTTPRedirectHandler):
    """Never forward an agent credential to a redirect destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("代理拒绝重定向，请直接配置最终 API 地址")


class RetryableApiError(RuntimeError):
    """A bounded pre-submission download retry is safe for this failure."""


class ApiClient:
    def __init__(self, config: Config):
        self.config = config
        handlers = [NoRedirect()]
        if parse.urlsplit(config.api_url).hostname in {"127.0.0.1", "localhost", "::1"}:
            handlers.append(request.ProxyHandler({}))
        self.opener = request.build_opener(*handlers)

    def _url(self, path: str) -> str:
        url = parse.urljoin(self.config.api_url + "/", path)
        base, target = parse.urlsplit(self.config.api_url), parse.urlsplit(url)
        if (base.scheme, base.netloc) != (target.scheme, target.netloc):
            raise ValueError("拒绝向其他服务器发送代理认证信息")
        return url

    def _request(self, path: str, payload: dict | None = None):
        headers = {"Authorization": f"Bearer {self.config.token}"}
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = request.Request(self._url(path), data=data, headers=headers)
        try:
            return self.opener.open(req, timeout=self.config.request_timeout)
        except error.HTTPError as exc:
            # Do not put token, document contents, or lease URLs in logs.
            error_type = RetryableApiError if exc.code >= 500 or exc.code in (408, 429) else RuntimeError
            raise error_type(f"后端拒绝请求（HTTP {exc.code}），本地记录已保留") from None
        except (error.URLError, TimeoutError, ConnectionError):
            raise RetryableApiError("暂时无法连接后端，本地执行记录和待回报事件已保留") from None

    def post(self, path: str, payload: dict) -> dict:
        with self._request(path, payload) as response:
            result = json.loads(response.read(1024 * 1024))
        if not isinstance(result, dict):
            raise ValueError("后端响应必须是 JSON 对象")
        return result

    def register(self, payload: dict) -> dict:
        return self.post("/api/agent/register", payload)

    def heartbeat(self, payload: dict) -> dict:
        return self.post("/api/agent/heartbeat", payload)

    def claim(self, payload: dict) -> dict | None:
        return self.post("/api/agent/tasks/claim", payload).get("task")

    def report(self, task_id: str, payload: dict) -> dict:
        return self.post(f"/api/agent/tasks/{parse.quote(task_id, safe='')}/report", payload)

    def download(self, task: dict, target: Path) -> Path:
        expected = task.get("sha256", "")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            raise ValueError("任务缺少有效的最终 PDF SHA-256")
        temporary = target.with_suffix(".part")
        digest = hashlib.sha256()
        total = 0
        started = time.monotonic()
        try:
            if shutil.disk_usage(target.parent).free < self.config.min_free_bytes + 64 * 1024:
                raise ValueError("磁盘空间不足，保留安全余量，不下载或提交打印")
            with self._request(task["download_url"]) as response, temporary.open("wb") as output:
                length = response.headers.get("Content-Length") if hasattr(response, "headers") else None
                if length is not None:
                    expected_size = int(length)
                    if expected_size < 0 or expected_size > self.config.max_pdf_bytes:
                        raise ValueError("任务 PDF 超过代理大小限制")
                    if shutil.disk_usage(target.parent).free < self.config.min_free_bytes + expected_size:
                        raise ValueError("磁盘空间不足，无法完整保存任务 PDF")
                while chunk := response.read(64 * 1024):
                    if time.monotonic() - started > self.config.download_timeout:
                        raise TimeoutError("下载超过总时限，尚未提交打印")
                    total += len(chunk)
                    if total > self.config.max_pdf_bytes:
                        raise ValueError("任务 PDF 超过代理大小限制")
                    if shutil.disk_usage(target.parent).free < self.config.min_free_bytes + len(chunk):
                        raise ValueError("下载时磁盘空间不足，尚未提交打印")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if digest.hexdigest() != expected.lower():
                raise ValueError("最终 PDF 校验失败，不会提交打印")
            with temporary.open("rb") as check:
                if not check.read(1024).lstrip().startswith(b"%PDF-"):
                    raise ValueError("下载内容不是 PDF，不会提交打印")
            temporary.replace(target)
            return target
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                LOG.warning("下载半成品暂时无法清除；下次启动会再次清理")


class InstanceLock:
    """Do not recover another still-running agent's execution records."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.file = (directory / "agent.lock").open("a+b")
        if self.file.seek(0, 2) == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError("同一状态目录已有代理运行，请勿重复启动") from None

    def close(self):
        self.file.close()


def cleanup_partial_downloads(directory: Path) -> int:
    """Hold the instance lock first; this also works before a full-disk DB opens."""
    count = 0
    for path in directory.glob("*.part"):
        if re.fullmatch(r"[a-f0-9]{64}\.part", path.name):
            try:
                path.unlink()
                count += 1
            except OSError:
                LOG.warning("无法清理一个下载半成品，文件保留待下次处理")
    return count


class State:
    """Commit submission intent before side effects, then persist an outbox."""

    def __init__(self, directory: Path, agent_id: str | None = None):
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.db = sqlite3.connect(directory / "agent.sqlite3", timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS executions (
                execution_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                task_json TEXT NOT NULL,
                phase TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS executions_task_id ON executions(task_id);
            CREATE TABLE IF NOT EXISTS outbox (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                execution_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                delivered INTEGER NOT NULL DEFAULT 0
            );
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(executions)")}
        for column in ("server_status", "server_confirmed_at", "document_deleted_at"):
            if column not in columns:
                self.db.execute(f"ALTER TABLE executions ADD COLUMN {column} TEXT")
        self.db.commit()
        stored_id = self.get("agent_id")
        if stored_id and agent_id and stored_id != agent_id:
            self.db.close()
            raise ValueError("PRINT_AGENT_ID 与本地记录不一致；请保留原身份核实未完成任务")
        if not stored_id:
            self.set("agent_id", agent_id or str(uuid.uuid4()))

    def close(self):
        self.db.close()

    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (key, value))

    def execution(self, execution_id: str):
        return self.db.execute("SELECT * FROM executions WHERE execution_id=?", (execution_id,)).fetchone()

    def accept(self, task: dict) -> bool:
        """A different execution for the same task also needs human review."""
        for key in ("id", "execution_id", "lease_token"):
            if not isinstance(task.get(key), str) or not task[key]:
                raise ValueError(f"任务缺少 {key}")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.execution(task["execution_id"]):
                self.db.execute("""UPDATE outbox SET delivered=0 WHERE sequence=(
                    SELECT MAX(sequence) FROM outbox WHERE execution_id=?)""", (task["execution_id"],))
                return False
            prior = self.db.execute("SELECT 1 FROM executions WHERE task_id=? LIMIT 1", (task["id"],)).fetchone()
            self.db.execute("INSERT INTO executions(execution_id,task_id,task_json,phase) VALUES (?,?,?,?)",
                            (task["execution_id"], task["id"], json.dumps(task), "received"))
            if prior:
                self._transition(task["execution_id"], "needs_confirmation", "needs_confirmation",
                                 "同一任务已有本地执行记录，新的执行编号也不会自动重印", False)
                return False
        return True

    def _transition(self, execution_id: str, phase: str, status: str | None, message: str, simulation: bool):
        row = self.execution(execution_id)
        if row is None:
            raise KeyError(execution_id)
        self.db.execute("UPDATE executions SET phase=?,message=?,updated_at=CURRENT_TIMESTAMP WHERE execution_id=?",
                        (phase, message, execution_id))
        if status is not None:
            task = json.loads(row["task_json"])
            event_id = str(uuid.uuid4())
            payload = {"agent_id": self.get("agent_id"), "execution_id": execution_id,
                       "lease_token": task["lease_token"], "event_id": event_id, "status": status,
                       "message": message, "simulation": simulation}
            self.db.execute("INSERT INTO outbox(event_id,execution_id,task_id,payload) VALUES (?,?,?,?)",
                            (event_id, execution_id, row["task_id"], json.dumps(payload, ensure_ascii=False)))

    def transition(self, execution_id: str, phase: str, status: str | None, message: str, simulation: bool):
        with self.db:
            self._transition(execution_id, phase, status, message, simulation)

    def recover_interrupted(self):
        rows = self.db.execute("SELECT * FROM executions WHERE phase IN ('received','prepared','submitting')").fetchall()
        for row in rows:
            attempted = row["phase"] == "submitting"
            self.transition(row["execution_id"], "needs_confirmation" if attempted else "failed",
                            "needs_confirmation" if attempted else "failed",
                            "代理重启：曾尝试提交，输出结果未知，禁止自动重印" if attempted
                            else "代理重启：尚未尝试提交，本次执行终止，未自动重印", False)
        return len(rows)

    def pending(self):
        return self.db.execute("SELECT * FROM outbox WHERE delivered=0 ORDER BY sequence").fetchall()

    def delivered(self, sequence: int, response: dict | None = None):
        with self.db:
            self.db.execute("UPDATE outbox SET delivered=1 WHERE sequence=?", (sequence,))
            if response and isinstance(response.get("print_status"), str):
                row = self.db.execute("SELECT execution_id FROM outbox WHERE sequence=?", (sequence,)).fetchone()
                self._server_status(row["execution_id"], response["print_status"])

    def _server_status(self, execution_id: str, status: str):
        # Statuses returned by this agent's authenticated execution-status lookup.
        if status not in {"leased", "running", "submitted", "needs_confirmation", "simulated",
                          "completed", "failed", "cancelled", "expired"}:
            return
        row = self.execution(execution_id)
        if row is None:
            return
        confirmed_at = row["server_confirmed_at"]
        if status != row["server_status"] or not confirmed_at:
            confirmed_at = datetime.now(timezone.utc).isoformat()
        self.db.execute("UPDATE executions SET server_status=?,server_confirmed_at=? WHERE execution_id=?",
                        (status, confirmed_at, execution_id))

    def apply_server_statuses(self, statuses: dict):
        with self.db:
            for execution_id, status in statuses.items():
                if isinstance(execution_id, str) and isinstance(status, str):
                    self._server_status(execution_id, status)

    def tracked_execution_ids(self) -> list[str]:
        return [row[0] for row in self.db.execute("""SELECT execution_id FROM executions
            WHERE document_deleted_at IS NULL AND (server_status IS NULL OR
                server_status IN ('leased','running','submitted','needs_confirmation'))
            ORDER BY updated_at LIMIT 100""")]

    def pending_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM outbox WHERE delivered=0").fetchone()[0]

    def cleanup_partial_downloads(self) -> int:
        return cleanup_partial_downloads(self.directory)

    def cleanup_documents(self, retention_hours: float, now: datetime | None = None) -> int:
        if not 0 <= retention_hours <= 24 * 365:
            raise ValueError("文件保留时长无效")
        current = now or datetime.now(timezone.utc)
        candidates = self.db.execute("""SELECT * FROM executions e WHERE
            phase IN ('completed','failed','submitted','needs_confirmation')
            AND server_status IN ('simulated','completed','failed','cancelled','expired')
            AND server_confirmed_at IS NOT NULL AND document_deleted_at IS NULL
            AND NOT EXISTS(SELECT 1 FROM outbox o WHERE o.execution_id=e.execution_id AND o.delivered=0)
        """).fetchall()
        count = 0
        for row in candidates:
            confirmed = datetime.fromisoformat(row["server_confirmed_at"])
            if (current - confirmed).total_seconds() < retention_hours * 3600:
                continue
            path = self.directory / (hashlib.sha256(row["execution_id"].encode()).hexdigest() + ".pdf")
            try:
                path.unlink(missing_ok=True)
            except OSError:
                LOG.warning("无法清理一个已结束任务的 PDF，记录与文件仍保留")
                continue
            with self.db:
                self.db.execute("UPDATE executions SET document_deleted_at=? WHERE execution_id=?",
                                (current.isoformat(), row["execution_id"]))
            count += 1
        return count

    def summary(self):
        return [dict(row) for row in self.db.execute(
            "SELECT task_id,execution_id,phase,server_status,message,updated_at,document_deleted_at "
            "FROM executions ORDER BY updated_at DESC LIMIT 50")]


def print_settings(task: dict) -> str:
    settings = task.get("settings", {})
    copies = settings.get("copies", 1)
    if isinstance(copies, bool) or not isinstance(copies, int) or not 1 <= copies <= 100:
        raise ValueError("份数必须是 1 到 100 的整数")
    duplex = settings.get("duplex", False)
    if isinstance(duplex, bool):
        duplex = "duplexlong" if duplex else "simplex"
    if duplex not in ("simplex", "duplexlong", "duplexshort"):
        raise ValueError("未知单双面选项")
    if settings.get("page_range", "all") != "all":
        raise ValueError("任务必须提供服务端选页后的最终 PDF，不允许再次选页")
    if settings.get("paper", "A4") != "A4":
        raise ValueError("首版只支持 A4")
    return f"{copies}x,{duplex},monochrome,paper=A4,fit,collate"


class Executor:
    def __init__(self, config: Config):
        self.config = config

    def prepare(self, task: dict, document: Path):
        print_settings(task)
        if not document.is_file():
            raise ValueError("最终 PDF 不存在")
        if self.config.mode == "windows":
            if os.name != "nt":
                raise ValueError("windows 模式只支持 Windows")
            if not self.config.real_print_enabled:
                raise ValueError("实机打印未启用；需自行配置 PRINT_REAL_PRINT_ENABLED=1")
            if not self.config.printer_name.strip():
                raise ValueError("必须明确设置 PRINT_PRINTER_NAME，不使用默认打印机")
            if not self.config.sumatra_path or not Path(self.config.sumatra_path).is_file():
                raise ValueError("请自行安装 SumatraPDF 并配置 PRINT_SUMATRA_PATH")

    def execute(self, task: dict, document: Path) -> tuple[str, str]:
        if self.config.mode == "simulator":
            time.sleep(self.config.simulation_seconds)
            return "completed", "模拟设备完成任务：没有向任何真实打印机提交，不代表实际出纸"
        command = [str(Path(self.config.sumatra_path).resolve()), "-print-to", self.config.printer_name,
                   "-print-settings", print_settings(task), "-silent", str(document.resolve())]
        result = subprocess.run(command, shell=False, timeout=self.config.print_timeout,
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode != 0:
            # A driver can partially submit even when the process reports failure.
            raise RuntimeError(f"打印执行器退出码 {result.returncode}；是否部分提交未知，请人工核实")
        return "submitted", "SumatraPDF 已向驱动提交；尚未确认实际出纸，需现场核实"


def lease_valid(task: dict) -> bool:
    try:
        expires = datetime.fromisoformat(task["lease_expires_at"].replace("Z", "+00:00"))
        return expires.tzinfo is not None and expires > datetime.now(timezone.utc)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


class Agent:
    def __init__(self, config: Config, state: State, client=None, executor=None):
        self.config, self.state = config, state
        self.client = client or ApiClient(config)
        # The heartbeat transport never shares a mutable opener or SQLite connection.
        self.heartbeat_client = client or ApiClient(config)
        self.executor = executor or Executor(config)
        self.device_id = state.get("device_id")
        self.agent_id = state.get("agent_id")
        self.connected = False
        self._recovered = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._heartbeat_thread = None
        self._runtime = {"active_execution_id": None, "phase": "starting", "last_error": "",
                         "outbox_pending": state.pending_count(), "tracked_execution_ids": state.tracked_execution_ids()}
        self._server_updates = {}
        self.retention_hours = config.retention_hours

    def runtime(self, **changes) -> dict:
        with self._lock:
            self._runtime.update(changes)
            return dict(self._runtime)

    def record_error(self, exc: Exception):
        self.runtime(last_error=str(exc)[:1000])

    def refresh_state_status(self):
        self.runtime(outbox_pending=self.state.pending_count(), tracked_execution_ids=self.state.tracked_execution_ids())

    def physical_ready(self) -> bool:
        config = self.config
        return bool(os.name == 'nt' and config.mode == 'windows' and config.real_print_enabled
                    and config.printer_name.strip() and config.sumatra_path and Path(config.sumatra_path).is_file())

    def heartbeat(self):
        diagnostic = self.runtime()
        result = self.heartbeat_client.heartbeat({"agent_id": self.agent_id, "device_id": self.device_id,
                                                  "mode": self.config.mode, "physical_ready": self.physical_ready(), **diagnostic})
        with self._lock:
            statuses = result.get("execution_statuses")
            if isinstance(statuses, dict):
                self._server_updates.update(statuses)
            retention = result.get("retention", {}).get("completed_pdf_hours") if isinstance(result.get("retention"), dict) else None
            if (not self.config.retention_override and isinstance(retention, (int, float))
                    and not isinstance(retention, bool) and 0 <= retention <= 24 * 365):
                self.retention_hours = retention
        return result

    def start_heartbeat(self):
        if self._heartbeat_thread is not None:
            return

        def loop():
            while not self._stop.wait(self.config.heartbeat_seconds):
                if not self.connected:
                    continue
                try:
                    self.heartbeat()
                except Exception as exc:
                    # A transient heartbeat failure never restarts an in-flight job.
                    self.record_error(exc)

        self._heartbeat_thread = threading.Thread(target=loop, name="printer-heartbeat", daemon=True)
        self._heartbeat_thread.start()

    def stop(self):
        self._stop.set()
        if self._heartbeat_thread is not None:
            self._heartbeat_thread.join(timeout=min(2, self.config.request_timeout + 1))

    def maintain(self):
        with self._lock:
            updates, self._server_updates = self._server_updates, {}
            retention = self.retention_hours
        self.state.apply_server_statuses(updates)
        removed = self.state.cleanup_documents(retention)
        if removed:
            LOG.info("已按保留策略清理 %s 项已核实并回报的 PDF；执行记录保留", removed)
        self.refresh_state_status()

    def start(self):
        recovered = 0
        if not self._recovered:
            recovered = self.state.recover_interrupted()
            self.state.cleanup_partial_downloads()
            self._recovered = True
        self.runtime(phase="registering")
        result = self.client.register({"agent_id": self.state.get("agent_id"), "name": self.config.name,
                                       "printer_name": self.config.printer_name, "mode": self.config.mode,
                                       "physical_ready": self.physical_ready()})
        self.device_id = str(result["device_id"])
        self.state.set("device_id", self.device_id)
        self.connected = True
        self.flush_reports()
        self.maintain()
        self.runtime(phase="idle")
        LOG.info("已注册设备 %s，模式 %s，恢复记录 %s", self.device_id, self.config.mode, recovered)

    def flush_reports(self):
        latest = None
        for row in self.state.pending():
            result = self.client.report(row["task_id"], json.loads(row["payload"]))
            if result.get("accepted") is not True:
                raise RuntimeError("后端未确认接收事件，保留待回报记录")
            self.state.delivered(row["sequence"], result)
            latest = result
        self.refresh_state_status()
        return latest

    def tick(self) -> bool:
        identity = {"agent_id": self.agent_id, "device_id": self.device_id}
        self.refresh_state_status()
        self.heartbeat()
        self.flush_reports()
        self.maintain()
        self.runtime(phase="claiming")
        task = self.client.claim(identity)
        if task is None:
            self.runtime(phase="idle")
            return False
        self.process(task)
        self.maintain()
        return True

    def process(self, task: dict):
        try:
            return self._process(task)
        finally:
            self.runtime(active_execution_id=None, phase="idle")
            self.refresh_state_status()

    def download_before_submission(self, task: dict, target: Path) -> Path:
        # Retry only byte transport, never an execution or print-process attempt.
        for attempt in range(self.config.download_attempts):
            if not lease_valid(task):
                raise ValueError("下载时租约已过期，未尝试提交打印")
            try:
                self.runtime(phase="downloading")
                return self.client.download(task, target)
            except (RetryableApiError, TimeoutError, ConnectionError, IncompleteRead, error.URLError) as exc:
                self.record_error(exc)
                if attempt + 1 == self.config.download_attempts:
                    raise
                self.runtime(phase="download_retry")
                # The independent heartbeat remains active during this short wait.
                if self._stop.wait(min(10, self.config.reconnect_initial_seconds * 2 ** attempt)):
                    raise KeyboardInterrupt
        raise AssertionError("unreachable download retry state")

    def _process(self, task: dict):
        if not self.state.accept(task):
            self.flush_reports()
            return
        execution_id = task["execution_id"]
        simulation = self.config.mode == "simulator"
        self.runtime(active_execution_id=execution_id, phase="downloading")
        try:
            if not lease_valid(task):
                raise ValueError("租约已到期或无有效到期时间，不会提交打印")
            filename = hashlib.sha256(execution_id.encode()).hexdigest() + ".pdf"
            document = self.download_before_submission(task, self.state.directory / filename)
            self.runtime(phase="preparing")
            self.executor.prepare(task, document)
            self.state.transition(execution_id, "prepared", "running", "最终 PDF 已验证，准备执行", simulation)
            acknowledged = self.flush_reports()
            # accepted can mean "retained as late evidence", not permission to print.
            if not acknowledged or acknowledged.get("print_status") != "running":
                raise ValueError("后端未允许任务进入执行状态，不会提交打印")
            if not lease_valid(task):
                raise ValueError("准备完成时租约已过期，不会提交打印")
        except Exception as exc:
            self.record_error(exc)
            self.state.transition(execution_id, "failed", "failed", str(exc), simulation)
            self.flush_reports()
            return
        # The FULL-synchronous SQLite commit happens BEFORE process creation.
        self.state.transition(execution_id, "submitting", None, "已持久化提交意图", simulation)
        self.runtime(phase="submitting")
        try:
            status, message = self.executor.execute(task, document)
        except Exception as exc:
            self.record_error(exc)
            status, message = "needs_confirmation", f"提交结果需要人工确认：{exc}；禁止自动重印"
        self.state.transition(execution_id, status, status, message, simulation)
        LOG.info("任务 %s：%s", task["id"], message)
        self.runtime(phase="reporting")
        self.flush_reports()


def reconnect_delay(config: Config, failure: int) -> float:
    base = min(config.reconnect_max_seconds, config.reconnect_initial_seconds * 2 ** min(failure, 16))
    return min(config.reconnect_max_seconds, random.uniform(0.8, 1.2) * base)


def run_agent(agent: Agent, *, once=False, wait=None) -> int:
    """Registration and runtime outages share bounded exponential reconnect."""
    sleeper = wait or agent._stop.wait
    failure = 0
    agent.start_heartbeat()
    try:
        while not agent._stop.is_set():
            try:
                if not agent.connected:
                    agent.start()
                agent.tick()
                failure = 0
                if once:
                    return 0
                sleeper(agent.config.poll_seconds)
            except (sqlite3.Error, KeyError) as exc:
                # A damaged journal/invalid identity contract is not a reason to reprint.
                agent.record_error(exc)
                LOG.error("本地记录或服务端协议异常，代理停止：%s", exc)
                return 1
            except Exception as exc:
                agent.record_error(exc)
                agent.connected = False
                agent.runtime(phase="reconnecting")
                if once:
                    LOG.error("%s", exc)
                    return 1
                delay = reconnect_delay(agent.config, failure)
                failure += 1
                LOG.warning("%s；%.1f 秒后重新注册连接", exc, delay)
                sleeper(delay)
        return 0
    finally:
        agent.stop()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="校园打印代理（默认模拟，不真实出纸）")
    parser.add_argument("--once", action="store_true", help="注册、心跳并尝试处理一项任务后退出")
    parser.add_argument("--inspect", action="store_true", help="仅查看最近本地记录，不连接后端或打印机")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    state = None
    lock = None
    try:
        if args.inspect:
            directory = Path(os.getenv("PRINT_AGENT_STATE_DIR", str(Path(__file__).parent / ".state"))).resolve()
            if not (directory / "agent.sqlite3").is_file():
                print("[]")
                return 0
            state = State(directory)
            print(json.dumps(state.summary(), ensure_ascii=False, indent=2))
            return 0
        config = Config.from_env()
        lock = InstanceLock(config.state_dir)
        # Reclaim orphaned transport bytes before opening/migrating the journal;
        # a full disk must not prevent this safe, lock-protected cleanup.
        cleanup_partial_downloads(config.state_dir)
        state = State(config.state_dir, config.agent_id)
        agent = Agent(config, state)
        return run_agent(agent, once=args.once)
    except KeyboardInterrupt:
        LOG.info("代理已停止；若提交曾开始，下次启动将要求人工确认")
        return 0
    except Exception as exc:
        LOG.error("%s", exc)
        return 1
    finally:
        if state is not None:
            state.close()
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())
