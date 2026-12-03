"""Server-side policy for a single, explicitly designated physical printer."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hmac
import os
import re

from fastapi import HTTPException


AGENT_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{3,100}")
TRIAL_DECISION_MINUTES = 15
PAID_PHYSICAL_PROVIDERS = frozenset({"wechat_native", "wechat_mini"})
PHYSICAL_PROVIDERS = PAID_PHYSICAL_PROVIDERS | {"trial"}


@dataclass(frozen=True)
class PhysicalTrial:
    enabled: bool
    agent_id: str
    token: str
    configured: bool

    @classmethod
    def from_environment(cls, admin_token, agent_token):
        enabled = os.getenv("PRINT_PHYSICAL_TRIAL") == "1"
        agent_id = os.getenv("PRINT_TRIAL_AGENT_ID", "").strip()
        token = os.getenv("PRINT_TRIAL_AGENT_TOKEN", "").strip()
        configured = bool(AGENT_ID_PATTERN.fullmatch(agent_id) and len(token) >= 32 and token not in {admin_token, agent_token})
        return cls(enabled, agent_id, token, configured)

    def accepts_token(self, token):
        return bool(self.configured and token and hmac.compare_digest(token.encode(), self.token.encode()))

    def target_matches(self, agent_id):
        return bool(self.agent_id and agent_id == self.agent_id)

    def status(self, conn):
        result = {
            "enabled": self.enabled, "available": False, "device_id": None, "device_name": None,
            "online": False, "paused": False, "physical_ready": False,
            "amount_cents": 0,
            "reason_code": "disabled", "reason": "现场打印尚未启用。",
        }
        if not self.enabled:
            return result
        if not self.configured:
            result.update(reason_code="unconfigured", reason="现场打印尚未配置专用代理身份或独立密钥。")
            return result
        row = conn.execute("SELECT * FROM devices WHERE agent_id=? AND mode='windows'", (self.agent_id,)).fetchone()
        if not row:
            result.update(reason_code="agent_missing", reason="指定的 Windows 打印代理尚未注册。")
            return result
        try:
            online = bool(row["last_seen"] and datetime.fromisoformat(row["last_seen"]) >
                          datetime.now(timezone.utc) - timedelta(seconds=90))
        except (ValueError, TypeError):
            online = False
        result.update(device_id=row["id"], device_name=row["name"], online=online,
                      paused=bool(row["paused"]), physical_ready=bool(row["physical_ready"]))
        if result["paused"]:
            result.update(reason_code="agent_paused", reason="指定的实体打印点已暂停接单。")
        elif not online:
            result.update(reason_code="agent_offline", reason="指定的 Windows 打印代理当前离线。")
        elif not result["physical_ready"]:
            result.update(reason_code="agent_not_ready", reason="代理已连接。请在学校电脑指定 Windows 打印队列和 PDF 执行器，再启用实机执行。")
        else:
            result.update(available=True, reason_code="available", reason="打印机已就绪。")
        return result

    def require_device(self, conn, device_id, *, expected_agent=None, expected_printer=None):
        status = self.status(conn)
        if not status["available"]:
            raise HTTPException(409, status["reason"])
        if status["device_id"] != device_id:
            raise HTTPException(409, "请选择当前指定的实体打印点。")
        row = conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
        if expected_agent is not None and row["agent_id"] != expected_agent:
            raise HTTPException(409, "原单指定的实体打印代理已变化，请人工核实。")
        if expected_printer is not None and row["printer_name"] != expected_printer:
            raise HTTPException(409, "原单指定的 Windows 打印队列已变化，请人工核实。")
        return row
