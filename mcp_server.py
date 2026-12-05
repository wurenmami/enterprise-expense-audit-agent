import os
import sqlite3
from contextlib import closing
from datetime import date as calendar_date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from mcp.server.fastmcp import FastMCP

from init_db import DB_PATH

mcp = FastMCP("enterprise-erp")


def connect_db():
    return sqlite3.connect(f"{DB_PATH.as_uri()}?mode=rw", uri=True)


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
def check_oa_approval(applicant: str, date: str) -> str:
    """查询员工已批准的 OA 审批。周末或配置的敏感日期无审批时返回 ALERT。"""
    with closing(connect_db()) as connection:
        approvals = [
            row[0] for row in connection.execute(
                """SELECT approval_type FROM oa_approvals
                   WHERE applicant = ? AND approval_date = ? AND status = 'APPROVED'""",
                (applicant.strip(), date),
            )
        ]
    return oa_approval_summary(applicant, date, approvals)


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
    matches = sorted(
        (invoice["invoice_date"], invoice["invoice_id"], Decimal(str(invoice["amount"])))
        for invoice in invoices
        if invoice["vendor_name"] == vendor_name and invoice["status"] == "APPROVED"
        and start <= invoice["invoice_date"] <= end
    )
    total = sum((amount for _, _, amount in matches), Decimal("0"))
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
    details = "；".join(
        f"{invoice_id} {day} {amount:,.2f} 元" for day, invoice_id, amount in matches
    ) or "无"
    return (
        f"{alert}【系统已自动筛选近 7 个自然日内的历史已审批发票】"
        f"供应商：{vendor_name} | 筛选窗口：{start} 至 {end}（含首尾） | "
        f"历史有效发票笔数：{len(matches)} 笔 | 历史累计金额：{total:,.2f} 元"
        f"（明细：{details}） | 当前单据金额：{amount_current:,.2f} 元 | "
        f"含本单累计：{total_with_current:,.2f} 元。超过 10000 元触发拆分报销红线。"
    )


@mcp.tool()
def check_vendor_recent_total(
    vendor_name: str, current_amount: float = 0.0, current_claim_date: str = "",
) -> str:
    """累计近七天已审批流水和本单金额，超限返回 ALERT。日期省略时以中国区当天为准。"""
    with closing(connect_db()) as connection:
        connection.row_factory = sqlite3.Row
        invoices = connection.execute(
            """SELECT invoice_id, vendor_name, invoice_date, amount, status
               FROM invoice_history WHERE vendor_name = ? AND status = 'APPROVED'""",
            (vendor_name.strip(),),
        )
        return vendor_history_summary(vendor_name, current_claim_date, invoices, current_amount)


@mcp.tool()
def freeze_claim_in_sap(claim_id: str, reason: str) -> str:
    """冻结指定报销单，并将原因写入审计日志。"""
    claim_id = claim_id.strip()
    reason = reason.strip()
    if not claim_id or not reason:
        return "报销单号和冻结原因不能为空。"

    with closing(connect_db()) as connection, connection:
        changed = connection.execute(
            """UPDATE sap_claims SET status = 'FROZEN'
               WHERE claim_id = ? AND status = 'PENDING'""",
            (claim_id,),
        ).rowcount
        if not changed:
            existing = connection.execute(
                "SELECT status FROM sap_claims WHERE claim_id = ?", (claim_id,),
            ).fetchone()
            if existing is None:
                return f"未找到报销单 {claim_id}。"
            if existing[0] == "FROZEN":
                return f"报销单 {claim_id} 已冻结。"
            return f"报销单 {claim_id} 当前状态为 {existing[0]}，无法冻结。"
        connection.execute(
            "INSERT INTO audit_logs (claim_id, action, reason) VALUES (?, ?, ?)",
            (claim_id, "FREEZE", reason),
        )
    return f"报销单 {claim_id} 已冻结，原因已写入审计日志。"


if __name__ == "__main__":
    mcp.run(transport="stdio")
