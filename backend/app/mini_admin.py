"""Operational views for school-authorized WeChat accounts."""

import math
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .print_feedback import FEEDBACK_COLUMNS, FEEDBACK_JOIN, PENDING_TICKET, feedback_view


ATTENTION = "(o.print_status IN ('failed','needs_confirmation','submitted') OR " + PENDING_TICKET + ")"
SIMULATED_ORDERS = "d.mode='simulator' AND o.payment_provider='simulated'"
ORDER_FROM = " FROM orders o JOIN devices d ON d.id=o.device_id JOIN quotes q ON q.id=o.quote_id" + FEEDBACK_JOIN
ORDER_FIELDS = """SELECT o.id, o.number, o.device_id, d.name AS device_name, o.print_status,
    o.created_at, o.updated_at, q.page_count, q.copies, q.duplex, q.sheets, """ + FEEDBACK_COLUMNS
DEVICE_FIELDS = ("id", "name", "location", "mode", "online", "paused", "status", "queue_count")


class PauseInput(BaseModel):
    paused: bool


class ResolveInput(BaseModel):
    outcome: Literal["completed", "failed"]
    reason: str = Field(min_length=3, max_length=500)


def order_view(row):
    result = {**dict(row), "duplex": bool(row["duplex"]), "feedback": feedback_view(row)}
    result.pop("feedback_reason")
    result.pop("feedback_status")
    return result


def install_mini_admin(app, *, storage, owner, get_db, local_request, demo_account, devices_list, set_paused,
                       transaction, expire_execution_leases, resolution_options, record_resolution):
    router = APIRouter(prefix="/api/mini/admin")
    allowlist = storage / "mini-admin-accounts.txt"

    def access(request: Request, account=Depends(owner), demo=Depends(demo_account)):
        if demo is not None:
            return {"allowed": True, "actor": demo}
        match = re.fullmatch(r"wechat:([0-9a-f]{64})", account)
        if not match:
            raise HTTPException(403, "老师管理需要使用微信登录。")
        if request.url.scheme != "https" and not local_request(request):
            raise HTTPException(403, "请通过学校 HTTPS 打印服务访问。")
        code = match[1]
        try:
            with allowlist.open(encoding="utf-8-sig") as stream:
                allowed = any(line.strip() == code for line in stream)
        except FileNotFoundError:
            allowed = False
        except (OSError, UnicodeError):
            raise HTTPException(503, "暂时无法读取老师授权，请联系管理员。") from None
        return {"allowed": allowed, "pairing_code": code, "actor": code}

    def teacher(permission=Depends(access)):
        if not permission["allowed"]:
            raise HTTPException(403, "当前微信账号没有老师管理权限。")
        return permission["actor"]

    @router.get("/access")
    def get_access(pair: bool = False, permission=Depends(access)):
        result = {"allowed": permission["allowed"]}
        if pair and "pairing_code" in permission:
            result["pairing_code"] = permission["pairing_code"]
        return result

    @router.get("/overview")
    def overview(account=Depends(teacher), conn=Depends(get_db)):
        demo = account.startswith("demo:")
        with transaction(conn):
            expire_execution_leases(conn, only_simulated=demo)
            devices = [{key: device[key] for key in DEVICE_FIELDS} for device in devices_list(conn, only_simulated=demo)]
            scope = " AND " + SIMULATED_ORDERS if demo else ""
            attention = conn.execute("SELECT COUNT(*)" + ORDER_FROM + " WHERE " + ATTENTION + scope).fetchone()[0]
            pending_feedback = conn.execute("SELECT COUNT(*)" + ORDER_FROM + " WHERE " + PENDING_TICKET + scope).fetchone()[0]
        return {"devices": devices, "queued_count": sum(d["queue_count"] for d in devices),
                "attention_count": attention, "pending_feedback_count": pending_feedback}

    @router.get("/orders")
    def orders(q: str = Query("", max_length=100), status: Literal["", "attention"] = "",
               page: int = Query(1, ge=1, le=2147483647), page_size: int = Query(20, ge=1, le=100),
               account=Depends(teacher), conn=Depends(get_db)):
        demo = account.startswith("demo:")
        conditions, params = [SIMULATED_ORDERS] if demo else [], []
        if q.strip():
            conditions.append("instr(lower(o.number), lower(?)) > 0")
            params.append(q.strip())
        if status:
            conditions.append(ATTENTION)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        sorting = "CASE WHEN " + PENDING_TICKET + " THEN 0 ELSE 1 END, " if status else ""
        with transaction(conn):
            expire_execution_leases(conn, only_simulated=demo)
            total = conn.execute("SELECT COUNT(*)" + ORDER_FROM + where, params).fetchone()[0]
            pages = math.ceil(total / page_size)
            page = min(page, max(1, pages))
            rows = conn.execute(ORDER_FIELDS + ORDER_FROM + where + " ORDER BY " + sorting + "o.created_at DESC, o.rowid DESC LIMIT ? OFFSET ?",
                                [*params, page_size, (page - 1) * page_size]).fetchall()
        return {"orders": [order_view(row) for row in rows], "page": page, "page_size": page_size,
                "total": total, "pages": pages}

    def order_detail(conn, order_id, demo):
        scope = " AND " + SIMULATED_ORDERS if demo else ""
        row = conn.execute(ORDER_FIELDS + ", d.mode AS device_mode" + ORDER_FROM + " WHERE o.id=?" + scope, (order_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "订单不存在")
        result = order_view(row)
        result["simulation"] = result.pop("device_mode") == "simulator"
        return {**result, **resolution_options(conn, result)}

    @router.get("/orders/{order_id}")
    def detail(order_id: str, account=Depends(teacher), conn=Depends(get_db)):
        demo = account.startswith("demo:")
        with transaction(conn):
            expire_execution_leases(conn, only_simulated=demo)
            return order_detail(conn, order_id, demo)

    @router.post("/orders/{order_id}/resolve")
    def resolve(order_id: str, body: ResolveInput, account=Depends(teacher), conn=Depends(get_db)):
        demo = account.startswith("demo:")
        with transaction(conn):
            expire_execution_leases(conn, only_simulated=demo)
            record_resolution(conn, order_detail(conn, order_id, demo), body, teacher=account)
            return order_detail(conn, order_id, demo)

    @router.post("/devices/{device_id}/pause")
    def pause(device_id: str, body: PauseInput, account=Depends(teacher), conn=Depends(get_db)):
        result = set_paused(conn, device_id, body.paused, "mini_admin", {"account_key": account},
                            only_simulated=account.startswith("demo:"))
        return {"id": result["id"], "paused": result["paused"]}

    app.include_router(router)
