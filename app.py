import asyncio
import os
import re
import traceback
from pathlib import Path

import streamlit as st

from audit_agent import call_workspace_tool, confirm_freeze, run_audit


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


def workspace_tool(name, **arguments):
    return asyncio.run(call_workspace_tool(name, arguments))


def supervisor_panel(auditors):
    choices = {row["user_id"]: f"{row['display_name']}（{row['region']}）" for row in auditors}
    with st.form("assign_claims"):
        auditor_id = st.selectbox("分配给审计专员", choices, format_func=choices.get)
        count = st.number_input("分配条数", min_value=1, max_value=100, value=1)
        if st.form_submit_button("分配待审单据", disabled=not choices):
            result = workspace_tool("assign_claims", auditor_id=auditor_id, count=count)
            st.session_state["assignment_notice"] = f"已分配 {result['assigned']} 条单据。"
            st.rerun()
    if st.session_state.get("assignment_notice"):
        st.success(st.session_state["assignment_notice"])
    st.subheader("访问与操作日志")
    region = st.selectbox("筛选归属区", ["全部", "北京", "广州"])
    page = st.number_input("日志页码", min_value=1, value=1)
    result = workspace_tool("list_audit_access_logs", region="" if region == "全部" else region,
                            limit=50, offset=(page - 1) * 50)
    st.dataframe(result["logs"], hide_index=True)


def audit_tab():
    st.header("报销单 AI 自动审计")
    if not os.environ.get("ERP_ACTOR_ID"):
        st.info("请在服务端配置 ERP_ACTOR_ID 后重启，以加载对应的测试账号。")
        return
    try:
        workspace = workspace_tool("list_claims")
        actor = workspace["actor"]
        claims = {row["claim_id"]: row for row in workspace["claims"]}
        st.caption(f"当前账号：{actor['display_name']}")
        st.dataframe(list(claims.values()), hide_index=True)
        if actor["role"] == "SUPERVISOR":
            supervisor_panel(workspace["auditors"])
            return
    except Exception as error:
        st.error(f"MCP 工作区加载失败（{type(error).__name__}）。请检查账号与数据库初始化。")
        return

    if actor["role"] == "FINANCE":
        with st.form("finance_claim_detail"):
            claim_id = st.selectbox("选择经办单据", list(claims))
            if st.form_submit_button("查看详情", disabled=not claims):
                try:
                    st.json(workspace_tool("get_claim", claim_id=claim_id))
                except Exception:
                    st.error("单据不可访问。")
        return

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
            policy = POLICY.read_text(encoding="utf-8")
            claim = workspace_tool("get_claim", claim_id=claim_id)
            result = asyncio.run(run_audit(claim, policy, trace))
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


st.set_page_config(page_title="车企智能费控与合规审计系统", layout="wide")
st.title("车企智能费控与合规审计系统")
policy_tab, review_tab = st.tabs(["差旅政策问答", "报销单 AI 自动审计"])
with policy_tab:
    policy_lookup()
with review_tab:
    audit_tab()
