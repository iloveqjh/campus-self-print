"""Persist and reconcile WeChat Native and Mini Program payments."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import logging
import os
import re
import sqlite3
from urllib.parse import urlsplit
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .payments_gateway import GatewayError, GatewayVerificationError, MAX_MESSAGE, WechatConfig, WechatPayV3


PROVIDER = "wechat_native"
MINI_PROVIDER = "wechat_mini"
NOTIFY_PATH = "/api/payment/wechat-native/notify"
ORDER_PATH = "/api/orders/{order_id}/payment/wechat-native"
MINI_ORDER_PATH = "/api/mini/payment/{order_id}"
PROVIDERS_BY_CHANNEL = {"native": PROVIDER, "jsapi": MINI_PROVIDER}
TRADE_TYPES = {"native": "NATIVE", "jsapi": "JSAPI"}
CREATE_LEASE_SECONDS = 45
QUERY_INTERVAL_SECONDS = 5
MINI_QUERY_INTERVAL_SECONDS = 30
MINI_QUERY_GRACE_MINUTES = 15
MINI_QUERY_BATCH_SIZE = 4
STATES_PROHIBITING_CLOSE = {"paid", "review"}


class MiniPaymentInput(BaseModel):
    code: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")


def payer_fingerprint(appid: str, openid) -> str | None:
    if isinstance(openid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", openid):
        return hashlib.sha256(f"{appid}:{openid}".encode()).hexdigest()
    return None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def parse_time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        return None
    return result if result.tzinfo is not None else None


def https_origin(value: str, *, permit_path: bool = False) -> str:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or c in "\\%?#" for c in value):
        raise ValueError("invalid HTTPS origin")
    parts = urlsplit(value)
    host = parts.hostname or ""
    labels = host.split(".")
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443) or len(host) > 253 or len(labels) < 2
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
            or labels[-1] in {"local", "localhost", "internal", "invalid", "test", "example"}
            or (not permit_path and parts.path not in ("", "/"))):
        raise ValueError("invalid HTTPS origin")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return f"https://{host}"
    raise ValueError("payment requires a public domain")


@dataclass(frozen=True)
class NativeCheckoutConfig:
    origin: str
    trial_agent_id: str
    live_enabled: bool = True
    native_enabled: bool = True

    @classmethod
    def from_environment(cls, env=None):
        values = os.environ if env is None else env
        enabled = values.get("WECHAT_PAY_LIVE_ENABLED") == "1"
        agent_id = values.get("PRINT_TRIAL_AGENT_ID", "")
        if values.get("PRINT_PHYSICAL_TRIAL") != "1":
            agent_id = ""
        if agent_id and not re.fullmatch(r"[A-Za-z0-9_-]{3,100}", agent_id):
            agent_id = ""
        try:
            origin = https_origin(values.get("WECHAT_PAY_PUBLIC_ORIGIN", ""))
        except ValueError:
            message = "尚未配置正式公网 HTTPS 支付地址。" if enabled else "真实微信付款尚未显式开启。"
            raise ValueError(message) from None
        return cls(origin=origin, trial_agent_id=agent_id, live_enabled=enabled,
                   native_enabled=values.get("WECHAT_PAY_NATIVE_ENABLED") != "0")


def initialize_native_checkout(conn):
    """Add tables without committing the caller's migration transaction."""
    conn.execute("""CREATE TABLE IF NOT EXISTS native_payments (
        order_id TEXT PRIMARY KEY REFERENCES orders(id), out_trade_no TEXT UNIQUE NOT NULL,
        mchid TEXT NOT NULL, appid TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
        currency TEXT NOT NULL CHECK(currency = 'CNY'), status TEXT NOT NULL CHECK(status IN
            ('creating','pending','unknown','paid','closed','review')),
        code_url TEXT, transaction_id TEXT UNIQUE, success_time TEXT, review_reason TEXT,
        expires_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        last_query_at TEXT, close_requested_at TEXT,
        channel TEXT NOT NULL DEFAULT 'native', prepay_id TEXT, payer_hash TEXT
    )""")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(native_payments)")}
    # Preserve Native payment and reconciliation state in existing databases.
    for name, definition in {"channel": "TEXT NOT NULL DEFAULT 'native'", "prepay_id": "TEXT", "payer_hash": "TEXT"}.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE native_payments ADD COLUMN {name} {definition}")
    conn.execute("""CREATE TABLE IF NOT EXISTS native_payment_notices (
        event_id TEXT PRIMARY KEY, out_trade_no TEXT, event_fingerprint TEXT NOT NULL,
        outcome TEXT NOT NULL, received_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS native_payments_review
        ON native_payments(status, updated_at)""")


def hold_native_payments_after_restore(conn):
    """Mute copied QR codes and require finance review before reusing live records."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_payments'").fetchone():
        return
    now = stamp(utc_now())
    columns = {row[1] for row in conn.execute("PRAGMA table_info(native_payments)")}
    clear_prepay = ", prepay_id=NULL" if "prepay_id" in columns else ""
    conn.execute(f"""UPDATE native_payments SET status='review', code_url=NULL{clear_prepay},
        review_reason='备份恢复后须从微信商户后台核实交易和打印情况。', updated_at=?
        WHERE status IN ('creating','pending','unknown','review') OR
            (status='paid' AND order_id IN (SELECT id FROM orders WHERE print_status NOT IN
                ('completed','failed','cancelled','expired')))""", (now,))
    conn.execute("""UPDATE orders SET payment_status='wechat_review',updated_at=?
        WHERE payment_provider IN (?,?) AND payment_status<>'wechat_paid'
        AND id IN (SELECT order_id FROM native_payments WHERE status='review')""", (now, PROVIDER, MINI_PROVIDER))


class NativeCheckout:
    def __init__(self, *, transaction, order_dict, add_event, check_live_device,
                 checkout_config=None, gateway=None, clock=utc_now, mini_app_id="", resolve_mini_payer=None):
        self.transaction = transaction
        self.order_dict = order_dict
        self.add_event = add_event
        self.check_live_device = check_live_device
        self.clock = clock
        self.mini_app_id = mini_app_id
        self.resolve_mini_payer = resolve_mini_payer
        self.config = None
        self.gateway = None
        self.disabled_reason = "真实微信付款尚未显式开启。"
        try:
            config = checkout_config or NativeCheckoutConfig.from_environment()
            origin = https_origin(config.origin)
            agent_id = config.trial_agent_id if re.fullmatch(r"[A-Za-z0-9_-]{3,100}", config.trial_agent_id) else ""
            can_transact = config.live_enabled and bool(agent_id)
            candidate = gateway or WechatPayV3(WechatConfig.from_environment(), allow_network=can_transact)
            if candidate.config.notify_url != origin + NOTIFY_PATH:
                raise ValueError("支付通知地址必须与正式支付站点及通知路径一致。")
            self.config = NativeCheckoutConfig(origin, agent_id, config.live_enabled, config.native_enabled)
            self.gateway = candidate
        except GatewayError:
            self.disabled_reason = "微信商户配置或密钥文件尚未准备好。"
        except ValueError as exc:
            self.disabled_reason = str(exc)

    def ready(self, conn) -> bool:
        if self.config is None or not self.config.live_enabled or not self.config.trial_agent_id:
            return False
        row = conn.execute("SELECT public_base_url FROM deployment_settings WHERE id=1").fetchone()
        try:
            return bool(row and https_origin(row["public_base_url"]) == self.config.origin)
        except ValueError:
            return False

    def native_ready(self, conn) -> bool:
        return self.ready(conn) and self.config.native_enabled

    def capabilities(self, conn, request=None, *, mini=False) -> dict:
        provider = MINI_PROVIDER if mini else PROVIDER
        ready = self.mini_ready(conn) if mini else self.native_ready(conn)
        if not self.config:
            reason = self.disabled_reason
        elif not self.config.live_enabled:
            reason = "真实微信付款尚未显式开启。"
        elif not self.config.trial_agent_id:
            reason = "尚未明确配置实体打印试点和指定打印代理。"
        elif not self.ready(conn):
            reason = "正式支付站点与部署配置尚未匹配。"
        elif not ready:
            reason = "学校小程序与微信商户的 AppID 配置尚未匹配。" if mini else "网页微信扫码支付尚未开放。"
        elif request is not None and not self._matching_request(request):
            ready = False
            reason = "请从正式 HTTPS 支付站点打开。"
        else:
            reason = "限指定校园打印试点设备使用。"
            device = conn.execute("SELECT id FROM devices WHERE agent_id=? AND mode='windows'",
                                  (self.config.trial_agent_id,)).fetchone()
            if not device:
                ready = False
                reason = "指定的 Windows 打印代理尚未注册。"
            else:
                try:
                    self.check_live_device(conn, {"device_id": device["id"]})
                except HTTPException as exc:
                    ready = False
                    reason = str(exc.detail)
        return {"available": ready, "reason": reason, "provider": provider, "merchant_live_verified": False}

    def _matching_request(self, request: Request) -> bool:
        try:
            return self.config is not None and https_origin(str(request.base_url)) == self.config.origin
        except ValueError:
            return False

    def require_ready(self, conn, request):
        if not self.native_ready(conn) or not self._matching_request(request):
            raise HTTPException(503, self.capabilities(conn, request)["reason"])

    def mini_ready(self, conn, request=None) -> bool:
        return bool(self.ready(conn) and self.resolve_mini_payer and self.mini_app_id
                    and self.gateway.config.appid == self.mini_app_id
                    and (request is None or self._matching_request(request)))

    def require_mini_ready(self, conn, request):
        if not self.mini_ready(conn, request):
            raise HTTPException(503, self.capabilities(conn, request, mini=True)["reason"])

    def _payment(self, conn, order_id):
        return conn.execute("SELECT * FROM native_payments WHERE order_id=?", (order_id,)).fetchone()

    def _matches_merchant(self, payment):
        return (self.gateway is not None and payment["mchid"] == self.gateway.config.mchid
                and payment["appid"] == self.gateway.config.appid)

    def has_dispatchable_payment(self, conn, order):
        payment = self._payment(conn, order["id"])
        mini = order["payment_provider"] == MINI_PROVIDER
        ready = self.mini_ready(conn) if mini else self.native_ready(conn)
        return bool(ready and order["payment_status"] == "wechat_paid" and payment
                    and PROVIDERS_BY_CHANNEL.get(payment["channel"]) == order["payment_provider"]
                    and (not mini or payment["payer_hash"])
                    and self._matches_merchant(payment) and payment["status"] == "paid"
                    and payment["transaction_id"] and payment["currency"] == "CNY"
                    and payment["amount_cents"] == order["charged_amount_cents"])

    def read_order(self, conn, order_id, order_owner=None, *, provider=PROVIDER):
        order = self.order_dict(conn, order_id, order_owner)
        if order["payment_provider"] != provider:
            raise HTTPException(409, "此订单使用其他支付方式。")
        return order

    def read_mini_order(self, conn, order_id, order_owner):
        if not re.fullmatch(r"wechat:[a-f0-9]{64}", order_owner):
            raise HTTPException(401, "请先在学校小程序登录微信。")
        return self.read_order(conn, order_id, order_owner, provider=MINI_PROVIDER)

    def view(self, conn, order, request=None, *, admin=False, include_parameters=False):
        payment = self._payment(conn, order["id"])
        mini = order["payment_provider"] == MINI_PROVIDER
        ready = self.capabilities(conn, request, mini=mini)["available"]
        result = {
            "order_id": order["id"], "status": payment["status"] if payment else "unstarted",
            "amount_cents": payment["amount_cents"] if payment else order["charged_amount_cents"],
            "currency": "CNY", "code_url": None,
            "expires_at": payment["expires_at"] if payment else order.get("expires_at"),
            "updated_at": payment["updated_at"] if payment else None,
            "order_status": order["print_status"], "payment_status": order["payment_status"],
            "live_enabled": ready,
        }
        if mini:
            result["payment_parameters"] = None
            result["can_close"] = bool(payment and not admin and self.mini_ready(conn, request)
                and self._matches_merchant(payment) and payment["channel"] == "jsapi"
                and order["print_status"] == "awaiting_payment" and order["payment_status"] == "unpaid"
                and payment["status"] in ("pending", "unknown")
                and not payment["close_requested_at"] and not payment["transaction_id"])
        if payment is None:
            return result
        ends = parse_time(payment["expires_at"])
        if (not admin and ready and self._matches_merchant(payment) and payment["status"] == "pending"
                and PROVIDERS_BY_CHANNEL.get(payment["channel"]) == order["payment_provider"]
                and not payment["close_requested_at"] and ends and ends > self.clock()):
            if mini and include_parameters and payment["prepay_id"]:
                try:
                    params = self.gateway.jsapi_parameters(payment["prepay_id"])
                except GatewayError:
                    result["status"] = "unknown"
                else:
                    result["payment_parameters"] = {key: params[key] for key in
                        ("timeStamp", "nonceStr", "package", "signType", "paySign")}
            elif not mini:
                result["code_url"] = payment["code_url"]
        if payment["status"] == "creating" and self.clock() - (parse_time(payment["updated_at"]) or self.clock()) >= timedelta(seconds=CREATE_LEASE_SECONDS):
            result["status"] = "unknown"
        if admin:
            result.update(out_trade_no=payment["out_trade_no"], transaction_id=payment["transaction_id"],
                          review_reason=payment["review_reason"], success_time=payment["success_time"])
        return result

    def create_mini(self, conn, order_id, order_owner, request, code):
        self.require_mini_ready(conn, request)
        self.read_mini_order(conn, order_id, order_owner)
        # Exchanging the short-lived login code must not hold a SQLite write transaction.
        openid = self.resolve_mini_payer(code, order_owner)
        payer_hash = payer_fingerprint(self.mini_app_id, openid)
        if not payer_hash or "wechat:" + payer_hash != order_owner:
            raise HTTPException(403, "当前微信账户与打印订单不一致。")
        return self.create(conn, order_id, order_owner, request, channel="jsapi", openid=openid, payer_hash=payer_hash)

    def create(self, conn, order_id, order_owner, request, *, channel="native", openid="", payer_hash=None):
        provider = PROVIDERS_BY_CHANNEL[channel]
        mini = channel == "jsapi"
        with self.transaction(conn):
            if mini:
                self.require_mini_ready(conn, request)
            else:
                self.require_ready(conn, request)
            order = self.read_order(conn, order_id, order_owner, provider=provider)
            payment = self._payment(conn, order_id)
            if payment is not None:
                if payment["channel"] != channel or (mini and payment["payer_hash"] != payer_hash):
                    raise HTTPException(409, "已保存的支付方式或付款账户与订单不一致，请人工核对。")
                return self.view(conn, order, request, include_parameters=mini)
            self.check_live_device(conn, order)
            now = self.clock()
            deadline = parse_time(order.get("expires_at"))
            if (order["print_status"] != "awaiting_payment" or order["payment_status"] != "unpaid"
                    or deadline is None or deadline < now + timedelta(seconds=70)):
                raise HTTPException(409, "订单已过期或不再等待付款，请刷新后核对。")
            if not 1 <= order["charged_amount_cents"] <= 100_000_000:
                raise HTTPException(409, "订单金额不符合支付要求。")
            # Retain one immutable merchant order number and amount for this order.
            expires_at = min(deadline, now + timedelta(minutes=30))
            out_trade_no = uuid.uuid4().hex
            conn.execute("""INSERT INTO native_payments
                (order_id,out_trade_no,mchid,appid,amount_cents,currency,status,expires_at,created_at,updated_at,channel,payer_hash)
                VALUES (?,?,?,?,?,'CNY','creating',?,?,?,?,?)""",
                (order_id, out_trade_no, self.gateway.config.mchid, self.gateway.config.appid,
                 order["charged_amount_cents"], stamp(expires_at), stamp(now), stamp(now), channel, payer_hash))
            self.add_event(conn, order_id, "wechat_payment_intent", "已保存微信支付请求单。", "student")

        # Network I/O follows the durable transaction. A timeout never creates a
        # second merchant order, even across processes or a machine restart.
        try:
            arguments = {"channel": channel, "expires_at": expires_at}
            if mini:
                arguments["openid"] = openid
            response = self.gateway.create_order(out_trade_no, order["charged_amount_cents"], "校园文档打印", **arguments)
        except (GatewayError, OSError):
            with self.transaction(conn):
                changed = conn.execute("""UPDATE native_payments SET status='unknown', updated_at=?
                    WHERE order_id=? AND status='creating'""", (stamp(self.clock()), order_id)).rowcount
                if changed:
                    self.add_event(conn, order_id, "wechat_create_unknown", "微信支付请求结果未确认，请查单核实。")
        else:
            with self.transaction(conn):
                conn.execute("""UPDATE native_payments SET status='pending', code_url=?, prepay_id=?, updated_at=?
                    WHERE order_id=? AND status IN ('creating','unknown') AND close_requested_at IS NULL""",
                    (None if mini else response["code_url"], response["prepay_id"] if mini else None, stamp(self.clock()), order_id))
        return self.view(conn, self.read_order(conn, order_id, order_owner, provider=provider), request, include_parameters=mini)

    def _review(self, conn, payment, reason, *, transaction_id=None, success_time=None):
        now = stamp(self.clock())
        conn.execute("""UPDATE native_payments SET status='review', code_url=NULL, prepay_id=NULL, review_reason=?,
            transaction_id=COALESCE(transaction_id,?), success_time=COALESCE(success_time,?), updated_at=?
            WHERE order_id=?""",
            (reason, transaction_id, success_time, now, payment["order_id"]))
        conn.execute("""UPDATE orders SET payment_status='wechat_review',updated_at=? WHERE id=?
            AND payment_status<>'wechat_paid'""", (now, payment["order_id"]))
        if payment["status"] != "review" or payment["review_reason"] != reason:
            self.add_event(conn, payment["order_id"], "wechat_payment_review", reason)

    def _matches_payer(self, payment, payer) -> bool:
        return bool(isinstance(payer, dict) and payment["payer_hash"] and
                    payer_fingerprint(payment["appid"], payer.get("openid")) == payment["payer_hash"])

    def _accept_paid(self, conn, payment, transaction):
        order_id = payment["order_id"]
        channel = payment["channel"]
        provider = PROVIDERS_BY_CHANNEL.get(channel)
        if not self._matches_merchant(payment):
            self._review(conn, payment, "当前商户和已冻结的商户不一致，须人工核对。")
            return "review"
        try:
            if provider is None:
                raise GatewayVerificationError("未知支付方式。")
            evidence = self.gateway.verify_paid_transaction(transaction, order_id=payment["out_trade_no"],
                                                            amount_cents=payment["amount_cents"], channel=channel)
            if channel == "jsapi" and not self._matches_payer(payment, transaction.get("payer")):
                raise GatewayVerificationError("付款账户不一致。")
        except GatewayVerificationError:
            self._review(conn, payment, "微信返回的交易与本地订单或金额不一致，须人工核对。")
            return "mismatch"
        tx_id = evidence["transaction_id"]
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", tx_id)
                or (payment["transaction_id"] and payment["transaction_id"] != tx_id)
                or conn.execute("SELECT 1 FROM native_payments WHERE transaction_id=? AND order_id<>?", (tx_id, order_id)).fetchone()):
            self._review(conn, payment, "微信交易号与已保存记录冲突，须人工核对。")
            return "mismatch"
        if payment["status"] == "paid":
            return "paid"

        paid_at = parse_time(transaction.get("success_time"))
        evidence_time = stamp(paid_at) if paid_at is not None else None
        order = self.read_order(conn, order_id, provider=provider)
        deadline = parse_time(order.get("expires_at"))
        payment_deadline = parse_time(payment["expires_at"])
        created = parse_time(payment["created_at"])
        now = self.clock()
        ready = self.mini_ready(conn) if channel == "jsapi" else self.native_ready(conn)
        if (paid_at is None or created is None or paid_at < created - timedelta(minutes=5)
                or paid_at > now + timedelta(minutes=5) or deadline is None or payment_deadline is None
                or paid_at >= min(deadline, payment_deadline) or now >= min(deadline, payment_deadline)
                or payment["status"] in ("closed", "review") or payment["close_requested_at"]
                or order["print_status"] != "awaiting_payment" or order["payment_status"] != "unpaid"
                or order["charged_amount_cents"] != payment["amount_cents"] or not ready):
            self._review(conn, payment, "已收到微信付款证据，订单逾期、正在关闭或状态有变，须人工核对。",
                         transaction_id=tx_id, success_time=evidence_time)
            return "review"
        try:
            self.check_live_device(conn, order)
        except HTTPException:
            self._review(conn, payment, "已收到微信付款证据，试点设备当前无法安全接单，须人工核对。",
                         transaction_id=tx_id, success_time=evidence_time)
            return "review"

        target = "held" if order["release_mode"] == "on_arrival" else "queued"
        held_hours = conn.execute("SELECT held_hours FROM app_settings WHERE id=1").fetchone()[0]
        expiry = stamp(now + timedelta(hours=held_hours)) if target == "held" else None
        conn.execute("""UPDATE native_payments SET status='paid', code_url=NULL, prepay_id=NULL, transaction_id=?,
            success_time=?, updated_at=? WHERE order_id=?""", (tx_id, evidence_time, stamp(now), order_id))
        conn.execute("""UPDATE orders SET payment_status='wechat_paid', print_status=?, expires_at=?, updated_at=?
            WHERE id=? AND payment_provider=?""", (target, expiry, stamp(now), order_id, provider))
        self.add_event(conn, order_id, "wechat_payment_verified", "已通过微信服务端核验付款，订单进入对应打印流程。",
                       "payment", {"provider": provider, "amount_cents": payment["amount_cents"]})
        return "paid"

    def _apply_query(self, conn, payment, result):
        if result.get("trade_state") == "SUCCESS":
            return self._accept_paid(conn, payment, result)
        channel = payment["channel"]
        identity_matches = (self._matches_merchant(payment) and result.get("mchid") == payment["mchid"]
                            and result.get("appid") == payment["appid"]
                            and result.get("out_trade_no") == payment["out_trade_no"]
                            and channel in TRADE_TYPES
                            and result.get("trade_type") in (None, TRADE_TYPES[channel])
                            and (channel != "jsapi" or result.get("payer") is None or self._matches_payer(payment, result["payer"])))
        if not identity_matches:
            self._review(conn, payment, "微信查单返回的商户、订单或支付类型不相符，须人工核对。")
            return "mismatch"
        state = result.get("trade_state")
        if state == "CLOSED" and payment["status"] not in STATES_PROHIBITING_CLOSE:
            self._closed(conn, payment)
            return "closed"
        if state not in ("NOTPAY", "USERPAYING", "CLOSED"):
            self._review(conn, payment, "微信查单返回需人工核对的交易状态，尚未确认退款或打印。")
            return "review"
        if (state == "NOTPAY" and payment["channel"] == "jsapi" and payment["status"] == "unknown"
                and payment["prepay_id"] and not payment["close_requested_at"]):
            conn.execute("UPDATE native_payments SET status='pending',updated_at=? WHERE order_id=?",
                         (stamp(self.clock()), payment["order_id"]))
            return "pending"
        return payment["status"]

    def _closed(self, conn, payment):
        if payment["status"] in STATES_PROHIBITING_CLOSE or payment["transaction_id"]:
            return
        now = stamp(self.clock())
        conn.execute("""UPDATE native_payments SET status='closed',code_url=NULL,prepay_id=NULL,updated_at=?
                        WHERE order_id=?""", (now, payment["order_id"]))
        conn.execute("""UPDATE orders SET payment_status='wechat_closed',print_status='cancelled',expires_at=NULL,
            updated_at=? WHERE id=? AND print_status='awaiting_payment' AND payment_status='unpaid'""",
            (now, payment["order_id"]))
        if payment["status"] != "closed":
            self.add_event(conn, payment["order_id"], "wechat_payment_closed", "微信支付订单已核实关闭。")

    def reconcile(self, conn, order_id, order_owner, request, *, close=False, provider=PROVIDER):
        with self.transaction(conn):
            if provider == MINI_PROVIDER:
                self.require_mini_ready(conn, request)
                order = self.read_mini_order(conn, order_id, order_owner)
            else:
                self.require_ready(conn, request)
                order = self.read_order(conn, order_id, order_owner)
            payment = self._payment(conn, order_id)
            if payment is None:
                if close:
                    raise HTTPException(409, "此订单还没有发起微信付款。")
                return self.view(conn, order, request)
            if not self._matches_merchant(payment) or PROVIDERS_BY_CHANNEL.get(payment["channel"]) != provider:
                raise HTTPException(409, "已保存的商户或支付方式与当前配置不一致，请联系管理员核对。")
            if close and (payment["status"] in STATES_PROHIBITING_CLOSE or payment["transaction_id"]):
                raise HTTPException(409, "已付款或待人工核实的交易不能直接关单。")
            now = self.clock()
            updated = parse_time(payment["updated_at"])
            if payment["status"] == "closed":
                return self.view(conn, order, request)
            if payment["status"] == "creating" and updated and now < updated + timedelta(seconds=CREATE_LEASE_SECONDS):
                return self.view(conn, order, request)
            if payment["status"] == "creating":
                conn.execute("UPDATE native_payments SET status='unknown',updated_at=? WHERE order_id=?", (stamp(now), order_id))
            last_query = parse_time(payment["last_query_at"])
            if last_query is not None and now < last_query + timedelta(seconds=QUERY_INTERVAL_SECONDS):
                raise HTTPException(429, "查单过于频繁，请等待数秒。", headers={"Retry-After": str(QUERY_INTERVAL_SECONDS)})
            conn.execute("UPDATE native_payments SET last_query_at=? WHERE order_id=?", (stamp(now), order_id))
            if close:
                if payment["close_requested_at"]:
                    raise HTTPException(409, "已有未确认的关单请求，请先查单或由管理员核实。")
                conn.execute("""UPDATE native_payments SET close_requested_at=?,status='unknown',
                    code_url=NULL,prepay_id=NULL,updated_at=? WHERE order_id=?""", (stamp(now), stamp(now), order_id))

        self._query(conn, order_id, payment["out_trade_no"], close=close)
        return self.view(conn, self.read_order(conn, order_id, order_owner, provider=provider), request)

    def _query(self, conn, order_id, out_trade_no, *, close=False):
        try:
            result = self.gateway.query_order(out_trade_no)
            with self.transaction(conn):
                current = self._payment(conn, order_id)
                outcome = self._apply_query(conn, current, result)
                can_close = (close and result.get("trade_state") == "NOTPAY" and outcome not in
                             {"paid", "review", "mismatch", "closed"})
            if can_close:
                self.gateway.close_order(out_trade_no)
                with self.transaction(conn):
                    self._closed(conn, self._payment(conn, order_id))
        except (GatewayError, OSError):
            with self.transaction(conn):
                changed = conn.execute("""UPDATE native_payments SET status='unknown',code_url=NULL,updated_at=?
                    WHERE order_id=? AND status IN ('creating','pending')""", (stamp(self.clock()), order_id)).rowcount
                if changed:
                    self.add_event(conn, order_id, "wechat_query_unknown", "微信交易状态暂未确认，请稍后查单。")

    def reconcile_pending_mini(self, conn, *, stopping=lambda: False):
        """Recover recent Mini Program payments by signed query when notification is missed."""
        if not self.mini_ready(conn):
            return 0
        queried = 0
        for _ in range(MINI_QUERY_BATCH_SIZE):
            if stopping():
                break
            with self.transaction(conn):
                now = self.clock()
                query_due = stamp(now - timedelta(seconds=MINI_QUERY_INTERVAL_SECONDS))
                creating_stale = stamp(now - timedelta(seconds=CREATE_LEASE_SECONDS))
                grace_start = stamp(now - timedelta(minutes=MINI_QUERY_GRACE_MINUTES))
                pending = conn.execute("""SELECT p.order_id,p.out_trade_no FROM native_payments p
                    JOIN orders o ON o.id=p.order_id
                    WHERE p.channel='jsapi' AND o.payment_provider=? AND p.mchid=? AND p.appid=?
                    AND p.expires_at>=? AND p.created_at<=? AND (p.last_query_at IS NULL OR p.last_query_at<=?)
                    AND (p.status IN ('pending','unknown') OR (p.status='creating' AND p.updated_at<=?))
                    ORDER BY COALESCE(p.last_query_at,p.created_at),p.order_id LIMIT 1""",
                    (MINI_PROVIDER, self.gateway.config.mchid, self.gateway.config.appid,
                     grace_start, query_due, query_due, creating_stale)).fetchone()
                if not pending:
                    break
                conn.execute("""UPDATE native_payments SET last_query_at=?,
                    status=CASE WHEN status='creating' THEN 'unknown' ELSE status END WHERE order_id=?""",
                    (stamp(now), pending["order_id"]))
            self._query(conn, pending["order_id"], pending["out_trade_no"])
            queried += 1
        return queried

    def notification(self, conn, headers, raw):
        event_id, result = self.gateway.decode_notification(headers, raw, expected_event="TRANSACTION.SUCCESS")
        amount = result.get("amount") if isinstance(result.get("amount"), dict) else {}
        basis = [result.get(key) for key in ("out_trade_no", "mchid", "appid", "trade_state", "trade_type", "transaction_id", "success_time")]
        basis.extend([amount.get("total"), amount.get("currency")])
        if result.get("trade_type") == "JSAPI":
            payer = result.get("payer")
            basis.append(payer_fingerprint(result.get("appid"), payer.get("openid")) if isinstance(payer, dict) else None)
        fingerprint = hashlib.sha256(json.dumps(basis, ensure_ascii=True, sort_keys=True).encode()).hexdigest()
        trade_id = result.get("out_trade_no")
        if not isinstance(trade_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", trade_id):
            trade_id = None
        with self.transaction(conn):
            prior = conn.execute("SELECT * FROM native_payment_notices WHERE event_id=?", (event_id,)).fetchone()
            if prior:
                return prior["outcome"] if prior["event_fingerprint"] == fingerprint else "mismatch"
            payment = conn.execute("SELECT * FROM native_payments WHERE out_trade_no=?", (trade_id,)).fetchone()
            outcome = self._accept_paid(conn, payment, result) if payment else "unknown_order"
            conn.execute("INSERT INTO native_payment_notices VALUES (?,?,?,?,?)",
                         (event_id, trade_id, fingerprint, outcome, stamp(self.clock())))
            return outcome


def install_native_checkout(app, *, get_db, transaction, owner, require_admin, order_dict, add_event,
                            check_live_device, checkout_config=None, gateway=None, mini_app_id="", resolve_mini_payer=None,
                            connect=None):
    service = NativeCheckout(transaction=transaction, order_dict=order_dict, add_event=add_event,
                             check_live_device=check_live_device, checkout_config=checkout_config, gateway=gateway,
                             mini_app_id=mini_app_id, resolve_mini_payer=resolve_mini_payer)
    app.state.wechat_checkout = service

    if (connect is not None and service.config and service.config.live_enabled and service.mini_app_id
            and service.mini_app_id == service.gateway.config.appid and service.resolve_mini_payer
            and getattr(service.gateway, "allow_network", False) and getattr(service.gateway, "transport", None) is None):
        previous = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application):
            async with previous(application):
                stopping = asyncio.Event()

                def tick():
                    try:
                        with closing(connect()) as conn:
                            service.reconcile_pending_mini(conn, stopping=stopping.is_set)
                    except sqlite3.Error:
                        logging.getLogger(__name__).warning("Unable to reconcile pending Mini Program payments")

                async def run():
                    while not stopping.is_set():
                        try:
                            await asyncio.wait_for(stopping.wait(), timeout=MINI_QUERY_INTERVAL_SECONDS)
                        except TimeoutError:
                            await run_in_threadpool(tick)

                worker = asyncio.create_task(run())
                try:
                    yield
                finally:
                    stopping.set()
                    await worker

        app.router.lifespan_context = lifespan

    @app.get("/api/payment/wechat-native/capabilities")
    def native_capabilities(request: Request, conn=Depends(get_db)):
        return service.capabilities(conn, request)

    @app.get(ORDER_PATH)
    def native_status(order_id: str, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return service.view(conn, service.read_order(conn, order_id, order_owner), request)

    @app.post(ORDER_PATH)
    def native_create(order_id: str, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return service.create(conn, order_id, order_owner, request)

    @app.post(ORDER_PATH + "/reconcile")
    def native_reconcile(order_id: str, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return service.reconcile(conn, order_id, order_owner, request)

    @app.post(ORDER_PATH + "/close")
    def native_close(order_id: str, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return service.reconcile(conn, order_id, order_owner, request, close=True)

    @app.get("/api/admin/payment/wechat-native/{order_id}", dependencies=[Depends(require_admin)])
    def native_admin_review(order_id: str, conn=Depends(get_db)):
        return service.view(conn, service.read_order(conn, order_id), admin=True)

    @app.get(MINI_ORDER_PATH)
    def mini_status(order_id: str, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        service.require_mini_ready(conn, request)
        return service.view(conn, service.read_mini_order(conn, order_id, order_owner), request)

    @app.post(MINI_ORDER_PATH)
    def mini_create(order_id: str, body: MiniPaymentInput, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return service.create_mini(conn, order_id, order_owner, request, body.code)

    @app.post(MINI_ORDER_PATH + "/reconcile")
    def mini_reconcile(order_id: str, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return service.reconcile(conn, order_id, order_owner, request, provider=MINI_PROVIDER)

    @app.post(MINI_ORDER_PATH + "/close")
    def mini_close(order_id: str, request: Request, order_owner=Depends(owner), conn=Depends(get_db)):
        return service.reconcile(conn, order_id, order_owner, request, provider=MINI_PROVIDER, close=True)

    @app.post(NOTIFY_PATH)
    async def native_notify(request: Request, conn=Depends(get_db)):
        # Keep reconciling authentic evidence after checkout or physical dispatch
        # is disabled. No outbound calls are made by this endpoint.
        if service.gateway is None or not service._matching_request(request):
            raise HTTPException(503, "微信通知地址或验签配置暂不可用。")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_MESSAGE:
                return JSONResponse({"code": "FAIL", "message": "通知报文超过大小限制。"}, status_code=413)
            raw.extend(chunk)
        try:
            outcome = await run_in_threadpool(service.notification, conn, request.headers, bytes(raw))
        except GatewayVerificationError:
            return JSONResponse({"code": "FAIL", "message": "通知无法通过签名或解密验证。"}, status_code=400)
        except sqlite3.Error:
            return JSONResponse({"code": "FAIL", "message": "未能保存通知结果，请重试。"}, status_code=503)
        if outcome in ("mismatch", "unknown_order"):
            return JSONResponse({"code": "FAIL", "message": "通知需人工核对。"}, status_code=409)
        return Response(status_code=204)

    return service
