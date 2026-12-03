"""Single-file upload handoff from the school Mini Program's embedded page."""

import hashlib
import re
import secrets

from fastapi import Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.datastructures import UploadFile

from .uploads import MAX_BYTES, read_upload_bytes, upload_name


PAGE_DIRECTORY = "mini-local-upload"
PAGE_ASSETS = {
    "index.html": "text/html",
    "upload.js": "text/javascript",
    "upload.css": "text/css",
}
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self' https://res.wx.qq.com; style-src 'self'; "
                              "connect-src 'self'; base-uri 'none'; form-action 'none'; object-src 'none'",
}
TICKET_MINUTES = 10
MAX_ACTIVE_TICKETS = 12
MAX_MULTIPART_BYTES = MAX_BYTES + 16 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS mini_local_upload_tickets (
    token_hash TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at TEXT NOT NULL,
    claim_id TEXT, file_id TEXT REFERENCES files(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS mini_local_upload_expiry ON mini_local_upload_tickets(expires_at);
CREATE INDEX IF NOT EXISTS mini_local_upload_owner ON mini_local_upload_tickets(owner);
"""


def ticket_hash(token):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise HTTPException(404, "上传凭据无效，请返回小程序重新打开。")
    return hashlib.sha256(token.encode()).hexdigest()


def read_ticket(conn, digest, now, *, account=None):
    row = conn.execute("SELECT * FROM mini_local_upload_tickets WHERE token_hash=?", (digest,)).fetchone()
    if not row or (account is not None and row["owner"] != account):
        raise HTTPException(404, "上传凭据无效，请返回小程序重新打开。")
    if row["expires_at"] <= now:
        raise HTTPException(410, "上传凭据已过期，请返回小程序重新打开。")
    return row


def complete_ticket(conn, digest, claim, account, file_id, now):
    updated = conn.execute("""UPDATE mini_local_upload_tickets SET file_id=?
        WHERE token_hash=? AND claim_id=? AND owner=? AND expires_at>? AND file_id IS NULL""",
        (file_id, digest, claim, account, now)).rowcount
    if updated != 1:
        raise HTTPException(410, "上传凭据已过期，请返回小程序重新打开。")


def bounded_multipart(request):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise HTTPException(400, "请选择一个本机文件。")
    length = request.headers.get("content-length")
    if length is not None and (not length.isascii() or not length.isdigit() or len(length) > 9):
        raise HTTPException(400, "上传长度无效。")
    if length is not None and int(length) > MAX_MULTIPART_BYTES:
        raise HTTPException(413, "单个文件最大为 30 MB。")
    received = 0

    async def receive():
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > MAX_MULTIPART_BYTES:
            raise HTTPException(413, "单个文件最大为 30 MB。")
        return message

    return Request(request.scope, receive=receive)


def install(app, *, frontend_dist, enabled, get_db, transaction, owner, demo_account, mini_demo_available,
            after, utc_now, store_upload, file_metadata):
    def require_enabled(request: Request):
        if not enabled(request):
            raise HTTPException(404, "本机文件入口尚未开启。")

    def local_upload_owner(request: Request, account=Depends(owner), demo=Depends(demo_account)):
        if mini_demo_available(request):
            if demo is None:
                raise HTTPException(403, "请先在小程序进入本机演示。")
        elif not re.fullmatch(r"(?:wechat|school):[a-f0-9]{64}", account):
            raise HTTPException(403, "请先登录学校小程序。")
        return account

    @app.post("/api/mini/local-upload", status_code=201, dependencies=[Depends(require_enabled)])
    def issue(account=Depends(local_upload_owner), conn=Depends(get_db)):
        token = secrets.token_urlsafe(32)
        with transaction(conn):
            conn.execute("DELETE FROM mini_local_upload_tickets WHERE expires_at<=?", (utc_now(),))
            if conn.execute("SELECT COUNT(*) FROM mini_local_upload_tickets WHERE owner=?", (account,)).fetchone()[0] >= MAX_ACTIVE_TICKETS:
                raise HTTPException(429, "打开本机文件页次数过多，请稍后再试。", headers={"Retry-After": "60"})
            conn.execute("INSERT INTO mini_local_upload_tickets(token_hash,owner,expires_at) VALUES (?,?,?)",
                         (ticket_hash(token), account, after(TICKET_MINUTES)))
        return {"ticket": token}

    @app.get("/api/mini/local-upload/result", dependencies=[Depends(require_enabled)])
    def result(x_print_upload_ticket: str = Header(default=""), account=Depends(local_upload_owner), conn=Depends(get_db)):
        row = read_ticket(conn, ticket_hash(x_print_upload_ticket), utc_now(), account=account)
        if row["claim_id"] and not row["file_id"]:
            raise HTTPException(425, "文件还在处理，请稍后重新取回。")
        return {"file": file_metadata(row["file_id"], account, conn) if row["file_id"] else None}

    def claim_ticket(conn, digest, claim):
        with transaction(conn):
            row = read_ticket(conn, digest, utc_now())
            if row["file_id"]:
                raise HTTPException(409, "这张凭据已经上传过文件，请返回小程序。")
            if row["claim_id"]:
                raise HTTPException(425, "正在处理这张凭据的文件，请稍后重试。")
            conn.execute("UPDATE mini_local_upload_tickets SET claim_id=? WHERE token_hash=?", (claim, digest))
        return row["owner"]

    def release_ticket(conn, digest, claim):
        with transaction(conn):
            conn.execute("UPDATE mini_local_upload_tickets SET claim_id=NULL WHERE token_hash=? AND claim_id=? AND file_id IS NULL",
                         (digest, claim))

    @app.post("/api/mini/local-upload/file", status_code=201, dependencies=[Depends(require_enabled)])
    async def upload(request: Request, x_print_upload_ticket: str = Header(default=""), conn=Depends(get_db)):
        digest = ticket_hash(x_print_upload_ticket)
        claim = secrets.token_urlsafe(16)
        account = await run_in_threadpool(claim_ticket, conn, digest, claim)
        try:
            request = bounded_multipart(request)
            async with request.form(max_files=1, max_fields=0) as form:
                file = form.get("file")
                if not isinstance(file, UploadFile):
                    raise HTTPException(400, "请选择一个本机文件。")
                name, extension = upload_name(file.filename)
                data = await read_upload_bytes(file)
            await run_in_threadpool(store_upload, data, extension, name, account, conn, local_upload_ticket=(digest, claim))
        except BaseException:
            await run_in_threadpool(release_ticket, conn, digest, claim)
            raise
        return {"uploaded": True}

    @app.get(f"/{PAGE_DIRECTORY}/{{asset}}", include_in_schema=False, dependencies=[Depends(require_enabled)])
    def upload_page(asset: str):
        target = frontend_dist / PAGE_DIRECTORY / asset
        if asset not in PAGE_ASSETS or not target.is_file():
            raise HTTPException(404, "本机文件上传页面不存在。", headers=PAGE_HEADERS)
        return FileResponse(target, media_type=PAGE_ASSETS[asset], headers=PAGE_HEADERS)
