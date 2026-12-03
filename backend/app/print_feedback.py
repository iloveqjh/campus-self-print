"""Structured print problems stored in the existing support ticket queue."""

from typing import Literal

from pydantic import BaseModel


class PrintFeedbackInput(BaseModel):
    reason: Literal["no_output", "partial", "quality"]


PRINT_ISSUE_LABELS = {"no_output": "没出纸", "partial": "少页或卡纸", "quality": "打印模糊"}
PENDING_TICKET = "t.status IN ('open','in_progress')"
FEEDBACK_COLUMNS = "t.print_issue AS feedback_reason, t.status AS feedback_status"
FEEDBACK_JOIN = " LEFT JOIN tickets t ON t.order_id=o.id AND t.print_issue IS NOT NULL"


def feedback_view(row):
    if not row["feedback_reason"]:
        return None
    status = "open" if row["feedback_status"] in ("open", "in_progress") else "resolved"
    return {"status": status, "reason": row["feedback_reason"]}


def feedback_allowed(order):
    return (order["feedback"] is None
            and order["payment_status"] in ("simulated_paid", "wechat_paid", "not_required")
            and order["print_status"] in ("submitted", "simulated", "completed", "failed", "needs_confirmation"))
