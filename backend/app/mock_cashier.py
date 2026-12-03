"""Loopback-only cashier and independent reconciliation for simulator orders."""

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager, closing

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel


SCHEMA = """
CREATE TABLE IF NOT EXISTS mock_cashier_orders (
    order_id TEXT PRIMARY KEY REFERENCES orders(id), token TEXT UNIQUE NOT NULL,
    merchant_order_id TEXT NOT NULL, number TEXT NOT NULL, amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL, expires_at TEXT NOT NULL, paid_at TEXT, receipt_id TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS mock_cashier_unverified ON mock_cashier_orders(status, paid_at);
CREATE TABLE IF NOT EXISTS mock_cashier_receipts (
    receipt_id TEXT PRIMARY KEY, merchant_order_id TEXT NOT NULL UNIQUE, number TEXT NOT NULL,
    amount_cents INTEGER NOT NULL, currency TEXT NOT NULL, paid_at TEXT NOT NULL
);
"""


class CashierOrderInput(BaseModel):
    quote_id: str
    device_id: str


def register(conn, order_id, number, cents, expires_at):
    token = "MCP1-" + secrets.token_urlsafe(32)
    conn.execute("""INSERT INTO mock_cashier_orders
        (order_id,token,merchant_order_id,number,amount_cents,currency,expires_at)
        VALUES (?,?,?,?,?,'CNY',?)""", (order_id, token, order_id, number, cents, expires_at))


def is_cashier_order(conn, order_id):
    return conn.execute("SELECT 1 FROM mock_cashier_orders WHERE order_id=?", (order_id,)).fetchone() is not None


def unverified_receipt(conn, order_id):
    return conn.execute("""SELECT 1 FROM mock_cashier_orders WHERE order_id=? AND
        paid_at IS NOT NULL AND status IN ('pending','review')""", (order_id,)).fetchone() is not None


LOOKUP = """SELECT m.*,o.owner,o.number AS print_number,o.charged_amount_cents,o.payment_status,
    o.print_status,o.release_mode,o.payment_provider,o.expires_at AS order_expires,
    d.mode AS device_mode,d.paused,d.last_seen,q.amount_cents AS quote_cents,
    r.merchant_order_id AS receipt_order,r.number AS receipt_number,r.amount_cents AS receipt_cents,
    r.currency AS receipt_currency,r.paid_at AS receipt_time
    FROM mock_cashier_orders m JOIN orders o ON o.id=m.order_id JOIN devices d ON d.id=o.device_id
    JOIN quotes q ON q.id=o.quote_id LEFT JOIN mock_cashier_receipts r ON r.receipt_id=m.receipt_id """


def current_status(row, now):
    if row["status"] == "review":
        return "review"
    if row["print_status"] in ("cancelled", "expired") or row["payment_status"] == "simulated_refunded":
        return "expired"
    if row["status"] == "pending" and not row["paid_at"] and min(row["expires_at"], row["order_expires"] or row["expires_at"]) <= now:
        return "expired"
    return row["status"]


def install(app, *, enabled, require_demo, get_db, owner, connect, transaction,
            make_order, confirm_payment, add_event, utc_now, device_online):
    router = APIRouter(prefix="/api/mini/cashier", dependencies=[Depends(require_demo)])

    def student_status(conn, order_id, student):
        row = conn.execute(LOOKUP + "WHERE m.order_id=? AND o.owner=?", (order_id, student)).fetchone()
        if not row:
            raise HTTPException(404, "模拟收银订单不存在。")
        status = current_status(row, utc_now())
        if status == "pending" and row["paid_at"]:
            status = "confirming"
        return {"order_id": order_id, "token": row["token"] if status == "pending" else None, "status": status}

    @router.post("/orders", status_code=201)
    def create(body: CashierOrderInput, request: Request, student=Depends(owner), conn=Depends(get_db)):
        order = make_order(body, request, student, conn)
        result = student_status(conn, order["id"], student)
        return {"order_id": order["id"], "token": result["token"]}

    @router.get("/orders/{order_id}")
    def get_order(order_id: str, student=Depends(owner), conn=Depends(get_db)):
        return student_status(conn, order_id, student)

    def platform_status(conn, token, pay=False):
        row = conn.execute(LOOKUP + "WHERE m.token=?", (token,)).fetchone()
        if not row:
            raise HTTPException(404, "模拟收银链接不存在。")
        now = utc_now()
        status = current_status(row, now)
        if row["paid_at"] and status == "pending":
            status = "paid" if row["receipt_id"] else "review"
        if pay and status == "pending":
            if row["device_mode"] != "simulator" or row["paused"]:
                raise HTTPException(409, "模拟打印点暂时无法接单。")
            if not device_online(row["last_seen"]):
                raise HTTPException(409, "打印点已离线，恢复在线后可返回本订单继续。")
            if row["print_status"] != "awaiting_payment" or row["payment_status"] != "unpaid":
                raise HTTPException(409, "订单当前无法付款，请返回订单查看。")
            receipt_id = secrets.token_hex(16)
            inserted = conn.execute("""INSERT INTO mock_cashier_receipts
                (receipt_id,merchant_order_id,number,amount_cents,currency,paid_at)
                VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (receipt_id, row["merchant_order_id"], row["number"], row["amount_cents"], row["currency"], now)).rowcount
            conn.execute("UPDATE mock_cashier_orders SET paid_at=?,receipt_id=? WHERE order_id=?",
                         (now, receipt_id if inserted else None, row["order_id"]))
            status = "paid" if inserted else "review"
        return {"number": row["number"], "amount_cents": row["amount_cents"], "status": status}

    @router.get("/mock/{token}")
    def checkout(token: str, conn=Depends(get_db)):
        return platform_status(conn, token)

    @router.post("/mock/{token}/pay")
    def pay(token: str, conn=Depends(get_db)):
        with transaction(conn):
            return platform_status(conn, token, pay=True)

    def reconcile(conn, order_id):
        row = conn.execute(LOOKUP + "WHERE m.order_id=?", (order_id,)).fetchone()
        if not row or row["status"] != "pending" or not row["paid_at"]:
            return
        matches = (
            row["receipt_order"] == row["merchant_order_id"] == order_id
            and row["receipt_number"] == row["number"] == row["print_number"]
            and row["receipt_cents"] == row["amount_cents"] == row["charged_amount_cents"] == row["quote_cents"]
            and row["receipt_currency"] == row["currency"] == "CNY"
            and row["receipt_time"] == row["paid_at"] and row["expires_at"] == row["order_expires"]
            and row["paid_at"] < row["expires_at"]
            and row["release_mode"] == "immediate" and row["device_mode"] == "simulator"
            and row["payment_provider"] == "simulated" and row["print_status"] == "awaiting_payment"
            and row["payment_status"] == "unpaid"
        )
        if not matches:
            conn.execute("UPDATE mock_cashier_orders SET status='review' WHERE order_id=?", (order_id,))
            add_event(conn, order_id, "mock_cashier_review", "模拟收银记录与打印订单不符，等待核实。")
            return
        if row["paused"]:
            return
        confirm_payment(conn, order_id, verified_cashier=True)
        conn.execute("UPDATE mock_cashier_orders SET status='paid' WHERE order_id=?", (order_id,))

    def poll():
        with closing(connect()) as conn:
            pending = conn.execute("""SELECT order_id FROM mock_cashier_orders
                WHERE status='pending' AND paid_at IS NOT NULL ORDER BY paid_at,order_id""").fetchall()
            for row in pending:
                try:
                    with transaction(conn):
                        reconcile(conn, row["order_id"])
                except Exception:
                    logging.getLogger(__name__).exception("单笔模拟收银查单异常，稍后重试。")

    app.include_router(router)
    if not enabled:
        return
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application) as state:
            stop = asyncio.Event()

            async def run():
                while not stop.is_set():
                    try:
                        await asyncio.to_thread(poll)
                    except Exception:
                        logging.getLogger(__name__).exception("模拟收银查单失败，将自动重试。")
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        pass

            worker = asyncio.create_task(run())
            try:
                yield state
            finally:
                stop.set()
                await worker

    app.router.lifespan_context = lifespan
