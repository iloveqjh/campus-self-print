"""Campus printing, with free, simulated and explicitly enabled paid orders."""

from __future__ import annotations

import hashlib
import csv
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import math
import sqlite3
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import quote as url_quote, urlsplit, urlunsplit

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pypdf import PdfReader, PdfWriter

from .domain import calculate_price, parse_pages
from .migrations import migrate
from .mini_admin import PauseInput, ResolveInput, install_mini_admin
from .payments import SimulatedPaymentProvider
from .physical_trial import PAID_PHYSICAL_PROVIDERS, PHYSICAL_PROVIDERS, TRIAL_DECISION_MINUTES, PhysicalTrial
from .print_feedback import (FEEDBACK_COLUMNS, FEEDBACK_JOIN, PENDING_TICKET, PRINT_ISSUE_LABELS,
                             PrintFeedbackInput, feedback_allowed, feedback_view)
from .uploads import MAX_BYTES, MAX_PAGES, UploadConverter, read_upload_bytes, upload_name
from . import mini_local_upload, mock_cashier, wechat_mini_codes, wechat_mini_login

ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.0.0-rc.3"
MAX_COPIES = 100
PRINT_STATES = {"awaiting_payment", "awaiting_trial_approval", "held", "queued", "leased", "running", "submitted", "simulated", "completed", "failed", "needs_confirmation", "cancelled", "expired"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def after(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


class QuoteInput(BaseModel):
    file_id: str
    pages: str = "all"
    copies: int = Field(default=1, ge=1, le=MAX_COPIES)
    duplex: bool = False


class OrderInput(BaseModel):
    quote_id: str
    device_id: str
    mode: Literal["onsite", "remote"] = "onsite"
    release_mode: Literal["immediate", "on_arrival"] = "immediate"
    payment_provider: Literal["simulated", "trial", "wechat_native", "wechat_mini"] = "simulated"


class MiniOrderInput(BaseModel):
    quote_id: str
    device_id: str


class HostSessionInput(BaseModel):
    subject: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:@-]+$")


class WechatMiniSessionInput(BaseModel):
    code: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")


class TrialDecisionInput(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = Field(min_length=3, max_length=500)


class PricingInput(BaseModel):
    simplex_cents: int = Field(ge=1, le=10000)
    duplex_cents: int = Field(ge=1, le=10000)


class RegisterInput(BaseModel):
    agent_id: str = Field(min_length=3, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    printer_name: str = Field(default="模拟打印机", max_length=200)
    mode: Literal["simulator", "windows"] = "simulator"
    physical_ready: bool = False


class AgentInput(BaseModel):
    agent_id: str
    device_id: str
    active_execution_id: str | None = None
    phase: str | None = Field(default=None, max_length=100)
    last_error: str | None = Field(default=None, max_length=1000)
    outbox_pending: int = Field(default=0, ge=0, le=100000)
    mode: Literal["simulator", "windows"] | None = None
    tracked_execution_ids: list[str] = Field(default_factory=list, max_length=100)
    physical_ready: bool = False


class RecoveryInput(BaseModel):
    recovery_code: str = Field(min_length=16, max_length=200)


class SettingsInput(BaseModel):
    quote_minutes: int = Field(ge=1, le=1440)
    unpaid_minutes: int = Field(ge=1, le=1440)
    held_hours: int = Field(ge=1, le=168)


class DeviceInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    location: str = Field(min_length=1, max_length=200)
    paused: bool


class TicketInput(BaseModel):
    category: Literal["printing", "payment", "document", "other"]
    description: str = Field(min_length=3, max_length=1000)


class TicketResolution(BaseModel):
    status: Literal["in_progress", "resolved", "closed"]
    resolution: str = Field(min_length=3, max_length=1000)


class ReprintInput(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    device_id: str | None = None
    idempotency_key: str = Field(min_length=16, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


class DeploymentInput(BaseModel):
    public_base_url: str = Field(default="", max_length=512)


class CheckoutInput(BaseModel):
    ttl_minutes: int = Field(default=10, ge=1, le=30)


class IdempotentInput(BaseModel):
    idempotency_key: str = Field(min_length=16, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


class RefundInput(IdempotentInput):
    reason: str = Field(min_length=3, max_length=500)


class ReportInput(BaseModel):
    agent_id: str
    execution_id: str
    lease_token: str
    status: Literal["running", "submitted", "completed", "failed", "needs_confirmation"]
    event_id: str = Field(min_length=3, max_length=200)
    message: str = Field(default="", max_length=2000)
    spooler_job_id: str | int | None = None
    simulation: bool = False


SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, page_count INTEGER NOT NULL,
 size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL,
 source_id TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quotes (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, source_id TEXT NOT NULL, final_file_id TEXT NOT NULL,
 pages TEXT NOT NULL, page_count INTEGER NOT NULL, copies INTEGER NOT NULL, duplex INTEGER NOT NULL,
 faces INTEGER NOT NULL, sheets INTEGER NOT NULL, unit_face_cents INTEGER NOT NULL,
 amount_cents INTEGER NOT NULL, expires_at TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
 id TEXT PRIMARY KEY, agent_id TEXT UNIQUE, name TEXT NOT NULL, location TEXT NOT NULL,
 printer_name TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ready',
 paused INTEGER NOT NULL DEFAULT 0, last_seen TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
 id TEXT PRIMARY KEY, number TEXT UNIQUE NOT NULL, owner TEXT NOT NULL, quote_id TEXT UNIQUE NOT NULL,
 device_id TEXT NOT NULL, mode TEXT NOT NULL, release_mode TEXT NOT NULL,
 payment_status TEXT NOT NULL, print_status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS executions (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL, device_id TEXT NOT NULL, agent_id TEXT NOT NULL,
 lease_token TEXT NOT NULL, status TEXT NOT NULL, lease_expires_at TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
 id TEXT PRIMARY KEY, order_id TEXT, type TEXT NOT NULL, message TEXT NOT NULL, actor TEXT NOT NULL,
 created_at TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS pricing (
 id INTEGER PRIMARY KEY CHECK (id=1), simplex_cents INTEGER NOT NULL, duplex_cents INTEGER NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS orders_owner ON orders(owner, created_at);
CREATE INDEX IF NOT EXISTS queued_orders ON orders(device_id, print_status, created_at);
CREATE INDEX IF NOT EXISTS events_order ON events(order_id, created_at);
CREATE TABLE IF NOT EXISTS mini_host_sessions (
 token_hash TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mini_host_session_expiry ON mini_host_sessions(expires_at);
CREATE TABLE IF NOT EXISTS mini_demo_sessions (token_hash TEXT PRIMARY KEY);
CREATE INDEX IF NOT EXISTS executions_task ON executions(task_id);
"""


def create_app(data_dir: str | Path | None = None, *, admin_token: str | None = None,
               agent_token: str | None = None, native_checkout_config=None, native_gateway=None) -> FastAPI:
    app = FastAPI(title="校园自助打印 · V1.0 候选版", version=VERSION)
    storage = Path(data_dir or os.getenv("PRINT_DATA_DIR", ROOT / "backend" / "data")).resolve()
    storage.mkdir(parents=True, exist_ok=True)
    documents = storage / "documents"
    documents.mkdir(exist_ok=True)
    uploads = UploadConverter(ROOT, storage)
    database = storage / "print.sqlite3"
    admin_secret = admin_token if admin_token is not None else os.getenv("ADMIN_TOKEN", "")
    agent_secret = agent_token if agent_token is not None else os.getenv("AGENT_TOKEN", admin_secret)
    physical_trial = PhysicalTrial.from_environment(admin_secret, agent_secret)
    host_login = os.getenv("PRINT_MINI_HOST_MODE") == "1"
    host_bridge_token = os.getenv("PRINT_HOST_BRIDGE_TOKEN", "")
    host_bridge_available = bool(host_login and len(host_bridge_token) >= 32
                                 and host_bridge_token not in (admin_secret, agent_secret, physical_trial.token))
    wechat_app_id = os.getenv("PRINT_MINI_WECHAT_APP_ID", "").strip()
    wechat_app_secret = os.getenv("PRINT_MINI_WECHAT_APP_SECRET", "").strip()
    wechat_enabled = host_login or os.getenv("PRINT_MINI_WECHAT_ENABLED") == "1"
    wechat_login_available = bool(wechat_enabled and re.fullmatch(r"wx[0-9a-f]{16}", wechat_app_id) and wechat_app_secret)
    mini_local_upload_enabled = os.getenv("PRINT_MINI_LOCAL_UPLOAD_ENABLED") == "1"
    mini_payment_enabled = os.getenv("WECHAT_PAY_MINI_ENABLED") == "1"
    paid_print_required = host_login or os.getenv("WECHAT_PAY_LIVE_ENABLED") == "1" or bool(
        native_checkout_config and native_checkout_config.live_enabled
    )
    mini_demo = os.getenv("CAMPUS_PRINT_MINI_DEMO") == "1" and not wechat_enabled and not paid_print_required and not physical_trial.enabled
    payment_provider = SimulatedPaymentProvider()
    native_checkout = None
    recovery_attempts = defaultdict(deque)
    recovery_lock = threading.Lock()
    checkout_attempts = defaultdict(deque)
    checkout_lock = threading.Lock()

    def connect():
        # FastAPI sync dependencies and async upload handlers may execute on
        # different threads; each request still owns exactly one connection.
        conn = sqlite3.connect(database, timeout=15, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def transaction(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    with closing(connect()) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA + mock_cashier.SCHEMA + mini_local_upload.SCHEMA)
        migrate(conn, utc_now())
        conn.execute("INSERT OR IGNORE INTO pricing VALUES (1,20,15,?)", (utc_now(),))
        conn.execute("INSERT OR IGNORE INTO devices (id,name,location,printer_name,mode,created_at) VALUES (?,?,?,?,?,?)",
                     ("sim-hp-01", "校园自助打印点", "演示打印点 · 位置待学校确认", "HP 打印机 · 型号待核实", "simulator", utc_now()))

    def get_db():
        conn = connect()
        try:
            yield conn
        finally:
            conn.close()

    def bearer(request: Request) -> str:
        value = request.headers.get("Authorization", "")
        return value[7:] if value.lower().startswith("bearer ") else ""

    def has_admin(request: Request) -> bool:
        value = request.headers.get("X-Admin-Token", "") or bearer(request)
        return bool(admin_secret and value and hmac.compare_digest(value.encode(), admin_secret.encode()))

    def require_admin(request: Request):
        if not admin_secret:
            raise HTTPException(503, "尚未设置管理员密钥，请通过启动程序运行")
        if not has_admin(request):
            raise HTTPException(401, "管理员密钥不正确")

    def require_agent(request: Request):
        if not agent_secret and not physical_trial.configured:
            raise HTTPException(503, "尚未设置打印代理密钥")
        value = bearer(request) or request.headers.get("X-Agent-Token", "")
        if physical_trial.accepts_token(value):
            request.state.agent_scope = "physical"
        elif agent_secret and value and hmac.compare_digest(value.encode(), agent_secret.encode()):
            request.state.agent_scope = "ordinary"
        else:
            raise HTTPException(401, "打印代理认证失败")

    def verify_agent_scope(request, agent_id, mode=None):
        dedicated = request.state.agent_scope == "physical"
        if physical_trial.target_matches(agent_id) != dedicated or (dedicated and mode is not None and mode != "windows"):
            raise HTTPException(403, "代理凭据与设备身份不匹配")
        return dedicated

    def session_hash(x_session_token: str) -> str:
        if host_login:
            raise HTTPException(401, "请先登录学校小程序。")
        if not 16 <= len(x_session_token) <= 200 or not re.fullmatch(r"[A-Za-z0-9_-]+", x_session_token):
            raise HTTPException(401, "缺少有效的浏览器会话，请刷新页面重试")
        return hashlib.sha256(x_session_token.encode()).hexdigest()

    def owner_for_token(conn, token_hash):
        row = conn.execute("SELECT g.owner FROM guest_sessions s JOIN guests g ON g.id=s.guest_id WHERE s.token_hash=?", (token_hash,)).fetchone()
        return row["owner"] if row else token_hash

    def owner(x_session_token: str = Header(default=""), conn=Depends(get_db)) -> str:
        if re.fullmatch(r"cp1\.[A-Za-z0-9_-]{43}", x_session_token) and (host_login or wechat_login_available):
            digest = hashlib.sha256(x_session_token.encode()).hexdigest()
            row = conn.execute("SELECT owner FROM mini_host_sessions WHERE token_hash=? AND expires_at>?",
                               (digest, utc_now())).fetchone()
            if row and (host_login or row["owner"].startswith("wechat:")):
                return row["owner"]
            raise HTTPException(401, "学校登录已失效，请重新获取打印会话。")
        if host_login:
            raise HTTPException(401, "学校登录已失效，请重新获取打印会话。")
        return owner_for_token(conn, session_hash(x_session_token))

    def document_path(row):
        if not row or row["deleted_at"]:
            raise HTTPException(410, "文件已按保留策略清理，请重新上传文件")
        target = (documents / row["path"]).resolve()
        if not target.is_relative_to(documents.resolve()) or not target.is_file():
            raise HTTPException(410, "文件已不可用，请重新上传文件")
        return target

    def check_disk_space(expected_bytes):
        try:
            from .maintenance import ensure_free_space
        except ImportError:
            import shutil
            if shutil.disk_usage(storage).free < 128 * 1024 * 1024 + expected_bytes:
                raise HTTPException(507, "本机可用存储空间不足，请联系管理员清理后重试")
        else:
            ensure_free_space(storage, expected_bytes=expected_bytes)

    def current_settings(conn):
        return dict(conn.execute("SELECT * FROM app_settings WHERE id=1").fetchone())

    def add_event(conn, order_id, event_type, message, actor="system", metadata=None, event_id=None):
        conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)", (
            event_id or new_id(), order_id, event_type, message, actor, utc_now(), json.dumps(metadata or {}, ensure_ascii=False)))

    def event_list(conn, order_id=None, limit=200):
        rows = conn.execute("SELECT * FROM events" + (" WHERE order_id=?" if order_id else "") +
                            " ORDER BY created_at DESC, rowid DESC LIMIT ?", (order_id, limit) if order_id else (limit,)).fetchall()
        return [{**dict(row), "metadata": json.loads(row["metadata"])} for row in rows]

    def device_online(last_seen):
        return bool(last_seen and datetime.fromisoformat(last_seen) > datetime.now(timezone.utc) - timedelta(seconds=90))

    def device_dict(row):
        result = dict(row)
        last_seen = result.get("last_seen")
        online = device_online(last_seen)
        result.update(online=online, paused=bool(result["paused"]), status="paused" if result["paused"] else (result["status"] if online else "offline"))
        result["last_seen_at"] = last_seen
        result["physical_ready"] = bool(result["physical_ready"] and online)
        result.pop("agent_id", None)
        return result

    def devices_list(conn, only_simulated=False):
        payment_scope = " AND o.payment_provider='simulated'" if only_simulated else ""
        device_scope = " WHERE d.mode='simulator'" if only_simulated else ""
        return [device_dict(row) for row in conn.execute("""SELECT d.*,
            (SELECT COUNT(*) FROM orders o WHERE o.device_id=d.id AND o.print_status IN ('queued','leased','running')"""
            + payment_scope + ") AS queue_count FROM devices d" + device_scope + " ORDER BY d.created_at").fetchall()]

    def order_dict(conn, order_id, order_owner=None, include_events=False):
        row = conn.execute(f"""SELECT o.*, f.name AS file_name, q.page_count, q.copies, q.duplex, q.faces, q.sheets,
            q.amount_cents AS nominal_amount_cents, q.final_file_id, q.pages, ff.sha256,
            d.name AS device_name, d.location AS device_location, d.mode AS device_mode, {FEEDBACK_COLUMNS}
            FROM orders o JOIN quotes q ON q.id=o.quote_id JOIN files f ON f.id=q.source_id
            JOIN files ff ON ff.id=q.final_file_id JOIN devices d ON d.id=o.device_id
            {FEEDBACK_JOIN} WHERE o.id=?""", (order_id,)).fetchone()
        if not row or (order_owner is not None and row["owner"] != order_owner):
            raise HTTPException(404, "订单不存在")
        result = dict(row)
        result.pop("owner")
        result["feedback"] = feedback_view(row)
        result["feedback_allowed"] = feedback_allowed(result)
        result.pop("feedback_reason")
        result.pop("feedback_status")
        result["duplex"] = bool(result["duplex"])
        result["trial_request"] = bool(result["trial_request"])
        result["simulation"] = result["device_mode"] == "simulator"
        result["payment_mode"] = result["payment_provider"]
        if result["payment_provider"] == "simulated" and mock_cashier.is_cashier_order(conn, order_id):
            result["cashier_mode"] = "local_mock"
        result["physical_printing_verified"] = result["payment_provider"] in PHYSICAL_PROVIDERS and result["print_status"] == "completed"
        result["amount_cents"] = result["charged_amount_cents"]
        # Private server-side snapshots pin dispatch to a physical agent/Windows queue.
        result.pop("physical_agent_id", None)
        result.pop("physical_printer_name", None)
        result["preview_url"] = f"/api/files/{result['final_file_id']}/content"
        if include_events:
            result["events"] = event_list(conn, order_id)
            result["tickets"] = ticket_rows(conn, order_id=order_id)
            result["refunds"] = refund_rows(conn, order_id)
            if result["payment_provider"] == "trial":
                decision = conn.execute("SELECT decision,reason,decided_at FROM trial_decisions WHERE order_id=?", (order_id,)).fetchone()
                result["trial_decision"] = dict(decision) if decision else None
        return result

    def check_live_device(conn, order):
        snapshot = conn.execute("SELECT physical_agent_id,physical_printer_name FROM orders WHERE id=?", (order["id"],)).fetchone() if order.get("id") else None
        if snapshot and not (snapshot["physical_agent_id"] and snapshot["physical_printer_name"]):
            raise HTTPException(409, "订单没有绑定经过核实的实体队列，请人工核实。")
        return physical_trial.require_device(conn, order["device_id"],
            expected_agent=snapshot["physical_agent_id"] if snapshot else None,
            expected_printer=snapshot["physical_printer_name"] if snapshot else None)

    def check_physical_dispatch(conn, order):
        check_live_device(conn, order)
        if order["payment_provider"] in PAID_PHYSICAL_PROVIDERS:
            if not (native_checkout and order["payment_status"] == "wechat_paid" and native_checkout.has_dispatchable_payment(conn, order)):
                raise HTTPException(409, "缺少已核验的真实支付凭证。")
        elif order["payment_provider"] == "trial":
            decision = conn.execute("SELECT decision FROM trial_decisions WHERE order_id=?", (order["id"],)).fetchone()
            if not (decision and decision["decision"] == "approve" and order["amount_cents"] == 0
                    and order["payment_status"] == "not_required"):
                raise HTTPException(409, "缺少有效的现场免费打印授权。")
        else:
            raise HTTPException(409, "模拟付款任务不能发往实体设备。")

    def stop_physical_dispatch(conn, order, reason):
        conn.execute("UPDATE orders SET print_status='needs_confirmation',updated_at=? WHERE id=?", (utc_now(), order["id"]))
        conn.execute("UPDATE executions SET status='needs_confirmation',updated_at=? WHERE task_id=? AND status IN ('leased','running')", (utc_now(), order["id"]))
        add_event(conn, order["id"], "physical_dispatch_review", reason + " 任务停止自动派发，须人工核实。")

    def record_trial_decision(conn, order_id, decision, reason, now, *, automatic=False):
        conn.execute("INSERT INTO trial_decisions (order_id,decision,reason,decided_at) VALUES (?,?,?,?)",
                     (order_id, decision, reason, now))
        if automatic:
            add_event(conn, order_id, "trial_auto_approved", reason)
        else:
            add_event(conn, order_id, "trial_approved" if decision == "approve" else "trial_rejected", reason, "admin")

    order_join = " FROM orders o JOIN quotes q ON q.id=o.quote_id JOIN files f ON f.id=q.source_id "

    def order_filter(order_owner=None, *, q="", status="", device_id="", payment_status="", from_date="", to_date=""):
        conditions, params = [], []
        if order_owner is not None:
            conditions.append("o.owner=?")
            params.append(order_owner)
        if q.strip():
            pattern = "%" + q.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
            conditions.append("(o.number LIKE ? ESCAPE '!' OR f.name LIKE ? ESCAPE '!')")
            params.extend([pattern, pattern])
        if status:
            states = status.split(",")
            if len(states) > 20 or any(value not in PRINT_STATES for value in states):
                raise HTTPException(400, "订单状态筛选无效")
            conditions.append("o.print_status IN (" + ",".join("?" for _ in states) + ")")
            params.extend(states)
        if device_id:
            conditions.append("o.device_id=?")
            params.append(device_id)
        if payment_status:
            conditions.append("o.payment_status=?")
            params.append(payment_status)
        if from_date and to_date and from_date > to_date:
            raise HTTPException(400, "开始日期不能晚于结束日期")
        for value, operator, extra_day in ((from_date, ">=", False), (to_date, "<", True)):
            if value:
                try:
                    parsed = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=8)))
                    if extra_day:
                        parsed += timedelta(days=1)
                except ValueError as exc:
                    raise HTTPException(400, "日期格式应为 YYYY-MM-DD") from exc
                conditions.append(f"o.created_at {operator} ?")
                params.append(parsed.astimezone(timezone.utc).isoformat(timespec="seconds"))
        return (" WHERE " + " AND ".join(conditions) if conditions else ""), params

    def order_stats(conn, where, params):
        return dict(conn.execute("""SELECT COUNT(*) AS order_count,
            COALESCE(SUM(CASE WHEN o.payment_status='simulated_paid' THEN o.charged_amount_cents ELSE 0 END),0) AS paid_amount_cents,
            COALESCE(SUM(CASE WHEN o.payment_status='simulated_refunded' THEN o.charged_amount_cents ELSE 0 END),0) AS refunded_amount_cents,
            COALESCE(SUM(o.print_status NOT IN ('simulated','completed','failed','cancelled','expired')),0) AS active_count,
            COALESCE(SUM(o.print_status IN ('queued','leased','running')),0) AS queued_count,
            COALESCE(SUM(o.print_status IN ('failed','needs_confirmation','submitted')),0) AS attention_count,
            COALESCE(SUM(o.parent_order_id IS NOT NULL),0) AS reprint_count""" + order_join + where, params).fetchone())

    def orders_page(conn, order_owner=None, *, page=1, page_size=10, **filters):
        where, params = order_filter(order_owner, **filters)
        stats = order_stats(conn, where, params)
        rows = conn.execute("SELECT o.id" + order_join + where + " ORDER BY o.created_at DESC,o.rowid DESC LIMIT ? OFFSET ?",
                            [*params, page_size, (page - 1) * page_size]).fetchall()
        return {"orders": [order_dict(conn, row["id"]) for row in rows], "page": page, "page_size": page_size,
                "total": stats["order_count"], "pages": math.ceil(stats["order_count"] / page_size), "stats": stats}

    def query_options(q: str = "", status: str = "", device_id: str = "", payment_status: str = "", from_date: str = "", to_date: str = ""):
        if len(q) > 200:
            raise HTTPException(400, "搜索内容最多 200 字符")
        return {"q": q, "status": status, "device_id": device_id, "payment_status": payment_status, "from_date": from_date, "to_date": to_date}

    def pagination(page: int = 1, page_size: int = 10):
        if page < 1 or not 1 <= page_size <= 100:
            raise HTTPException(400, "页码至少为 1，每页数量应在 1 到 100 之间")
        return {"page": page, "page_size": page_size}

    def ticket_filter(ticket_owner=None, order_id=None, status="", q=""):
        if status and status not in {"open", "in_progress", "resolved", "closed", "pending"}:
            raise HTTPException(400, "反馈工单状态无效")
        if len(q) > 200:
            raise HTTPException(400, "搜索内容最多 200 字符")
        conditions, params = [], []
        for column, value in (("t.owner", ticket_owner), ("t.order_id", order_id)):
            if value is not None:
                conditions.append(column + "=?")
                params.append(value)
        if status == "pending":
            conditions.append(PENDING_TICKET)
        elif status:
            conditions.append("t.status=?")
            params.append(status)
        if q:
            conditions.append("(instr(o.number,?)>0 OR instr(t.description,?)>0)")
            params.extend([q[:200], q[:200]])
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        return where, params

    ticket_join = """ FROM tickets t JOIN orders o ON o.id=t.order_id
        JOIN quotes qt ON qt.id=o.quote_id JOIN files f ON f.id=qt.source_id JOIN devices d ON d.id=o.device_id """

    def ticket_rows(conn, ticket_owner=None, order_id=None, status="", q="", *, page=None, page_size=10):
        where, params = ticket_filter(ticket_owner, order_id, status, q)
        suffix = " ORDER BY t.created_at DESC,t.rowid DESC"
        if page is not None:
            suffix += " LIMIT ? OFFSET ?"
            params.extend([page_size, (page - 1) * page_size])
        rows = conn.execute("""SELECT t.*,o.number AS order_number,f.name AS file_name,
            d.name AS device_name,d.location AS device_location""" + ticket_join + where + suffix, params).fetchall()
        return [{key: row[key] for key in row.keys() if key != "owner"} for row in rows]

    def ticket_page(conn, ticket_owner=None, *, page=1, page_size=10, **filters):
        where, params = ticket_filter(ticket_owner, **filters)
        total = conn.execute("SELECT COUNT(*)" + ticket_join + where, params).fetchone()[0]
        rows = ticket_rows(conn, ticket_owner, **filters, page=page, page_size=page_size)
        return {"tickets": rows, "page": page, "page_size": page_size, "total": total, "pages": math.ceil(total / page_size)}

    def refund_rows(conn, order_id):
        return [dict(row) for row in conn.execute("SELECT * FROM refunds WHERE order_id=? ORDER BY created_at DESC", (order_id,))]

    def revoke_checkouts(conn, order_id):
        conn.execute("UPDATE checkout_sessions SET revoked_at=? WHERE order_id=? AND revoked_at IS NULL", (utc_now(), order_id))

    def record_simulated_refund(conn, order, reason, source, key):
        if order["payment_provider"] != "simulated":
            raise HTTPException(409, "真实渠道交易不能由模拟退款处理，需核验服务端交易结果")
        existing = conn.execute("SELECT * FROM refunds WHERE order_id=?", (order["id"],)).fetchone()
        if existing:
            return dict(existing)
        result = payment_provider.refund(order["id"], order["charged_amount_cents"])
        refund_id, now = new_id(), utc_now()
        if order["charged_amount_cents"] > 0:
            conn.execute("INSERT INTO refunds VALUES (?,?,?,?,?,?,?,?,?)", (refund_id, order["id"], payment_provider.name,
                result.status, order["charged_amount_cents"], reason, source, key, now))
        conn.execute("UPDATE orders SET payment_status=?,updated_at=? WHERE id=?", (result.status, now, order["id"]))
        revoke_checkouts(conn, order["id"])
        add_event(conn, order["id"], "simulated_refund", reason, "admin" if source == "admin" else ("student" if source == "student_cancel" else "system"),
                  {"refund_id": refund_id if order["charged_amount_cents"] > 0 else None, "amount_cents": order["charged_amount_cents"], "source": source, "real_money": False})
        return dict(conn.execute("SELECT * FROM refunds WHERE id=?", (refund_id,)).fetchone()) if order["charged_amount_cents"] > 0 else None

    def confirm_simulated_payment(conn, order_id, order_owner=None, checkout_session_id=None, *, verified_cashier=False):
        order = order_dict(conn, order_id, order_owner)
        if order.get("cashier_mode") and not verified_cashier:
            raise HTTPException(409, "请在模拟收银台付款，由打印服务核对到账。")
        if order["payment_provider"] != "simulated" or order["device_mode"] != "simulator":
            raise HTTPException(409, "模拟付款只能用于模拟订单和模拟打印设备")
        if order["payment_status"] == "simulated_paid":
            return False
        if order["print_status"] != "awaiting_payment":
            raise HTTPException(409, "订单已关闭或不处于待付款状态，不能确认模拟付款")
        device = conn.execute("SELECT paused FROM devices WHERE id=?", (order["device_id"],)).fetchone()
        if device["paused"]:
            raise HTTPException(409, "打印点已暂停接单，请等待恢复后再模拟付款")
        status = "held" if order["release_mode"] == "on_arrival" else "queued"
        expiry = after(current_settings(conn)["held_hours"] * 60) if status == "held" else None
        result = payment_provider.confirm(order_id, order["charged_amount_cents"])
        conn.execute("UPDATE orders SET payment_status=?,print_status=?,expires_at=?,updated_at=? WHERE id=?", (result.status, status, expiry, utc_now(), order_id))
        conn.execute("UPDATE checkout_sessions SET paid_at=? WHERE order_id=? AND revoked_at IS NULL", (utc_now(), order_id))
        actor = "mock_cashier" if verified_cashier else ("checkout" if checkout_session_id else "student")
        add_event(conn, order_id, "simulated_payment", "模拟付款成功，未产生真实扣款", actor,
                  {"checkout_session_id": checkout_session_id, "real_money": False})
        add_event(conn, order_id, status, "等待到场释放任务" if status == "held" else "已进入模拟打印队列", "system")
        return True

    def public_base(conn):
        return effective_deployment(conn.execute("SELECT public_base_url FROM deployment_settings WHERE id=1").fetchone()[0])[0]

    def validate_public_origin(value):
        if not value:
            return ""
        invalid = "部署地址应为有效的站点根地址；公网使用 HTTPS，本地演示可使用 HTTP 本机或私有 IP"
        if value != value.strip() or any(char.isspace() or ord(char) < 32 for char in value) or any(char in value for char in ("\\", "%", "@", "?", "#")):
            raise HTTPException(400, invalid)
        try:
            parsed = urlsplit(value)
            host, port = parsed.hostname, parsed.port
        except ValueError as exc:
            raise HTTPException(400, invalid) from exc
        if parsed.scheme not in ("https", "http") or not host or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
            raise HTTPException(400, invalid)
        if port is not None and not 1 <= port <= 65535:
            raise HTTPException(400, invalid)
        local = host.lower() == "localhost"
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            try:
                host = host.encode("idna").decode("ascii").lower()
            except UnicodeError as exc:
                raise HTTPException(400, invalid) from exc
            if not local and (len(host) > 253 or "." not in host or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split("."))):
                raise HTTPException(400, invalid)
            rendered_host = host
        else:
            if address.is_unspecified or address.is_multicast:
                raise HTTPException(400, invalid)
            local = address.is_loopback or (address.version == 4 and any(address in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))) or (address.version == 6 and address in ipaddress.ip_network("fc00::/7"))
            rendered_host = f"[{address.compressed}]" if address.version == 6 else address.compressed
        if parsed.scheme == "http" and not local:
            raise HTTPException(400, invalid)
        netloc = rendered_host + (f":{port}" if port and (parsed.scheme, port) not in (("https", 443), ("http", 80)) else "")
        return urlunsplit((parsed.scheme, netloc, "", "", ""))

    def effective_deployment(configured):
        if configured:
            return configured, "configured"
        proposed = os.getenv("PRINT_LAN_BASE_URL", "")
        if proposed:
            try:
                origin = validate_public_origin(proposed)
                parsed = urlsplit(origin)
                address = ipaddress.IPv4Address(parsed.hostname)
                if parsed.scheme == "http" and any(address in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
                    return origin, "lan"
            except (HTTPException, TypeError, ValueError):
                pass
        return "", "none"

    def physical_availability(conn):
        status = physical_trial.status(conn)
        status["paid_print_required"] = paid_print_required
        status["free_print_available"] = status["available"] and not paid_print_required
        status["real_payment_available"] = bool(status["available"] and native_checkout and native_checkout.native_ready(conn))
        status["mini_payment_available"] = bool(status["available"] and native_checkout and native_checkout.mini_ready(conn))
        return status

    def public_print_point(row, physical):
        # Operational diagnostics remain administrator-only; a QR only identifies a point.
        accepting = not row["paused"] and row["mode"] == "simulator"
        selected = physical["device_id"] == row["id"]
        return {key: row[key] for key in ("id", "name", "location", "online", "paused", "status", "queue_count")} | {
            "accepting": accepting, "available": accepting and row["online"],
            "physical_trial_enabled": bool(selected and physical["enabled"]),
            "physical_trial_available": bool(selected and physical["available"]),
            "free_print_available": bool(selected and physical["free_print_available"]),
            "real_payment_available": bool(selected and physical["real_payment_available"]),
            "mini_payment_available": bool(selected and physical["mini_payment_available"]),
            "capabilities": {"paper": "A4", "color": False, "duplex": True, "formats": ["pdf"],
                "execution": row["mode"], "physical_verified": False},
            "unavailable_reason": "当前未开放真实设备业务" if row["mode"] != "simulator" else ("打印点已暂停接单" if row["paused"] else ("设备离线，暂不可立即打印" if not row["online"] else ""))}

    def limited_checkout(key, limit):
        with checkout_lock:
            now = time.monotonic()
            bucket = checkout_attempts[key]
            while bucket and bucket[0] < now - 60:
                bucket.popleft()
            if len(bucket) >= limit:
                raise HTTPException(429, "结账状态查询或操作过于频繁，请稍后重试", headers={"Retry-After": "5"})
            bucket.append(now)

    def checkout_session(conn, request):
        invalid = "结账会话已失效，请让订单持有人重新生成链接"
        if request.query_params:
            raise HTTPException(400, "结账凭据只能通过专用请求头传递，不能放在查询地址中")
        authorization = request.headers.get("Authorization", "")
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "checkout" or not re.fullmatch(r"CPO2-[A-Za-z0-9_-]{43}", token):
            limited_checkout("invalid:" + (request.client.host if request.client else "local"), 30)
            raise HTTPException(410, invalid)
        row = conn.execute("SELECT * FROM checkout_sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not row:
            limited_checkout("invalid:" + (request.client.host if request.client else "local"), 30)
            raise HTTPException(410, invalid)
        limited_checkout(("pay:" if request.method == "POST" else "read:") + row["id"], 20 if request.method == "POST" else 60)
        order = conn.execute("SELECT payment_provider,print_status FROM orders WHERE id=?", (row["order_id"],)).fetchone()
        if row["revoked_at"] or row["expires_at"] <= utc_now() or not order or order["print_status"] in ("cancelled", "expired") or order["payment_provider"] != "simulated":
            raise HTTPException(410, invalid)
        conn.execute("UPDATE checkout_sessions SET last_used_at=? WHERE id=?", (utc_now(), row["id"]))
        return row

    def checkout_view(conn, session):
        row = conn.execute("""SELECT o.number,o.charged_amount_cents,o.payment_status,o.print_status,d.name AS device_name
            FROM orders o JOIN devices d ON d.id=o.device_id WHERE o.id=?""", (session["order_id"],)).fetchone()
        return {"order_number": row["number"], "device_name": row["device_name"], "amount_cents": row["charged_amount_cents"], "currency": "CNY",
            "payment_status": row["payment_status"], "order_status": row["print_status"], "session_status": "paid" if row["payment_status"] == "simulated_paid" else "active",
            "expires_at": session["expires_at"], "simulation": True, "payment_mode": "simulated", "real_payment_available": False}

    def expire_execution_leases(conn, only_simulated=False):
        now = utc_now()
        scope = """ AND o.payment_provider='simulated' AND e.device_id=o.device_id
            AND o.device_id IN (SELECT id FROM devices WHERE mode='simulator')""" if only_simulated else ""
        rows = conn.execute("""SELECT e.id,e.task_id FROM executions e JOIN orders o ON o.id=e.task_id
            WHERE e.lease_expires_at <= ? AND o.print_status IN ('leased','running')""" + scope, (now,)).fetchall()
        for row in rows:
            conn.execute("UPDATE orders SET print_status='needs_confirmation',updated_at=? WHERE id=?", (utc_now(), row["task_id"]))
            conn.execute("UPDATE executions SET status='needs_confirmation',updated_at=? WHERE id=?", (utc_now(), row["id"]))
            add_event(conn, row["task_id"], "needs_confirmation", "任务执行超时，无法确定是否已提交打印；已停止自动派发，等待人工核实")

    def expire_uncertain(conn):
        expire_execution_leases(conn)
        now = utc_now()
        for row in conn.execute("""SELECT id FROM orders WHERE payment_provider='trial'
            AND print_status IN ('awaiting_trial_approval','queued') AND expires_at IS NOT NULL AND expires_at <= ?""", (now,)):
            conn.execute("UPDATE orders SET print_status='expired',updated_at=? WHERE id=?", (now, row["id"]))
            add_event(conn, row["id"], "trial_expired", "试印申请或未领取授权已到期，没有向打印机派发任务。")
        for row in conn.execute("""SELECT id FROM orders WHERE payment_provider IN ('wechat_native','wechat_mini')
            AND payment_status='wechat_paid' AND print_status IN ('queued','held')""").fetchall():
            order = order_dict(conn, row["id"])
            if order["print_status"] == "held" and order["expires_at"] and order["expires_at"] <= now:
                stop_physical_dispatch(conn, order, "真实付款订单已超过到场释放期限。")
                continue
            try:
                check_live_device(conn, order)
            except HTTPException as exc:
                stop_physical_dispatch(conn, order, str(exc.detail))
        for row in conn.execute("SELECT * FROM orders WHERE print_status IN ('awaiting_payment','held') AND expires_at IS NOT NULL AND expires_at < ?", (utc_now(),)).fetchall():
            if row["payment_provider"] != "simulated":
                continue
            if mock_cashier.unverified_receipt(conn, row["id"]):
                continue
            if row["payment_status"] == "simulated_paid":
                record_simulated_refund(conn, row, "待释放任务超过保留时间，记录全额模拟退款", "expiry", "expiry-refund-" + row["id"])
                payment_status = "simulated_refunded"
            else:
                payment_status = "closed"
                revoke_checkouts(conn, row["id"])
            conn.execute("UPDATE orders SET print_status='expired',payment_status=?,updated_at=? WHERE id=?", (payment_status, utc_now(), row["id"]))
            add_event(conn, row["id"], "expired", "订单保留时间已到，已关闭；如已模拟付款则仅记录模拟退款，不涉及资金")

    def verify_agent_device(conn, body: AgentInput):
        row = conn.execute("SELECT * FROM devices WHERE id=? AND agent_id=?", (body.device_id, body.agent_id)).fetchone()
        if not row:
            raise HTTPException(404, "代理与设备不匹配，请重新注册")
        return row

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if request.url.path.startswith("/api/checkout") or "/checkout-sessions" in request.url.path or request.url.path.rstrip("/") == "/checkout":
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": VERSION, "payment_mode": "simulated", "max_upload_bytes": MAX_BYTES,
                "max_pages": MAX_PAGES, "physical_printing_verified": False}

    def local_request(request: Request) -> bool:
        if not request.client or request.url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            return False
        try:
            return ipaddress.ip_address(request.client.host).is_loopback
        except ValueError:
            return False

    def mini_demo_available(request: Request) -> bool:
        return mini_demo and local_request(request)

    def require_mini_demo(request: Request):
        if not mini_demo_available(request):
            raise HTTPException(409, "此功能仅在本机演示环境开放。")

    def mini_local_upload_available(request: Request) -> bool:
        return mini_demo_available(request) or (mini_local_upload_enabled
            and (host_bridge_available or wechat_login_available)
            and (request.url.scheme == "https" or local_request(request)))

    @app.get("/api/mini/capabilities")
    def mini_capabilities(request: Request, conn=Depends(get_db)):
        demo = mini_demo_available(request)
        school_payment = bool(native_checkout and native_checkout.mini_ready(conn, request))
        return {"school_payment_available": school_payment, "simulation_available": demo,
                **({"demo_workspace_available": True} if demo else {}),
                "wechat_login_available": wechat_login_available,
                "local_upload_available": mini_local_upload_available(request)}

    @app.post("/api/mini/session", dependencies=[Depends(require_mini_demo)])
    def mini_session(response: Response, x_session_token: str = Header(default=""), conn=Depends(get_db)):
        response.headers["Cache-Control"] = "no-store"
        token = x_session_token
        with transaction(conn):
            digest = hashlib.sha256(token.encode()).hexdigest()
            known = re.fullmatch(r"[A-Za-z0-9_-]{43}", token) and conn.execute("""
                SELECT EXISTS(SELECT 1 FROM mini_demo_sessions WHERE token_hash=?) OR
                       EXISTS(SELECT 1 FROM guest_sessions WHERE token_hash=?) OR
                       EXISTS(SELECT 1 FROM orders WHERE owner=?) OR EXISTS(SELECT 1 FROM files WHERE owner=?)""",
                (digest, digest, digest, digest)).fetchone()[0]
            if not known:
                token = secrets.token_urlsafe(32)
                digest = hashlib.sha256(token.encode()).hexdigest()
            conn.execute("INSERT OR IGNORE INTO mini_demo_sessions(token_hash) VALUES (?)", (digest,))
        return {"token": token}

    def demo_account(request: Request, x_session_token: str = Header(default=""), conn=Depends(get_db)):
        if mini_demo_available(request) and re.fullmatch(r"[A-Za-z0-9_-]{43}", x_session_token):
            digest = hashlib.sha256(x_session_token.encode()).hexdigest()
            if conn.execute("SELECT 1 FROM mini_demo_sessions WHERE token_hash=?", (digest,)).fetchone():
                return "demo:" + digest
        return None

    def issue_mini_session(conn, account):
        token = "cp1." + secrets.token_urlsafe(32)
        expires_at = after(15)
        with transaction(conn):
            conn.execute("DELETE FROM mini_host_sessions WHERE expires_at<=?", (utc_now(),))
            conn.execute("INSERT INTO mini_host_sessions VALUES (?,?,?)",
                         (hashlib.sha256(token.encode()).hexdigest(), account, expires_at))
        return {"token": token, "expires_in": 900, "expires_at": expires_at}

    def wechat_account_key(openid):
        return hashlib.sha256(f"{wechat_app_id}:{openid}".encode()).hexdigest()

    def resolve_mini_payer(code, order_owner):
        openid = wechat_mini_login.exchange_code(wechat_app_id, wechat_app_secret, code)
        if not hmac.compare_digest(("wechat:" + wechat_account_key(openid)).encode(), order_owner.encode()):
            raise HTTPException(403, "付款微信与当前打印订单账号不一致，请重新登录后核对。")
        return openid

    @app.post("/api/mini/host/session")
    def mint_host_session(body: HostSessionInput, request: Request, conn=Depends(get_db)):
        if not host_bridge_available:
            raise HTTPException(503, "学校登录对接尚未配置。")
        if request.url.scheme != "https" and not local_request(request):
            raise HTTPException(403, "请通过学校后台的 HTTPS 连接换取打印会话。")
        if not hmac.compare_digest(bearer(request).encode(), host_bridge_token.encode()):
            raise HTTPException(401, "学校后台身份验证失败。")
        # The school backend supplies the subject of its authenticated user.
        account = "school:" + hashlib.sha256(body.subject.encode()).hexdigest()
        return issue_mini_session(conn, account)

    @app.post("/api/mini/wechat/session")
    def mint_wechat_session(body: WechatMiniSessionInput, request: Request, conn=Depends(get_db)):
        if not wechat_login_available:
            raise HTTPException(503, "打印服务尚未开通微信登录。")
        if request.url.scheme != "https" and not local_request(request):
            raise HTTPException(403, "请通过学校打印服务的 HTTPS 地址登录。")
        openid = wechat_mini_login.exchange_code(wechat_app_id, wechat_app_secret, body.code)
        # Derive a stable owner without retaining or returning WeChat identifiers and session_key.
        account_key = wechat_account_key(openid)
        return {**issue_mini_session(conn, "wechat:" + account_key), "account_key": account_key}

    @app.post("/api/guest/session")
    def guest_session(x_session_token: str = Header(default=""), conn=Depends(get_db)):
        token_hash = session_hash(x_session_token)
        with transaction(conn):
            guest = conn.execute("SELECT g.* FROM guests g JOIN guest_sessions s ON s.guest_id=g.id WHERE s.token_hash=?", (token_hash,)).fetchone()
            if guest:
                conn.execute("UPDATE guests SET last_seen=? WHERE id=?", (utc_now(), guest["id"]))
                return {"guest_id": guest["id"], "recovery_code": None, "created": False}
            # First use of the old browser token adopts its existing V0.1 files/orders.
            guest = conn.execute("SELECT * FROM guests WHERE owner=?", (token_hash,)).fetchone()
            code = None
            if not guest:
                guest_id, code, now = new_id(), "CPG1-" + secrets.token_urlsafe(32), utc_now()
                conn.execute("INSERT INTO guests VALUES (?,?,?,?,?)", (guest_id, token_hash, hashlib.sha256(code.encode()).hexdigest(), now, now))
                add_event(conn, None, "guest_created", "已创建可通过独立凭据找回的访客身份", "student", {"guest_id": guest_id})
            else:
                guest_id = guest["id"]
            conn.execute("INSERT INTO guest_sessions VALUES (?,?,?,?)", (token_hash, guest_id, utc_now(), utc_now()))
        return {"guest_id": guest_id, "recovery_code": code, "created": code is not None}

    @app.get("/api/guest/session")
    def guest_profile(x_session_token: str = Header(default=""), conn=Depends(get_db)):
        token_hash = session_hash(x_session_token)
        row = conn.execute("SELECT g.id,g.created_at FROM guests g JOIN guest_sessions s ON s.guest_id=g.id WHERE s.token_hash=?", (token_hash,)).fetchone()
        if not row:
            raise HTTPException(404, "尚未初始化访客身份")
        return {"guest_id": row["id"], "created_at": row["created_at"]}

    @app.post("/api/guest/recover")
    def recover_guest(body: RecoveryInput, request: Request, x_session_token: str = Header(default=""), conn=Depends(get_db)):
        token_hash = session_hash(x_session_token)
        host = request.client.host if request.client else "local"
        with recovery_lock:
            bucket = recovery_attempts[host]
            now = time.monotonic()
            while bucket and bucket[0] < now - 60:
                bucket.popleft()
            if len(bucket) >= 20:
                raise HTTPException(429, "尝试过于频繁，请一分钟后再试")
            bucket.append(now)
        code = body.recovery_code.strip()
        if not re.fullmatch(r"(?:CPG1|NYG1)-[A-Za-z0-9_-]{43}", code):
            raise HTTPException(401, "访客凭据无效，请检查完整内容；不能仅使用订单编号找回")
        with transaction(conn):
            guest = conn.execute("SELECT * FROM guests WHERE recovery_hash=?", (hashlib.sha256(code.encode()).hexdigest(),)).fetchone()
            if not guest:
                raise HTTPException(401, "访客凭据无效，请检查完整内容；不能仅使用订单编号找回")
            conn.execute("INSERT INTO guest_sessions VALUES (?,?,?,?) ON CONFLICT(token_hash) DO UPDATE SET guest_id=excluded.guest_id,last_seen=excluded.last_seen",
                         (token_hash, guest["id"], utc_now(), utc_now()))
            conn.execute("UPDATE guests SET last_seen=? WHERE id=?", (utc_now(), guest["id"]))
            add_event(conn, None, "guest_recovered", "已凭独立访客凭据恢复此浏览器访问", "student", {"guest_id": guest["id"]})
        return {"guest_id": guest["id"], "recovered": True}

    @app.post("/api/guest/recovery/rotate")
    def rotate_recovery(x_session_token: str = Header(default=""), conn=Depends(get_db)):
        token_hash = session_hash(x_session_token)
        with transaction(conn):
            guest = conn.execute("SELECT g.id FROM guests g JOIN guest_sessions s ON s.guest_id=g.id WHERE s.token_hash=?", (token_hash,)).fetchone()
            if not guest:
                raise HTTPException(409, "请先初始化访客身份")
            code = "CPG1-" + secrets.token_urlsafe(32)
            conn.execute("UPDATE guests SET recovery_hash=?,last_seen=? WHERE id=?", (hashlib.sha256(code.encode()).hexdigest(), utc_now(), guest["id"]))
            add_event(conn, None, "guest_recovery_rotated", "已重新生成访客找回凭据，旧凭据已失效", "student", {"guest_id": guest["id"]})
        return {"guest_id": guest["id"], "recovery_code": code}

    @app.get("/api/settings")
    @app.get("/api/admin/settings", dependencies=[Depends(require_admin)])
    def get_settings(conn=Depends(get_db)):
        return {**current_settings(conn), "payment_mode": "simulated", "physical_printing_verified": False,
                "max_upload_bytes": MAX_BYTES, "max_pages": MAX_PAGES}

    @app.put("/api/admin/settings", dependencies=[Depends(require_admin)])
    def update_settings(body: SettingsInput, conn=Depends(get_db)):
        with transaction(conn):
            before = current_settings(conn)
            conn.execute("UPDATE app_settings SET quote_minutes=?,unpaid_minutes=?,held_hours=?,updated_at=? WHERE id=1",
                         (body.quote_minutes, body.unpaid_minutes, body.held_hours, utc_now()))
            add_event(conn, None, "settings_updated", "更新新订单的报价、待付款和待释放有效期；既有截止时间保持不变", "admin", {"before": before, "after": body.model_dump()})
        return get_settings(conn)

    @app.get("/api/devices")
    def get_devices(conn=Depends(get_db)):
        return {"devices": devices_list(conn)}

    @app.get("/api/print-points")
    def print_points(conn=Depends(get_db)):
        physical = physical_availability(conn)
        return {"devices": [public_print_point(row, physical) for row in devices_list(conn)]}

    @app.get("/api/physical-trial")
    def physical_trial_status(conn=Depends(get_db)):
        status = physical_availability(conn)
        # Keep older cached clients working while they switch to the current student page.
        status.update(approval_required=False, wechat_only=False, browser_allowed=True,
                      browser_block_reason=None, daily_limit_used=False,
                      max_pages=MAX_PAGES, max_copies=MAX_COPIES)
        return status

    @app.get("/api/print-points/{device_id}/entry")
    def print_point_entry(device_id: str, conn=Depends(get_db)):
        physical = physical_availability(conn)
        device = next((public_print_point(row, physical) for row in devices_list(conn) if row["id"] == device_id), None)
        if not device:
            raise HTTPException(404, "打印点不存在")
        entry_path = "/?device=" + url_quote(device_id, safe="")
        origin = public_base(conn)
        return {"device": device, "entry_path": entry_path, "entry_url": origin + entry_path if origin else None,
                "available": device["available"], "unavailable_reason": device["unavailable_reason"]}

    @app.get("/api/admin/mini-code/{device_id}", dependencies=[Depends(require_admin)])
    def print_point_mini_code(device_id: str, request: Request, version: Literal["trial", "release"] = "trial",
                              conn=Depends(get_db)):
        if request.url.scheme != "https" and not local_request(request):
            raise HTTPException(403, "请在学校电脑本机或管理专用 HTTPS 地址下载小程序码。")
        if not wechat_login_available:
            raise HTTPException(503, "请先在打印后台配置学校小程序的微信登录。")
        device = conn.execute("SELECT mode FROM devices WHERE id=?", (device_id,)).fetchone()
        if not device or device["mode"] != "windows":
            raise HTTPException(404, "该编号没有对应的实体打印点。")
        image = wechat_mini_codes.generate_print_point_code(wechat_app_id, wechat_app_secret, device_id, version)
        return Response(image, media_type="image/png", headers={
            "Content-Disposition": f'attachment; filename="campus-print-{device_id}-{version}.png"',
        })

    @app.get("/api/admin/deployment", dependencies=[Depends(require_admin)])
    def deployment(conn=Depends(get_db)):
        row = dict(conn.execute("SELECT * FROM deployment_settings WHERE id=1").fetchone())
        effective, source = effective_deployment(row["public_base_url"])
        return {**row, "configured": bool(row["public_base_url"]), "publishing_performed": False, "reachability_verified": False,
                "effective_base_url": effective, "address_source": source,
                "note": "这里只记录分享地址；不会发布网站、修改监听或证明其他设备可访问。"}

    @app.put("/api/admin/deployment", dependencies=[Depends(require_admin)])
    def configure_deployment(body: DeploymentInput, conn=Depends(get_db)):
        origin = validate_public_origin(body.public_base_url)
        with transaction(conn):
            previous = conn.execute("SELECT public_base_url FROM deployment_settings WHERE id=1").fetchone()[0]
            conn.execute("UPDATE deployment_settings SET public_base_url=?,updated_at=? WHERE id=1", (origin, utc_now()))
            add_event(conn, None, "deployment_address_updated", "管理员更新分享根地址；未执行发布或修改监听", "admin", {"previous": previous, "public_base_url": origin})
        return deployment(conn)

    @app.get("/api/pricing")
    @app.get("/api/admin/pricing", dependencies=[Depends(require_admin)])
    def get_pricing(conn=Depends(get_db)):
        return {**dict(conn.execute("SELECT * FROM pricing WHERE id=1").fetchone()), "mode": "demo", "basis": "per_face"}

    @app.post("/api/files", status_code=201)
    async def upload_file(file: UploadFile = File(...), original_name: str | None = Form(default=None, max_length=512),
                          file_owner=Depends(owner), conn=Depends(get_db)):
        # WeChat may send an extensionless temporary path in the multipart filename.
        name, extension = upload_name(original_name or file.filename)
        try:
            data = await read_upload_bytes(file)
        finally:
            await file.close()

        return await run_in_threadpool(store_upload, data, extension, name, file_owner, conn)

    def store_upload(data, extension, name, file_owner, conn, *, local_upload_ticket=None):
        pdf, count, converted = uploads.format(data, extension)
        file_id = new_id()
        digest = hashlib.sha256(pdf).hexdigest()
        target = documents / f"{file_id}.pdf"
        check_disk_space(len(pdf))
        try:
            target.write_bytes(pdf)
            with transaction(conn):
                conn.execute("""INSERT INTO files (id,owner,name,page_count,size_bytes,sha256,path,kind,source_id,created_at,converted_to_pdf)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (file_id, file_owner, name, count, len(pdf), digest, target.name, "source", None, utc_now(), int(converted)))
                if local_upload_ticket:
                    mini_local_upload.complete_ticket(conn, *local_upload_ticket, file_owner, file_id, utc_now())
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return {"id": file_id, "name": name, "page_count": count, "size_bytes": len(pdf), "sha256": digest,
                "converted_to_pdf": converted, "preview_url": f"/api/files/{file_id}/content"}

    @app.post("/api/mini/demo/sample", status_code=201, dependencies=[Depends(require_mini_demo)])
    def mini_demo_sample(file_owner=Depends(owner), demo=Depends(demo_account), conn=Depends(get_db)):
        if demo is None:
            raise HTTPException(403, "请重新进入本机演示。")
        try:
            data = (ROOT / "samples" / "demo-3-pages.pdf").read_bytes()
        except FileNotFoundError:
            raise HTTPException(503, "安装包缺少示例 PDF，请重新解压完整安装包。") from None
        name, extension = upload_name("自助打印示例.pdf")
        return store_upload(data, extension, name, file_owner, conn)

    @app.get("/api/files/{file_id}")
    def file_metadata(file_id: str, file_owner=Depends(owner), conn=Depends(get_db)):
        row = conn.execute("SELECT * FROM files WHERE id=? AND owner=?", (file_id, file_owner)).fetchone()
        if not row:
            raise HTTPException(404, "文件不存在")
        document_path(row)
        return {"id": row["id"], "name": row["name"], "page_count": row["page_count"], "size_bytes": row["size_bytes"],
                "sha256": row["sha256"], "converted_to_pdf": bool(row["converted_to_pdf"]), "preview_url": f"/api/files/{file_id}/content"}

    @app.get("/api/files/{file_id}/content")
    def file_content(file_id: str, request: Request, x_session_token: str = Header(default=""), conn=Depends(get_db)):
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row or (not has_admin(request) and (not x_session_token or row["owner"] != owner(x_session_token, conn))):
            raise HTTPException(404, "文件不存在")
        return FileResponse(document_path(row), media_type="application/pdf", headers={"Content-Disposition": "inline"})

    @app.post("/api/quotes", status_code=201)
    def quote(body: QuoteInput, file_owner=Depends(owner), conn=Depends(get_db)):
        source = conn.execute("SELECT * FROM files WHERE id=? AND owner=? AND kind='source'", (body.file_id, file_owner)).fetchone()
        if not source:
            raise HTTPException(404, "原始文件不存在")
        try:
            selected = parse_pages(body.pages, source["page_count"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        try:
            reader = PdfReader(document_path(source))
        except OSError as exc:
            raise HTTPException(410, "原始文件已不可用，请重新上传文件") from exc
        writer = PdfWriter()
        for index in selected:
            writer.add_page(reader.pages[index])
        # A new document has no source document-level scripts or attachments.
        payload = io.BytesIO()
        writer.write(payload)
        final_bytes = payload.getvalue()
        final_id, quote_id = new_id(), new_id()
        digest = hashlib.sha256(final_bytes).hexdigest()
        target = documents / f"{final_id}.pdf"
        check_disk_space(len(final_bytes))
        target.write_bytes(final_bytes)
        pricing = conn.execute("SELECT * FROM pricing WHERE id=1").fetchone()
        unit = pricing["duplex_cents" if body.duplex else "simplex_cents"]
        totals = calculate_price(len(selected), body.copies, body.duplex, unit)
        expiry, created = after(current_settings(conn)["quote_minutes"]), utc_now()
        pages_string = ",".join(str(index + 1) for index in selected)
        with transaction(conn):
            conn.execute("""INSERT INTO files (id,owner,name,page_count,size_bytes,sha256,path,kind,source_id,created_at,converted_to_pdf)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (final_id, file_owner, source["name"], len(selected),
                         len(final_bytes), digest, target.name, "final", source["id"], created, source["converted_to_pdf"]))
            conn.execute("INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (quote_id, file_owner, source["id"], final_id,
                         pages_string, len(selected), body.copies, int(body.duplex), totals["faces"], totals["sheets"], unit,
                         totals["amount_cents"], expiry, created))
        return {"id": quote_id, "final_file_id": final_id, "preview_url": f"/api/files/{final_id}/content",
                "source_page_count": source["page_count"], "page_count": len(selected), "copies": body.copies,
                "duplex": body.duplex, "pages": pages_string, **totals, "unit_face_cents": unit, "sha256": digest,
                "expires_at": expiry, "pricing_mode": "demo", "currency": "CNY"}

    @app.post("/api/orders", status_code=201)
    def create_order(body: OrderInput, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return create_print_order(body, request, order_owner, conn)

    def create_print_order(body, request, order_owner, conn, *, use_cashier=False):
        if body.payment_provider == "wechat_mini":
            if not order_owner.startswith("wechat:"):
                raise HTTPException(403, "请使用微信登录后下单。")
            if body.mode != "onsite" or body.release_mode != "immediate":
                raise HTTPException(409, "小程序目前仅支持付款后在选定打印点立即打印。")
        elif host_login or order_owner.startswith("wechat:"):
            raise HTTPException(409, "学校收款暂未开通。")
        with transaction(conn):
            expire_uncertain(conn)
            quote_row = conn.execute("SELECT * FROM quotes WHERE id=? AND owner=?", (body.quote_id, order_owner)).fetchone()
            if not quote_row:
                raise HTTPException(404, "报价不存在")
            existing = conn.execute("SELECT id,payment_provider,device_id FROM orders WHERE quote_id=?", (body.quote_id,)).fetchone()
            if existing:
                if mock_cashier.is_cashier_order(conn, existing["id"]) != use_cashier:
                    raise HTTPException(409, "此报价已通过其他收银入口下单，请查看原订单。")
                if existing["payment_provider"] != body.payment_provider:
                    raise HTTPException(409, "此报价已用其他方式下单，请重新确认打印设置。")
                if existing["device_id"] != body.device_id:
                    raise HTTPException(409, "此报价已在其他打印点下单，请查看原订单。")
                return order_dict(conn, existing["id"])
            now = utc_now()
            if quote_row["expires_at"] < now:
                raise HTTPException(409, "报价已过期，请重新确认打印设置")
            document_path(conn.execute("SELECT * FROM files WHERE id=?", (quote_row["final_file_id"],)).fetchone())
            device = conn.execute("SELECT * FROM devices WHERE id=?", (body.device_id,)).fetchone()
            if not device:
                raise HTTPException(404, "打印点不存在")
            print_status, payment_status = "awaiting_payment", "unpaid"
            charged_cents = quote_row["amount_cents"]
            expires_at = after(current_settings(conn)["unpaid_minutes"])
            release_mode = body.release_mode
            physical_agent = physical_printer = None
            created_message = "订单已创建，等待模拟付款；本版本不产生真实扣款"
            if body.payment_provider in PHYSICAL_PROVIDERS:
                target = check_live_device(conn, {"device_id": body.device_id})
                physical_agent, physical_printer = target["agent_id"], target["printer_name"]
                if body.payment_provider == "trial":
                    if paid_print_required:
                        raise HTTPException(409, "此打印点使用付费打印，请选择微信支付。")
                    print_status = "queued"
                    payment_status = "not_required"
                    charged_cents = 0
                    expires_at = None
                    release_mode = "immediate"
                    created_message = "已提交现场免费打印。"
                else:
                    if not native_checkout or not native_checkout.ready(conn):
                        raise HTTPException(409, "真实微信收款尚未满足部署与商户启用条件。")
                    if body.payment_provider == "wechat_mini":
                        native_checkout.require_mini_ready(conn, request)
                    else:
                        native_checkout.require_ready(conn, request)
                    created_message = "实体打印订单已创建，待微信支付服务端确认。"
            else:
                if device["paused"]:
                    raise HTTPException(409, "该打印点已暂停接单，请选择其他打印点")
                if device["mode"] != "simulator":
                    raise HTTPException(409, "模拟付款订单不能向真实打印设备下单，请使用获准的实体试印入口。")
                if use_cashier and not device_online(device["last_seen"]):
                    raise HTTPException(409, "打印点已离线，恢复在线后可继续下单。")
            order_id = new_id()
            number = "CP" + datetime.fromisoformat(now).strftime("%y%m%d") + order_id[:8].upper()
            conn.execute("""INSERT INTO orders (id,number,owner,quote_id,device_id,mode,release_mode,payment_status,print_status,
                created_at,updated_at,expires_at,charged_amount_cents,payment_provider,physical_agent_id,physical_printer_name)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (order_id, number, order_owner, body.quote_id, body.device_id, body.mode, release_mode, payment_status, print_status, now, now,
                 expires_at, charged_cents, body.payment_provider, physical_agent, physical_printer))
            add_event(conn, order_id, "created", created_message, "student")
            if use_cashier:
                mock_cashier.register(conn, order_id, number, charged_cents, expires_at)
            if body.payment_provider == "trial":
                record_trial_decision(conn, order_id, "approve", "免费打印已进入打印队列。",
                                      now, automatic=True)
        return order_dict(conn, order_id, include_events=True)

    @app.get("/api/orders")
    def get_orders(order_owner=Depends(owner), conn=Depends(get_db), filters=Depends(query_options), paging=Depends(pagination)):
        with transaction(conn):
            expire_uncertain(conn)
        return orders_page(conn, order_owner, **filters, **paging)

    @app.get("/api/orders/{order_id}")
    def get_order(order_id: str, order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
        return order_dict(conn, order_id, order_owner, True)

    @app.post("/api/orders/{order_id}/pay-simulated")
    def pay_simulated(order_id: str, order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
            confirm_simulated_payment(conn, order_id, order_owner)
        return order_dict(conn, order_id, include_events=True)

    @app.post("/api/mini/orders", status_code=201, dependencies=[Depends(require_mini_demo)])
    def mini_create_order(body: MiniOrderInput, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        order = OrderInput(quote_id=body.quote_id, device_id=body.device_id, payment_provider="simulated")
        return create_order(order, request, order_owner, conn)

    @app.post("/api/mini/orders/{order_id}/pay-demo", dependencies=[Depends(require_mini_demo)])
    def mini_pay_demo(order_id: str, order_owner=Depends(owner), conn=Depends(get_db)):
        return pay_simulated(order_id, order_owner, conn)

    def create_mock_cashier_order(body, request, order_owner, conn):
        order = OrderInput(quote_id=body.quote_id, device_id=body.device_id, payment_provider="simulated")
        return create_print_order(order, request, order_owner, conn, use_cashier=True)

    def checkout_metadata(session, order):
        status = "revoked" if session["revoked_at"] else ("expired" if session["expires_at"] <= utc_now() else
            ("closed" if order["print_status"] in ("cancelled", "expired") else ("paid" if order["payment_status"] == "simulated_paid" else "active")))
        return {"id": session["id"], "session_id": session["id"], "created_at": session["created_at"], "expires_at": session["expires_at"],
                "revoked_at": session["revoked_at"], "paid_at": session["paid_at"], "status": status}

    @app.post("/api/orders/{order_id}/checkout-sessions", status_code=201)
    def create_checkout(order_id: str, body: CheckoutInput = CheckoutInput(), order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
            order = order_dict(conn, order_id, order_owner)
            if order.get("cashier_mode"):
                raise HTTPException(409, "请使用此订单的模拟收银台。")
            if order["print_status"] != "awaiting_payment" or order["payment_status"] != "unpaid" or order["payment_provider"] != "simulated" or order["device_mode"] != "simulator":
                raise HTTPException(409, "仅有效的待模拟付款订单可以生成结账会话")
            limited_checkout("create:" + order_owner, 10)
            expires_at = min(after(body.ttl_minutes), order["expires_at"] or after(body.ttl_minutes))
            if expires_at <= utc_now():
                raise HTTPException(409, "订单已过期，请重新下单")
            revoke_checkouts(conn, order_id)
            session_id, token, now = new_id(), "CPO2-" + secrets.token_urlsafe(32), utc_now()
            conn.execute("INSERT INTO checkout_sessions VALUES (?,?,?,?,?,?,NULL,NULL,NULL)",
                         (session_id, order_id, order_owner, hashlib.sha256(token.encode()).hexdigest(), now, expires_at))
            add_event(conn, order_id, "checkout_created", "生成仅限当前订单的短期模拟结账会话，旧活动会话已撤销", "student",
                      {"session_id": session_id, "expires_at": expires_at})
            origin = public_base(conn)
        path = "/checkout#" + token
        return {"session_id": session_id, "token": token, "checkout_path": path, "checkout_url": origin + path if origin else None,
                "expires_at": expires_at, "payment_mode": "simulated", "real_payment_available": False}

    @app.get("/api/orders/{order_id}/checkout-sessions")
    def checkout_history(order_id: str, order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
            order = order_dict(conn, order_id, order_owner)
            sessions = conn.execute("SELECT * FROM checkout_sessions WHERE order_id=? ORDER BY created_at DESC,rowid DESC LIMIT 20", (order_id,)).fetchall()
        return {"sessions": [checkout_metadata(row, order) for row in sessions]}

    @app.post("/api/orders/{order_id}/checkout-sessions/{session_id}/revoke")
    def revoke_checkout(order_id: str, session_id: str, order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            order = order_dict(conn, order_id, order_owner)
            row = conn.execute("SELECT * FROM checkout_sessions WHERE id=? AND order_id=? AND owner=?", (session_id, order_id, order_owner)).fetchone()
            if not row:
                raise HTTPException(404, "结账会话不存在")
            if not row["revoked_at"]:
                conn.execute("UPDATE checkout_sessions SET revoked_at=? WHERE id=?", (utc_now(), session_id))
                add_event(conn, order_id, "checkout_revoked", "订单持有人撤销结账会话", "student", {"session_id": session_id})
            row = conn.execute("SELECT * FROM checkout_sessions WHERE id=?", (session_id,)).fetchone()
        return checkout_metadata(row, order)

    @app.get("/api/checkout")
    def read_checkout(request: Request, conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
            session = checkout_session(conn, request)
            return checkout_view(conn, session)

    @app.post("/api/checkout/pay-simulated")
    def pay_checkout(body: IdempotentInput, request: Request, conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
            session = checkout_session(conn, request)
            existing_key = conn.execute("SELECT order_id FROM checkout_receipts WHERE idempotency_key=?", (body.idempotency_key,)).fetchone()
            if existing_key and existing_key["order_id"] != session["order_id"]:
                raise HTTPException(409, "请求编号冲突，请重新生成结账请求编号")
            changed = confirm_simulated_payment(conn, session["order_id"], checkout_session_id=session["id"])
            if changed:
                conn.execute("INSERT INTO checkout_receipts VALUES (?,?,?,?,?)", (new_id(), session["id"], session["order_id"], body.idempotency_key, utc_now()))
            return checkout_view(conn, session)

    @app.post("/api/orders/{order_id}/release")
    def release_order(order_id: str, order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
            order = order_dict(conn, order_id, order_owner)
            provider = order["payment_provider"]
            if provider != "simulated" and provider not in PAID_PHYSICAL_PROVIDERS:
                raise HTTPException(409, "现场试印无需到场释放，请在订单详情查看进度。")
            if order["print_status"] == "queued":
                return order_dict(conn, order_id, include_events=True)
            expected_payment = "wechat_paid" if provider in PAID_PHYSICAL_PROVIDERS else "simulated_paid"
            if order["print_status"] != "held" or order["payment_status"] != expected_payment:
                raise HTTPException(409, "订单当前不处于待释放状态")
            device = conn.execute("SELECT * FROM devices WHERE id=?", (order["device_id"],)).fetchone()
            if device["paused"]:
                raise HTTPException(409, "打印点已暂停，请稍后释放任务")
            if provider in PAID_PHYSICAL_PROVIDERS:
                check_physical_dispatch(conn, order)
            elif device["mode"] != "simulator":
                raise HTTPException(409, "模拟付款不能派发给真实打印设备")
            conn.execute("UPDATE orders SET print_status='queued',expires_at=NULL,updated_at=? WHERE id=?", (utc_now(), order_id))
            add_event(conn, order_id, "released", "学生确认释放任务，已进入打印队列；此操作不验证物理到场", "student")
        return order_dict(conn, order_id, include_events=True)

    @app.post("/api/orders/{order_id}/cancel")
    def cancel_order(order_id: str, order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
            order = order_dict(conn, order_id, order_owner)
            if mock_cashier.unverified_receipt(conn, order_id):
                raise HTTPException(409, "模拟收银已收到付款，待核实后可查看订单。")
            if order["payment_provider"] == "trial":
                if order["print_status"] == "cancelled":
                    return order_dict(conn, order_id, include_events=True)
                if order["print_status"] not in ("awaiting_trial_approval", "queued"):
                    raise HTTPException(409, "试印已经领取、过期或完成，不能直接取消。")
                conn.execute("UPDATE orders SET print_status='cancelled',expires_at=NULL,updated_at=? WHERE id=?", (utc_now(), order_id))
                add_event(conn, order_id, "trial_cancelled", "学生取消尚未领取的实体试印。", "student")
                return order_dict(conn, order_id, include_events=True)
            if order["payment_provider"] != "simulated":
                raise HTTPException(409, "真实渠道交易不能在此本地取消，需先核验服务端交易与关单结果")
            if order["print_status"] == "cancelled":
                return order_dict(conn, order_id, include_events=True)
            if order["print_status"] not in ("awaiting_payment", "held"):
                raise HTTPException(409, "任务已进入打印流程，不能直接取消")
            if order["payment_status"] == "simulated_paid":
                record_simulated_refund(conn, order, "学生取消待释放订单，记录全额模拟退款", "student_cancel", "cancel-refund-" + order_id)
                payment = "simulated_refunded"
            else:
                payment = "unpaid"
                revoke_checkouts(conn, order_id)
            conn.execute("UPDATE orders SET print_status='cancelled',payment_status=?,updated_at=? WHERE id=?", (payment, utc_now(), order_id))
            add_event(conn, order_id, "cancelled", "订单已取消；如已模拟付款，仅记录模拟退款，不涉及资金", "student")
        return order_dict(conn, order_id, include_events=True)

    @app.get("/api/admin/overview", dependencies=[Depends(require_admin)])
    def admin_overview(conn=Depends(get_db), filters=Depends(query_options)):
        with transaction(conn):
            expire_uncertain(conn)
        result = orders_page(conn, page_size=20, **filters)
        devices = devices_list(conn)
        pending_feedback = conn.execute("SELECT COUNT(*)" + ticket_join + " WHERE " + PENDING_TICKET).fetchone()[0]
        stats = {**result["stats"], "online_devices": sum(item["online"] for item in devices), "payment_mode": "simulated",
                 "pending_feedback_count": pending_feedback}
        return {"stats": stats, "devices": devices, "recent_orders": result["orders"]}

    @app.post("/api/admin/orders/{order_id}/refund-simulated", dependencies=[Depends(require_admin)])
    def admin_refund(order_id: str, body: RefundInput, conn=Depends(get_db)):
        reason = body.reason.strip()
        if len(reason) < 3:
            raise HTTPException(400, "请填写至少 3 个字的模拟退款原因")
        with transaction(conn):
            expire_uncertain(conn)
            order = order_dict(conn, order_id)
            by_key = conn.execute("SELECT * FROM refunds WHERE idempotency_key=?", (body.idempotency_key,)).fetchone()
            if by_key:
                if by_key["order_id"] != order_id:
                    raise HTTPException(409, "退款请求编号已用于其他订单")
                return dict(by_key)
            if conn.execute("SELECT id FROM refunds WHERE order_id=?", (order_id,)).fetchone():
                raise HTTPException(409, "该订单已记录全额模拟退款，不能重复退款")
            if order["charged_amount_cents"] <= 0:
                raise HTTPException(409, "零元补打没有可退费用")
            if order["payment_provider"] != "simulated" or order["payment_status"] != "simulated_paid":
                raise HTTPException(409, "只有已确认模拟付款的订单可在此模拟退款")
            if order["print_status"] not in ("held", "queued", "simulated", "completed", "failed", "cancelled", "expired"):
                raise HTTPException(409, "任务正在执行或结果不明，请先现场核实，不能直接退款")
            result = record_simulated_refund(conn, order, reason, "admin", body.idempotency_key)
            if order["print_status"] in ("held", "queued"):
                conn.execute("UPDATE orders SET print_status='cancelled',expires_at=NULL,updated_at=? WHERE id=?", (utc_now(), order_id))
                add_event(conn, order_id, "cancelled_by_refund", "管理员退款并原子取消尚未执行的模拟任务", "admin")
        return result

    @app.get("/api/admin/refunds", dependencies=[Depends(require_admin)])
    def admin_refunds(q: str = "", conn=Depends(get_db), paging=Depends(pagination)):
        if len(q) > 200:
            raise HTTPException(400, "搜索内容最多 200 字符")
        where = " WHERE instr(o.number,?)>0 OR instr(r.reason,?)>0" if q else ""
        params = [q, q] if q else []
        join = " FROM refunds r JOIN orders o ON o.id=r.order_id "
        total = conn.execute("SELECT COUNT(*)" + join + where, params).fetchone()[0]
        rows = conn.execute("SELECT r.*,o.number AS order_number" + join + where + " ORDER BY r.created_at DESC,r.rowid DESC LIMIT ? OFFSET ?",
            [*params, paging["page_size"], (paging["page"] - 1) * paging["page_size"]]).fetchall()
        return {"refunds": [dict(row) for row in rows], **paging, "total": total, "pages": math.ceil(total / paging["page_size"])}

    @app.get("/api/admin/orders", dependencies=[Depends(require_admin)])
    def admin_orders(conn=Depends(get_db), filters=Depends(query_options), paging=Depends(pagination)):
        with transaction(conn):
            expire_uncertain(conn)
        return orders_page(conn, **filters, **paging)

    @app.get("/api/admin/orders/export.csv", dependencies=[Depends(require_admin)])
    def export_orders(conn=Depends(get_db), filters=Depends(query_options)):
        with transaction(conn):
            expire_uncertain(conn)
        where, params = order_filter(**filters)

        def generate():
            yield "\ufeff"
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(["订单编号", "文件名", "创建时间(UTC)", "打印状态", "支付状态", "打印点", "页数", "份数", "内容面数", "纸张数", "模拟收费(元)", "原价(元)", "关联原单", "补打原因"])
            yield output.getvalue()
            with closing(connect()) as export_conn:
                rows = export_conn.execute("""SELECT o.*,f.name AS file_name,q.page_count,q.copies,q.faces,q.sheets,
                    q.amount_cents AS nominal_amount_cents,d.name AS device_name""" + order_join +
                    " JOIN devices d ON d.id=o.device_id " + where + " ORDER BY o.created_at DESC,o.rowid DESC", params)
                for row in rows:
                    output.seek(0)
                    output.truncate(0)
                    values = [row["number"], row["file_name"], row["created_at"], row["print_status"], row["payment_status"], row["device_name"],
                              row["page_count"], row["copies"], row["faces"], row["sheets"], f"{row['charged_amount_cents']/100:.2f}",
                              f"{row['nominal_amount_cents']/100:.2f}", row["parent_order_id"] or "", row["reprint_reason"] or ""]
                    safe = []
                    for value in values:
                        text_value = str(value)
                        safe.append("'" + text_value if text_value.lstrip().startswith(("=", "+", "-", "@")) or text_value.startswith(("\t", "\r", "\n")) else text_value)
                    writer.writerow(safe)
                    yield output.getvalue()
        return StreamingResponse(generate(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="campus-print-orders.csv"'})

    @app.get("/api/admin/orders/{order_id}", dependencies=[Depends(require_admin)])
    def admin_order(order_id: str, conn=Depends(get_db)):
        with transaction(conn):
            expire_uncertain(conn)
        return order_dict(conn, order_id, include_events=True)

    @app.get("/api/admin/events", dependencies=[Depends(require_admin)])
    def admin_events(conn=Depends(get_db), paging=Depends(pagination)):
        total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        rows = conn.execute("SELECT * FROM events ORDER BY created_at DESC,rowid DESC LIMIT ? OFFSET ?",
                            (paging["page_size"], (paging["page"] - 1) * paging["page_size"])).fetchall()
        return {"events": [{**dict(row), "metadata": json.loads(row["metadata"])} for row in rows], **paging,
                "total": total, "pages": math.ceil(total / paging["page_size"])}

    @app.put("/api/admin/devices/{device_id}", dependencies=[Depends(require_admin)])
    def edit_device(device_id: str, body: DeviceInput, conn=Depends(get_db)):
        name, location = body.name.strip(), body.location.strip()
        if not name or not location:
            raise HTTPException(400, "打印点名称和地点不能为空")
        with transaction(conn):
            row = conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
            if not row:
                raise HTTPException(404, "打印点不存在")
            conn.execute("UPDATE devices SET name=?,location=?,paused=? WHERE id=?", (name, location, int(body.paused), device_id))
            add_event(conn, None, "device_updated", "管理员修改打印点信息与接单状态", "admin", {"device_id": device_id,
                "before": {key: row[key] for key in ("name", "location", "paused")}, "after": {"name": name, "location": location, "paused": body.paused}})
        return device_dict(conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone())

    def set_paused(conn, device_id, paused, actor="admin", audit=None, only_simulated=False):
        with transaction(conn):
            row = conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
            if not row or (only_simulated and row["mode"] != "simulator"):
                raise HTTPException(404, "设备不存在")
            if actor == "admin" or bool(row["paused"]) != paused:
                conn.execute("UPDATE devices SET paused=? WHERE id=?", (int(paused), device_id))
                add_event(conn, None, "device_paused" if paused else "device_resumed", "暂停接单" if paused else "恢复接单",
                          actor, {"device_id": device_id, **(audit or {})})
            return device_dict(conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone())

    @app.post("/api/admin/devices/{device_id}/pause", dependencies=[Depends(require_admin)])
    def pause_device(device_id: str, body: PauseInput, conn=Depends(get_db)):
        return set_paused(conn, device_id, body.paused)

    def was_manually_resolved(conn, order_id):
        return conn.execute("SELECT 1 FROM events WHERE order_id=? AND type='manual_resolution' LIMIT 1", (order_id,)).fetchone() is not None

    def has_execution_evidence(conn, order):
        return conn.execute("""SELECT 1 FROM executions WHERE task_id=? AND device_id=?
            AND status IN ('submitted','needs_confirmation') LIMIT 1""", (order["id"], order["device_id"])).fetchone() is not None

    def resolution_options(conn, order):
        eligible = order["print_status"] in ("submitted", "needs_confirmation", "failed") and not was_manually_resolved(conn, order["id"])
        return {"can_confirm_failed": eligible, "can_confirm_completed": eligible and
                (order["simulation"] or has_execution_evidence(conn, order))}

    def record_resolution(conn, order, body, teacher=None):
        if len(body.reason.strip()) < 3:
            raise HTTPException(400, "请填写至少 3 个字的现场核实原因")
        order_id = order["id"]
        outcome = "simulated" if body.outcome == "completed" and order["simulation"] else body.outcome
        if teacher and was_manually_resolved(conn, order_id):
            if order["print_status"] == outcome:
                return
            raise HTTPException(409, "此订单已有人工核实结果，请刷新。")
        if order["print_status"] not in ("submitted", "needs_confirmation", "failed"):
            raise HTTPException(409, "只有已提交、异常或待确认任务可以人工核实")
        physical = not order["simulation"] if teacher else order["payment_provider"] in PHYSICAL_PROVIDERS
        if body.outcome == "completed" and physical and not has_execution_evidence(conn, order):
            raise HTTPException(409, "未找到已提交或待核实的实体执行记录，不能标记为已出纸。")
        now = utc_now()
        conn.execute("UPDATE orders SET print_status=?,updated_at=? WHERE id=?", (outcome, now, order_id))
        conn.execute("UPDATE executions SET status=?,updated_at=? WHERE task_id=?", (outcome, now, order_id))
        actor = "mini_admin" if teacher else "admin"
        add_event(conn, order_id, "manual_resolution", body.reason, actor, {"outcome": outcome, "simulation": order["simulation"]})
        if teacher:
            # The student's order timeline must not disclose the teacher's account identifier.
            add_event(conn, None, "mini_admin_resolution", "老师已现场核实订单", actor,
                      {"account_key": teacher, "order_id": order_id, "outcome": outcome})

    @app.post("/api/admin/orders/{order_id}/resolve", dependencies=[Depends(require_admin)])
    def resolve_order(order_id: str, body: ResolveInput, conn=Depends(get_db)):
        with transaction(conn):
            record_resolution(conn, order_dict(conn, order_id), body)
        return order_dict(conn, order_id, include_events=True)

    @app.post("/api/admin/orders/{order_id}/trial-decision", dependencies=[Depends(require_admin)])
    def decide_trial(order_id: str, body: TrialDecisionInput, conn=Depends(get_db)):
        reason = body.reason.strip()
        if len(reason) < 3:
            raise HTTPException(400, "请填写至少 3 个字的试印审批理由。")
        with transaction(conn):
            expire_uncertain(conn)
            order = order_dict(conn, order_id)
            if order["payment_provider"] != "trial":
                raise HTTPException(409, "此订单不属于实体试印。")
            previous = conn.execute("SELECT decision FROM trial_decisions WHERE order_id=?", (order_id,)).fetchone()
            if previous:
                if previous["decision"] == body.decision:
                    return order_dict(conn, order_id, include_events=True)
                raise HTTPException(409, "试印已作出一次审批决定。尚未领取的订单可由学生取消。")
            if order["print_status"] != "awaiting_trial_approval":
                raise HTTPException(409, "试印已取消或过期，无法审批。")
            if body.decision == "approve":
                check_live_device(conn, order)
                document = conn.execute("SELECT * FROM files WHERE id=?", (order["final_file_id"],)).fetchone()
                document_path(document)
                if order["amount_cents"] != 0 or (not order["trial_request"] and (order["page_count"] != 1 or order["copies"] != 1)):
                    raise HTTPException(409, "订单不符合实体试印范围，无法批准。")
                next_status, deadline = "queued", after(TRIAL_DECISION_MINUTES)
            else:
                next_status, deadline = "cancelled", None
            now = utc_now()
            conn.execute("UPDATE orders SET print_status=?,expires_at=?,updated_at=? WHERE id=?", (next_status, deadline, now, order_id))
            record_trial_decision(conn, order_id, body.decision, reason, now)
        return order_dict(conn, order_id, include_events=True)

    @app.post("/api/admin/orders/{order_id}/reprint", dependencies=[Depends(require_admin)], status_code=201)
    def authorize_reprint(order_id: str, body: ReprintInput, conn=Depends(get_db)):
        reason = body.reason.strip()
        if len(reason) < 3:
            raise HTTPException(400, "请填写至少 3 个字的补打原因")
        with transaction(conn):
            expire_uncertain(conn)
            original = order_dict(conn, order_id)
            existing = conn.execute("SELECT id,parent_order_id FROM orders WHERE reprint_key=?", (body.idempotency_key,)).fetchone()
            if existing:
                if existing["parent_order_id"] != order_id:
                    raise HTTPException(409, "此补打请求编号已用于其他订单")
                return order_dict(conn, existing["id"], include_events=True)
            if original["payment_provider"] != "simulated" or original["print_status"] not in ("failed", "simulated", "completed") or original["payment_status"] != "simulated_paid":
                raise HTTPException(409, "仅已模拟付款且结果已确认的异常或完成订单可以授权补打；待确认任务请先现场核实")
            device_id = body.device_id or original["device_id"]
            device = conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
            if not device or device["paused"] or device["mode"] != "simulator":
                raise HTTPException(409, "请选择正在接单的模拟打印点；当前未开放真实设备补打")
            old_quote = conn.execute("SELECT * FROM quotes WHERE id=?", (original["quote_id"],)).fetchone()
            document_path(conn.execute("SELECT * FROM files WHERE id=?", (old_quote["final_file_id"],)).fetchone())
            quote_id, replacement_id, now = new_id(), new_id(), utc_now()
            conn.execute("INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (quote_id, old_quote["owner"], old_quote["source_id"], old_quote["final_file_id"],
                old_quote["pages"], old_quote["page_count"], old_quote["copies"], old_quote["duplex"], old_quote["faces"], old_quote["sheets"],
                old_quote["unit_face_cents"], old_quote["amount_cents"], after(current_settings(conn)["quote_minutes"]), now))
            number = "CP" + datetime.now(timezone.utc).strftime("%y%m%d") + replacement_id[:8].upper()
            owner_value = conn.execute("SELECT owner FROM orders WHERE id=?", (order_id,)).fetchone()["owner"]
            conn.execute("""INSERT INTO orders (id,number,owner,quote_id,device_id,mode,release_mode,payment_status,print_status,
                created_at,updated_at,parent_order_id,reprint_reason,reprint_key,charged_amount_cents,payment_provider)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (replacement_id, number, owner_value, quote_id, device_id, original["mode"], "immediate", "simulated_paid", "queued",
                now, now, order_id, reason, body.idempotency_key, 0, payment_provider.name))
            add_event(conn, order_id, "reprint_authorized", reason, "admin", {"replacement_order_id": replacement_id, "additional_charge_cents": 0})
            add_event(conn, replacement_id, "replacement_created", reason, "admin", {"parent_order_id": order_id, "additional_charge_cents": 0})
        return order_dict(conn, replacement_id, include_events=True)

    def insert_ticket(conn, order_id, ticket_owner, category, description, *, print_issue=None):
        ticket_id, now = new_id(), utc_now()
        conn.execute("""INSERT INTO tickets
            (id,order_id,owner,category,description,status,resolution,created_at,updated_at,print_issue)
            VALUES (?,?,?,?,?,'open','',?,?,?)""", (ticket_id, order_id, ticket_owner, category,
                                                    description, now, now, print_issue))
        add_event(conn, order_id, "ticket_created", "学生提交问题反馈", "student", {"ticket_id": ticket_id, "category": category})
        return ticket_id

    @app.post("/api/mini/orders/{order_id}/feedback")
    def create_print_feedback(order_id: str, body: PrintFeedbackInput, order_owner=Depends(owner), conn=Depends(get_db)):
        with transaction(conn):
            order = order_dict(conn, order_id, order_owner)
            if order["feedback"] is not None:
                return order["feedback"]
            if not order["feedback_allowed"]:
                raise HTTPException(409, "当前订单还不能提交打印问题。")
            insert_ticket(conn, order_id, order_owner, "printing", PRINT_ISSUE_LABELS[body.reason], print_issue=body.reason)
            return {"status": "open", "reason": body.reason}

    @app.post("/api/orders/{order_id}/tickets", status_code=201)
    def create_ticket(order_id: str, body: TicketInput, ticket_owner=Depends(owner), conn=Depends(get_db)):
        description = body.description.strip()
        if len(description) < 3:
            raise HTTPException(400, "请填写至少 3 个字的问题描述")
        with transaction(conn):
            order_dict(conn, order_id, ticket_owner)
            ticket_id = insert_ticket(conn, order_id, ticket_owner, body.category, description)
        return next(row for row in ticket_rows(conn, ticket_owner, order_id) if row["id"] == ticket_id)

    @app.get("/api/tickets")
    def get_tickets(status: str = "", q: str = "", order_id: str | None = None, ticket_owner=Depends(owner), conn=Depends(get_db), paging=Depends(pagination)):
        return ticket_page(conn, ticket_owner, status=status, q=q, order_id=order_id, **paging)

    @app.get("/api/admin/tickets", dependencies=[Depends(require_admin)])
    def admin_tickets(status: str = "", q: str = "", order_id: str | None = None, conn=Depends(get_db), paging=Depends(pagination)):
        return ticket_page(conn, status=status, q=q, order_id=order_id, **paging)

    @app.get("/api/admin/tickets/{ticket_id}", dependencies=[Depends(require_admin)])
    def get_ticket(ticket_id: str, conn=Depends(get_db)):
        row = conn.execute("SELECT order_id FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row:
            raise HTTPException(404, "反馈工单不存在")
        return next(item for item in ticket_rows(conn, order_id=row["order_id"]) if item["id"] == ticket_id)

    @app.post("/api/admin/tickets/{ticket_id}/resolve", dependencies=[Depends(require_admin)])
    def resolve_ticket(ticket_id: str, body: TicketResolution, conn=Depends(get_db)):
        resolution = body.resolution.strip()
        if len(resolution) < 3:
            raise HTTPException(400, "请填写至少 3 个字的处理说明")
        with transaction(conn):
            row = conn.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            if not row:
                raise HTTPException(404, "反馈工单不存在")
            conn.execute("UPDATE tickets SET status=?,resolution=?,updated_at=? WHERE id=?", (body.status, resolution, utc_now(), ticket_id))
            add_event(conn, row["order_id"], "ticket_resolved", resolution, "admin", {"ticket_id": ticket_id, "before": row["status"], "status": body.status})
        return get_ticket(ticket_id, conn)

    @app.put("/api/admin/pricing", dependencies=[Depends(require_admin)])
    def update_pricing(body: PricingInput, conn=Depends(get_db)):
        with transaction(conn):
            conn.execute("UPDATE pricing SET simplex_cents=?,duplex_cents=?,updated_at=? WHERE id=1", (body.simplex_cents, body.duplex_cents, utc_now()))
            add_event(conn, None, "pricing_updated", "修改演示计价；既有报价和订单保持原金额", "admin", body.model_dump())
        return get_pricing(conn)

    @app.post("/api/agent/register", dependencies=[Depends(require_agent)])
    def register_agent(body: RegisterInput, request: Request, conn=Depends(get_db)):
        dedicated = verify_agent_scope(request, body.agent_id, body.mode)
        physical_ready = bool(dedicated and body.physical_ready and body.printer_name.strip())
        with transaction(conn):
            row = conn.execute("SELECT * FROM devices WHERE agent_id=?", (body.agent_id,)).fetchone()
            if row:
                device_id = row["id"]
                if row["mode"] != body.mode:
                    raise HTTPException(409, "不能改变已注册设备的执行模式，请使用新的代理编号")
                conn.execute("UPDATE devices SET printer_name=?,last_seen=?,status='ready',physical_ready=? WHERE id=?", (body.printer_name, utc_now(), int(physical_ready), device_id))
            else:
                seed = conn.execute("SELECT * FROM devices WHERE id='sim-hp-01' AND agent_id IS NULL").fetchone() if body.mode == "simulator" else None
                device_id = "sim-hp-01" if seed else "device-" + new_id()[:12]
                if seed:
                    conn.execute("UPDATE devices SET agent_id=?,printer_name=?,last_seen=? WHERE id=?", (body.agent_id, body.printer_name, utc_now(), device_id))
                else:
                    conn.execute("""INSERT INTO devices (id,agent_id,name,location,printer_name,mode,status,paused,last_seen,created_at,physical_ready)
                        VALUES (?,?,?,?,?,?,?,0,?,?,?)""", (device_id, body.agent_id, body.name, "现场位置待配置", body.printer_name, body.mode, "ready", utc_now(), utc_now(), int(physical_ready)))
        return {"agent_id": body.agent_id, "device_id": device_id, "mode": body.mode}

    @app.post("/api/agent/heartbeat", dependencies=[Depends(require_agent)])
    def agent_heartbeat(body: AgentInput, request: Request, conn=Depends(get_db)):
        dedicated = verify_agent_scope(request, body.agent_id, body.mode)
        with transaction(conn):
            row = verify_agent_device(conn, body)
            active = None
            if body.active_execution_id:
                active_row = conn.execute("SELECT id FROM executions WHERE id=? AND agent_id=? AND device_id=?", (body.active_execution_id, body.agent_id, body.device_id)).fetchone()
                active = active_row["id"] if active_row else None
            physical_ready = bool(dedicated and row["mode"] == "windows" and body.physical_ready and row["printer_name"].strip())
            conn.execute("UPDATE devices SET last_seen=?,active_execution_id=?,last_phase=?,last_error=?,outbox_pending=?,physical_ready=? WHERE id=?",
                         (utc_now(), active, body.phase, body.last_error, body.outbox_pending, int(physical_ready), body.device_id))
            expire_uncertain(conn)
            statuses = {}
            if body.tracked_execution_ids:
                placeholders = ",".join("?" for _ in body.tracked_execution_ids)
                for item in conn.execute("SELECT e.id,o.print_status FROM executions e JOIN orders o ON o.id=e.task_id " +
                    f"WHERE e.agent_id=? AND e.device_id=? AND e.id IN ({placeholders})", [body.agent_id, body.device_id, *body.tracked_execution_ids]):
                    statuses[item["id"]] = item["print_status"]
        return {"ok": True, "paused": bool(row["paused"]), "server_time": utc_now(), "retention": {"completed_pdf_hours": 24}, "execution_statuses": statuses}

    @app.post("/api/agent/tasks/claim", dependencies=[Depends(require_agent)])
    def claim_task(body: AgentInput, request: Request, conn=Depends(get_db)):
        dedicated = verify_agent_scope(request, body.agent_id, body.mode)
        with transaction(conn):
            row = verify_agent_device(conn, body)
            expire_uncertain(conn)
            if not dedicated:
                conn.execute("UPDATE devices SET last_seen=? WHERE id=?", (utc_now(), body.device_id))
            if row["paused"] or row["mode"] != ("windows" if dedicated else "simulator"):
                return {"task": None}
            if dedicated and not physical_trial.status(conn)["available"]:
                return {"task": None}
            # Windows queues can receive another job after a confirmed spooler handoff.
            # Uncertain physical executions still block further dispatch for this queue.
            active = conn.execute("""SELECT o.id FROM orders o WHERE o.device_id=? AND (
                o.print_status IN ('leased','running') OR (o.print_status='submitted' AND ?=0)
                OR (o.print_status='needs_confirmation' AND
                    (?=0 OR EXISTS (SELECT 1 FROM executions e WHERE e.task_id=o.id))))""",
                (body.device_id, int(dedicated), int(dedicated))).fetchone()
            if active:
                return {"task": None}
            if dedicated:
                task = conn.execute("""SELECT * FROM orders WHERE device_id=? AND print_status='queued'
                    AND ((payment_provider='trial' AND payment_status='not_required')
                         OR (payment_provider IN ('wechat_native','wechat_mini') AND payment_status='wechat_paid'))
                    ORDER BY created_at,rowid LIMIT 1""", (body.device_id,)).fetchone()
            else:
                task = conn.execute("SELECT * FROM orders WHERE device_id=? AND print_status='queued' AND payment_status='simulated_paid' AND payment_provider='simulated' ORDER BY created_at,rowid LIMIT 1", (body.device_id,)).fetchone()
            if not task:
                return {"task": None}
            order = order_dict(conn, task["id"])
            if dedicated:
                try:
                    check_physical_dispatch(conn, order)
                except HTTPException as exc:
                    stop_physical_dispatch(conn, order, str(exc.detail))
                    return {"task": None}
            quote_row = conn.execute("SELECT final_file_id FROM quotes WHERE id=?", (task["quote_id"],)).fetchone()
            try:
                document_path(conn.execute("SELECT * FROM files WHERE id=?", (quote_row["final_file_id"],)).fetchone())
            except HTTPException as exc:
                if exc.status_code != 410:
                    raise
                conn.execute("UPDATE orders SET print_status='failed',updated_at=? WHERE id=?", (utc_now(), task["id"]))
                add_event(conn, task["id"], "file_unavailable", "最终 PDF 已不可用；任务已停止，未派发打印，需重新上传后处理", "system")
                return {"task": None}
            execution_id, lease = new_id(), secrets.token_urlsafe(32)
            expiry, now = after(10), utc_now()
            conn.execute("INSERT INTO executions VALUES (?,?,?,?,?,?,?,?,?)", (execution_id, task["id"], body.device_id, body.agent_id, lease, "leased", expiry, now, now))
            conn.execute("UPDATE orders SET print_status='leased',updated_at=? WHERE id=?", (now, task["id"]))
            add_event(conn, task["id"], "leased", "打印代理已领取任务", "agent", {"execution_id": execution_id, "simulation": row["mode"] == "simulator"})
        return {"task": {"id": task["id"], "execution_id": execution_id, "lease_token": lease,
                         "download_url": f"/api/agent/tasks/{task['id']}/document?execution_id={execution_id}&lease_token={lease}",
                         "sha256": order["sha256"], "settings": {"copies": order["copies"], "duplex": order["duplex"], "page_range": "all", "paper": "A4"},
                         "lease_expires_at": expiry, "simulation": row["mode"] == "simulator"}}

    @app.get("/api/agent/tasks/{task_id}/document", dependencies=[Depends(require_agent)])
    def agent_document(task_id: str, execution_id: str, lease_token: str, request: Request, conn=Depends(get_db)):
        execution = conn.execute("SELECT * FROM executions WHERE id=? AND task_id=?", (execution_id, task_id)).fetchone()
        if not execution or not hmac.compare_digest(execution["lease_token"], lease_token):
            raise HTTPException(404, "执行记录不存在")
        dedicated = verify_agent_scope(request, execution["agent_id"])
        order = order_dict(conn, task_id)
        if dedicated != (order["payment_provider"] in PHYSICAL_PROVIDERS) or (order["device_mode"] == "windows" and not dedicated):
            raise HTTPException(403, "代理凭据不能下载该任务的打印文件。")
        if dedicated:
            check_physical_dispatch(conn, order)
        if execution["status"] not in ("leased", "running") or execution["lease_expires_at"] <= utc_now():
            raise HTTPException(409, "任务已过期或已结束，不能再次下载执行")
        row = conn.execute("SELECT f.* FROM files f JOIN quotes q ON q.final_file_id=f.id JOIN orders o ON o.quote_id=q.id WHERE o.id=?", (task_id,)).fetchone()
        return FileResponse(document_path(row), media_type="application/pdf")

    @app.post("/api/agent/tasks/{task_id}/report", dependencies=[Depends(require_agent)])
    def report_task(task_id: str, body: ReportInput, request: Request, conn=Depends(get_db)):
        dedicated = verify_agent_scope(request, body.agent_id)
        with transaction(conn):
            execution = conn.execute("SELECT * FROM executions WHERE id=? AND task_id=? AND agent_id=?", (body.execution_id, task_id, body.agent_id)).fetchone()
            if not execution or not hmac.compare_digest(execution["lease_token"], body.lease_token):
                raise HTTPException(404, "执行记录不存在")
            order = order_dict(conn, task_id)
            if dedicated != (order["payment_provider"] in PHYSICAL_PROVIDERS) or (order["device_mode"] == "windows" and not dedicated):
                raise HTTPException(403, "代理凭据不能回报该任务。")
            if dedicated and body.simulation:
                raise HTTPException(409, "实体执行不能回报模拟结果。")
            if dedicated and body.status == "running" and order["print_status"] in ("leased", "running"):
                if execution["lease_expires_at"] <= utc_now():
                    stop_physical_dispatch(conn, order, "打印租约已到期。")
                else:
                    try:
                        check_physical_dispatch(conn, order)
                    except HTTPException as exc:
                        stop_physical_dispatch(conn, order, str(exc.detail))
                order = order_dict(conn, task_id)
            duplicate = conn.execute("SELECT * FROM events WHERE id=?", (body.event_id,)).fetchone()
            if duplicate:
                if duplicate["order_id"] != task_id:
                    raise HTTPException(409, "事件编号已被其他订单使用")
                return {"accepted": True, "duplicate": True, "print_status": order_dict(conn, task_id)["print_status"]}
            actual_simulation = order["device_mode"] == "simulator"
            if body.status == "completed" and (not body.simulation or not actual_simulation):
                raise HTTPException(409, "实机提交不能作为实际出纸完成；请报告 submitted 并等待人工核实")
            if body.status == "submitted" and actual_simulation:
                raise HTTPException(409, "模拟设备不能报告实机已提交")
            # Once an outcome becomes uncertain or terminal, a late/out-of-order event
            # is retained as evidence but must not silently reverse the decision.
            terminal = order["print_status"] in ("simulated", "completed", "failed", "needs_confirmation", "cancelled", "submitted", "expired")
            if terminal:
                add_event(conn, task_id, "late_report", body.message or body.status, "agent", body.model_dump(exclude={"lease_token"}), body.event_id)
                return {"accepted": True, "duplicate": False, "print_status": order["print_status"], "late": True}
            if execution["lease_expires_at"] < utc_now():
                target_status = "needs_confirmation"
            else:
                target_status = "simulated" if body.status == "completed" else body.status
            if body.status == "running" and execution["status"] != "leased":
                raise HTTPException(409, "任务已进入执行阶段，不能再次开始")
            if body.status in ("completed", "submitted") and execution["status"] != "running":
                raise HTTPException(409, "必须先成功报告 running，再报告打印结果")
            conn.execute("UPDATE executions SET status=?,updated_at=? WHERE id=?", (target_status, utc_now(), body.execution_id))
            conn.execute("UPDATE orders SET print_status=?,updated_at=? WHERE id=?", (target_status, utc_now(), task_id))
            message = body.message or {"running": "正在处理打印任务", "simulated": "模拟打印完成，未真实出纸", "submitted": "已提交打印驱动，实际出纸待人工核实", "failed": "打印任务失败", "needs_confirmation": "执行结果待人工核实"}[target_status]
            add_event(conn, task_id, target_status, message, "agent", body.model_dump(exclude={"lease_token"}), body.event_id)
        return {"accepted": True, "duplicate": False, "print_status": target_status}

    install_mini_admin(app, storage=storage, owner=owner, get_db=get_db, local_request=local_request, demo_account=demo_account,
                       devices_list=devices_list, set_paused=set_paused, transaction=transaction,
                       expire_execution_leases=expire_execution_leases, resolution_options=resolution_options,
                       record_resolution=record_resolution)

    # Maintenance owns its composed lifespan, data lock, backups and retention.
    from .maintenance import install_maintenance
    install_maintenance(app, storage, database, require_admin, uploads.policy)
    mock_cashier.install(app, enabled=mini_demo, require_demo=require_mini_demo, get_db=get_db, owner=owner,
                         device_online=device_online,
                         connect=connect, transaction=transaction, make_order=create_mock_cashier_order,
                         confirm_payment=confirm_simulated_payment, add_event=add_event, utc_now=utc_now)
    from .payments_gateway import install_payment_readiness
    install_payment_readiness(app, require_admin)
    from .native_checkout import initialize_native_checkout, install_native_checkout
    with closing(connect()) as conn, transaction(conn):
        initialize_native_checkout(conn)
    native_checkout = install_native_checkout(app, get_db=get_db, transaction=transaction, owner=owner,
        require_admin=require_admin, order_dict=order_dict, add_event=add_event, check_live_device=check_live_device,
        checkout_config=native_checkout_config, gateway=native_gateway,
        mini_app_id=wechat_app_id if mini_payment_enabled and wechat_login_available else "",
        resolve_mini_payer=resolve_mini_payer, connect=connect)

    # One origin serves the built Vue application and API; API misses stay 404.
    frontend_dist = ROOT / "frontend" / "dist"
    mini_local_upload.install(app, frontend_dist=frontend_dist, enabled=mini_local_upload_available,
        get_db=get_db, transaction=transaction, owner=owner, demo_account=demo_account,
        mini_demo_available=mini_demo_available, after=after, utc_now=utc_now, store_upload=store_upload,
        file_metadata=file_metadata)
    if (frontend_dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        target = (frontend_dist / path).resolve()
        if (path == mini_local_upload.PAGE_DIRECTORY or path.startswith(mini_local_upload.PAGE_DIRECTORY + "/")
                or target.is_relative_to(frontend_dist.resolve() / mini_local_upload.PAGE_DIRECTORY)):
            raise HTTPException(404, "本机文件上传页面不存在。")
        if target.is_relative_to(frontend_dist.resolve()) and target.is_file():
            return FileResponse(target)
        index = frontend_dist / "index.html"
        if index.is_file():
            return FileResponse(index)
        raise HTTPException(404, "前端尚未构建，请先运行前端构建命令")

    return app


app = create_app()
