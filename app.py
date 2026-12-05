import asyncio
import re
import sqlite3
import traceback
from contextlib import closing
from pathlib import Path

import streamlit as st

from init_db import DB_PATH


POLICY = Path(__file__).resolve().parent / "docs" / "travel_policy_2026.txt"
TOPICS = (
    ("住宿", "酒店", "北京", "上海", "广州", "深圳", "城市", "p5", "p6", "p7", "p8"),
    ("预订", "机票", "航司", "国旅", "垫付", "酒店"),
    ("餐补", "餐饮", "吃饭", "招待", "客户", "crm", "包干"),
    ("时效", "逾期", "报销", "发票日期", "开具", "多久", "多少天"),
)


def policy_lookup():
    try:
        policy = POLICY.read_text(encoding="utf-8")
    except OSError:
        st.error("无法读取差旅制度文件。")
        return

    sections = re.split(r"(?m)^([1-4])[.] ", policy)
    question = st.text_input("输入差旅政策问题", placeholder="例如：P7 员工去上海出差，住宿上限是多少？")
    if question.strip():
        query = question.casefold()
        matches = [
            section.strip()
            for number, section in zip(sections[1::2], sections[2::2])
            if any(keyword in query for keyword in TOPICS[int(number) - 1])
        ]
        if matches:
            st.subheader("相关条款")
            for section in matches:
                st.markdown(section)
        else:
            st.info("没有匹配到条款。可以尝试输入住宿、机票、餐补、招待或报销。")

    with st.expander("查看制度原文"):
        st.text(policy)


def audit_tab():
    st.header("报销单 AI 自动审计")
    try:
        with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            claims = {row["claim_id"]: dict(row) for row in db.execute(
                "SELECT * FROM sap_claims ORDER BY claim_id"
            )}
            logs = [dict(row) for row in db.execute(
                "SELECT * FROM audit_logs ORDER BY log_id DESC"
            )]
    except sqlite3.Error:
        st.error("无法读取 ERP 数据库。请检查数据库或运行 python init_db.py。")
        return

    st.dataframe(list(claims.values()), hide_index=True)
    state = st.session_state
    pending = state.get("audit_proposal")
    eligible = [claim_id for claim_id, claim in claims.items() if claim["status"] == "PENDING"]
    claim_id = st.selectbox("选择待审报销单", eligible, disabled=bool(pending) or not eligible)
    start = st.button("启动 AI 深度审计 Agent", disabled=bool(pending) or not eligible)
    with st.expander("Agent 思考与 MCP 工具调用轨迹", expanded=start):
        st.caption("显示审计步骤、工具参数与返回结果。")
        timeline = st.empty()

    def render_trace():
        timeline.text("\n\n".join(state.get("audit_trace", [])) or "尚无审计记录。")

    def trace(event):
        state.audit_trace.append(event)
        render_trace()

    render_trace()
    if start:
        state.audit_trace = []
        state.pop("audit_notice", None)
        try:
            from audit_agent import run_audit

            policy = POLICY.read_text(encoding="utf-8")
            result = asyncio.run(run_audit(claims[claim_id], policy, trace))
            if "proposal" in result:
                state.audit_proposal = result["proposal"]
                st.rerun()
            state.audit_notice = result["summary"]
        except Exception as error:
            st.error(f"审计中断（{type(error).__name__}）。请检查 MCP 服务、模型配置和网络。")
            st.code(traceback.format_exc(), language="text")

    if pending:
        st.warning(f"待审批的 SAP 冻结建议\n\n单据号：{pending['claim_id']}\n\n违规原因：{pending['reason']}")
        confirm, reject = st.columns(2)
        current = claims.get(pending["claim_id"], {})
        if confirm.button("确认执行 SAP 冻结", disabled=current.get("status") != "PENDING"):
            try:
                from audit_agent import confirm_freeze

                outcome = asyncio.run(confirm_freeze(pending))
            except Exception as error:
                st.error(f"冻结调用未确认成功（{type(error).__name__}）。请核对单据状态。")
                st.code(traceback.format_exc(), language="text")
            else:
                trace(f"人工确认，MCP 返回：{outcome}")
                state.audit_notice = outcome
                state.pop("audit_proposal")
                st.rerun()
        if reject.button("驳回建议（转人工处理）"):
            trace("人工驳回冻结建议，转人工处理。")
            state.audit_notice = f"{pending['claim_id']} 的冻结建议已驳回，请转人工处理。"
            state.pop("audit_proposal")
            st.rerun()

    if state.get("audit_notice"):
        st.info(state.audit_notice)
    st.subheader("审计日志")
    if logs:
        st.dataframe(logs, hide_index=True)
    else:
        st.caption("暂无审计日志。")


st.set_page_config(page_title="车企智能费控与合规审计系统", layout="wide")
st.title("车企智能费控与合规审计系统")
policy_tab, review_tab = st.tabs(["差旅政策问答", "报销单 AI 自动审计"])
with policy_tab:
    policy_lookup()
with review_tab:
    audit_tab()
