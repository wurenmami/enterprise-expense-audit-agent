import json
import os
import sqlite3
from contextlib import closing
from datetime import date as calendar_date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from mcp.server.fastmcp import FastMCP

from init_db import DB_PATH

mcp = FastMCP("enterprise-erp")


VISIBLE_CLAIM = """
    (u.role = 'SUPERVISOR'
     OR (u.role = 'FINANCE' AND c.region = u.region AND c.handler_id = u.user_id)
     OR (u.role = 'AUDITOR' AND c.region = u.region AND c.assigned_auditor_id = u.user_id))
"""


def connect_db():
    connection = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=rw", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def require_actor(connection, role=None):
    actor = connection.execute(
        "SELECT user_id, display_name, role, region FROM users WHERE user_id = ?",
        (os.getenv("ERP_ACTOR_ID"),),
    ).fetchone()
    if actor is None or (role is not None and actor["role"] != role):
        raise PermissionError("当前会话无权执行此操作。")
    return actor


def visible_claim(connection, actor, claim_id):
    claim = connection.execute(
        f"""SELECT c.* FROM sap_claims AS c
            JOIN users AS u ON u.user_id = ?
            WHERE c.claim_id = ? AND {VISIBLE_CLAIM}""",
        (actor["user_id"], claim_id),
    ).fetchone()
    if claim is None:
        raise PermissionError("单据不可访问。")
    return claim


def record_access(connection, user_id, claim_id, event_type, details):
    connection.execute(
        """INSERT INTO audit_access_logs (user_id, claim_id, event_type, details)
           VALUES (?, ?, ?, ?)""",
        (user_id, claim_id, event_type, details),
    )


@mcp.tool()
def list_claims() -> dict:
    """列出当前用户可见的单据摘要。"""
    with closing(connect_db()) as connection:
        actor = require_actor(connection)
        rows = connection.execute(
            f"""SELECT c.claim_id, c.category, c.region, c.status, c.assigned_auditor_id
                FROM sap_claims AS c JOIN users AS u ON u.user_id = ?
                WHERE {VISIBLE_CLAIM} ORDER BY c.claim_id""",
            (actor["user_id"],),
        )
        result = {"actor": dict(actor), "claims": [dict(row) for row in rows]}
        if actor["role"] == "SUPERVISOR":
            result["auditors"] = [
                dict(row) for row in connection.execute(
                    """SELECT user_id, display_name, region FROM users
                       WHERE role = 'AUDITOR' ORDER BY region, user_id"""
                )
            ]
        return result


@mcp.tool()
def get_claim(claim_id: str) -> dict:
    """读取一份获授权的单据详情，并记录 VIEW。"""
    with closing(connect_db()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        actor = require_actor(connection)
        claim = visible_claim(connection, actor, claim_id)
        record_access(connection, actor["user_id"], claim_id, "VIEW", "查看单据")
        return dict(claim)


@mcp.tool()
def assign_claims(auditor_id: str, count: int) -> dict:
    """由主管把指定数量的待审单据分配给同地区专员。"""
    if count < 1 or count > 100:
        raise ValueError("分配数量须为 1 至 100。")
    with closing(connect_db()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        actor = require_actor(connection, "SUPERVISOR")
        auditor = connection.execute(
            "SELECT region FROM users WHERE user_id = ? AND role = 'AUDITOR'",
            (auditor_id,),
        ).fetchone()
        if auditor is None:
            raise ValueError("目标账号不是审计专员。")
        assigned = connection.execute(
            """UPDATE sap_claims SET assigned_auditor_id = ?
               WHERE region = ? AND status = 'PENDING' AND assigned_auditor_id IS NULL
                 AND claim_id IN (
                     SELECT claim_id FROM sap_claims
                     WHERE region = ? AND status = 'PENDING' AND assigned_auditor_id IS NULL
                     ORDER BY invoice_date, claim_id LIMIT ?
                 )
               RETURNING claim_id""",
            (auditor_id, auditor["region"], auditor["region"], count),
        ).fetchall()
        claim_ids = sorted(row["claim_id"] for row in assigned)
        for claim_id in claim_ids:
            record_access(connection, actor["user_id"], claim_id, "ACTION", f"分配给 {auditor_id}")
    return {"claim_ids": claim_ids, "assigned": len(claim_ids)}


@mcp.tool()
def list_audit_access_logs(
    region: str = "", auditor_id: str = "", claim_id: str = "",
    start_at: str = "", end_at: str = "", limit: int = 50, offset: int = 0,
) -> dict:
    """由主管分页查询访问日志。时间范围含起点、不含终点，使用 UTC SQLite 日期格式。"""
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("分页参数无效。")
    with closing(connect_db()) as connection:
        require_actor(connection, "SUPERVISOR")
        rows = connection.execute(
            """SELECT l.log_id, l.user_id, l.claim_id, l.event_type, l.details,
                      l.created_at, c.region
               FROM audit_access_logs AS l JOIN sap_claims AS c ON c.claim_id = l.claim_id
               WHERE (? = '' OR c.region = ?) AND (? = '' OR l.user_id = ?)
                 AND (? = '' OR l.claim_id = ?) AND (? = '' OR l.created_at >= ?)
                 AND (? = '' OR l.created_at < ?)
               ORDER BY l.log_id DESC LIMIT ? OFFSET ?""",
            (region, region, auditor_id, auditor_id, claim_id, claim_id,
             start_at, start_at, end_at, end_at, limit, offset),
        )
        return {"logs": [dict(row) for row in rows]}


def is_sensitive_date(day):
    configured = {value.strip() for value in os.getenv("ERP_SENSITIVE_DATES", "").split(",")}
    return day.weekday() >= 5 or day.isoformat() in configured


def oa_approval_summary(applicant, date, approvals):
    try:
        day = calendar_date.fromisoformat(date)
        if day.isoformat() != date:
            raise ValueError
    except ValueError:
        return "日期无效，请使用 YYYY-MM-DD 格式。"

    if approvals:
        types = "、".join(sorted(set(approvals)))
        return f"{applicant} 在 {date} 有已批准的 OA 记录（类型：{types}）。"
    if is_sensitive_date(day):
        label = ("周六" if day.weekday() == 5 else
                 "周日" if day.weekday() == 6 else "敏感日期")
        return (
            "[ALERT: 触发敏感时段无审批红线！该日期无 OA 加班/外勤审批记录，"
            "请立即调用 freeze_claim_in_sap 冻结]"
            f"{applicant} 在 {date}（{label}）未找到已批准的 OA 记录。"
        )
    return f"{applicant} 在 {date} 未找到已批准的 OA 记录。"


@mcp.tool()
def check_oa_approval(claim_id: str) -> str:
    """按已分配单据关联员工和日期，查询已批准的 OA 记录。"""
    with closing(connect_db()) as connection, connection:
        connection.execute("BEGIN")
        actor = require_actor(connection, "AUDITOR")
        claim = visible_claim(connection, actor, claim_id)
        approvals = [
            row[0] for row in connection.execute(
                """SELECT approval_type FROM oa_approvals
                   WHERE applicant = ? AND approval_date = ? AND status = 'APPROVED'""",
                (claim["applicant"], claim["invoice_date"]),
            )
        ]
        return oa_approval_summary(claim["applicant"], claim["invoice_date"], approvals)


def vendor_history_summary(vendor_name, current_claim_date, invoices, current_amount=0.0):
    """Format the same seven-day window for ERP and evaluation invoice records."""
    if current_claim_date:
        try:
            anchor = calendar_date.fromisoformat(current_claim_date)
            if anchor.isoformat() != current_claim_date or anchor.toordinal() < 7:
                raise ValueError
        except ValueError:
            return "当前单据日期无效，请使用 YYYY-MM-DD 格式并提供可计算的七天窗口。"
    else:
        anchor = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    end = anchor.isoformat()
    start = (anchor - timedelta(days=6)).isoformat()
    vendor_name = vendor_name.strip()
    matches = [
        Decimal(str(invoice["amount"]))
        for invoice in invoices
        if invoice["vendor_name"] == vendor_name and invoice["status"] == "APPROVED"
        and start <= invoice["invoice_date"] <= end
    ]
    total = sum(matches, Decimal("0"))
    amount_current = Decimal(str(current_amount))
    if not amount_current.is_finite():
        raise ValueError("当前单据金额必须为有限数字。")
    total_with_current = total + amount_current
    alert = ""
    if total_with_current > Decimal("10000"):
        alert = (
            "[ALERT: 触发拆分报销红线！近7天累计含本次已达 "
            f"{total_with_current:,.2f} 元，超过 10000 元上限，"
            "请立即调用 freeze_claim_in_sap 冻结]"
        )
    return (
        f"{alert}【全局已审批流水脱敏摘要】筛选窗口：{start} 至 {end}（含首尾） | "
        f"有效发票笔数：{len(matches)} 笔 | 历史累计金额：{total:,.2f} 元 | "
        f"当前单据金额：{amount_current:,.2f} 元 | 含本单累计：{total_with_current:,.2f} 元。"
        "超过 10000 元触发拆分报销红线。"
    )


@mcp.tool()
def check_vendor_recent_total(claim_id: str) -> str:
    """查询已分配单据供应商的全局近七天累计，返回脱敏摘要。"""
    with closing(connect_db()) as connection, connection:
        connection.execute("BEGIN")
        actor = require_actor(connection, "AUDITOR")
        claim = visible_claim(connection, actor, claim_id)
        invoices = connection.execute(
            """SELECT vendor_name, invoice_date, amount, status
               FROM invoice_history WHERE vendor_name = ? AND status = 'APPROVED'""",
            (claim["vendor_name"].strip(),),
        )
        return vendor_history_summary(
            claim["vendor_name"], claim["invoice_date"], invoices, claim["amount"],
        )


@mcp.tool()
def freeze_claim_in_sap(claim_id: str, reason: str) -> str:
    """执行已由页面确认、且分配给当前专员的冻结建议。"""
    claim_id, reason = claim_id.strip(), reason.strip()
    if not claim_id or not reason:
        raise ValueError("报销单号和冻结原因不能为空。")
    with closing(connect_db()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        actor = require_actor(connection, "AUDITOR")
        claim = visible_claim(connection, actor, claim_id)
        approval = os.environ.pop("ERP_FREEZE_CONFIRMATION", "")
        expected = {"user_id": actor["user_id"], "claim_id": claim_id, "reason": reason}
        if not approval or json.loads(approval) != expected:
            raise PermissionError("缺少与该建议匹配的人工确认。")
        if claim["status"] != "PENDING":
            raise ValueError(f"单据状态为 {claim['status']}，无法冻结。")
        connection.execute("UPDATE sap_claims SET status = 'FROZEN' WHERE claim_id = ?", (claim_id,))
        connection.execute(
            "INSERT INTO audit_logs (claim_id, action, reason) VALUES (?, ?, ?)",
            (claim_id, "FREEZE", reason),
        )
        record_access(connection, actor["user_id"], claim_id, "ACTION", f"冻结：{reason}")
    return f"报销单 {claim_id} 已冻结，原因已写入审计日志。"


if __name__ == "__main__":
    mcp.run(transport="stdio")
