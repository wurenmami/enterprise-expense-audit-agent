import asyncio
import os
import re
import traceback
from html import escape
from pathlib import Path

import streamlit as st

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

from audit_agent import call_workspace_tool, confirm_freeze, run_audit
from init_db import USERS


ROOT = Path(__file__).resolve().parent
POLICY = ROOT / "docs" / "travel_policy_2026.txt"
DEMO_ACCOUNTS = {
    user_id: f"{region}财务" if role == "FINANCE" else display_name
    for user_id, display_name, role, region in USERS
}
DEMO_ACTOR_KEY = "demo_actor_header"
ROLE_PERMISSIONS = {
    "FINANCE": ("普通财务", "查看本区本人经办的单据"),
    "AUDITOR": ("审计专员", "查证本区分配给自己的单据，人工确认后可冻结"),
    "SUPERVISOR": ("审计主管", "跨区查看单据、排单与查日志，无冻结权限"),
}
PAGE_STYLE = """
<style>
[data-testid="stAppDeployButton"] { display: none; }
[data-testid="stMainBlockContainer"] { padding-top: 2.25rem; padding-bottom: 2rem; }
.stVerticalBlock.st-key-erp_identity_card {
    display: grid;
    grid-auto-rows: max-content;
    align-content: start;
    justify-items: start;
    gap: 10px;
    padding-block: 12px;
    height: max-content;
}
.erp-identity-row {
    display: flex;
    min-width: 0;
}
.st-key-erp_identity_card > [data-testid="stElementContainer"]:has(.erp-identity-row) {
    min-block-size: max-content;
}
.erp-identity {
    display: inline-flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px 14px;
    min-width: 0;
    color: #475569;
    font-size: .875rem;
    line-height: 1.45;
}
.erp-identity-account {
    display: inline-flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
}
.erp-role {
    border-radius: 4px;
    padding: .18rem .48rem;
    font-size: .82rem;
    font-weight: 650;
}
.erp-role--finance { background: #e8f0fa; color: #0f4c81; }
.erp-role--auditor { background: #fdf4e3; color: #854d0e; }
.erp-role--supervisor { background: #f0ebf8; color: #5b21b6; }
.erp-account { color: #0f172a; font-family: ui-monospace, monospace; font-size: .82rem; }
.erp-mode { color: #475569; font-size: .8rem; }
.erp-identity-meta { border-inline-start: 1px solid #dbe3ed; padding-inline-start: 14px; }
.erp-identity-meta strong { color: #0f172a; font-weight: 600; }
@media (max-width: 640px) {
    .erp-identity-meta { border-inline-start: 0; padding-inline-start: 0; }
}
</style>
"""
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


def retain_demo_actor():
    state = st.session_state
    if state[DEMO_ACTOR_KEY] is None:
        previous = state.get("workspace_actor")
        state[DEMO_ACTOR_KEY] = previous if previous in DEMO_ACCOUNTS else next(iter(DEMO_ACCOUNTS))


def choose_demo_actor():
    options = list(DEMO_ACCOUNTS)
    previous = st.session_state.get("workspace_actor")
    default = previous if previous in DEMO_ACCOUNTS else options[0]
    selector = getattr(st, "segmented_control", None) or getattr(st, "pills", None)
    widget = {
        "label": "快捷切换账号",
        "options": options,
        "format_func": DEMO_ACCOUNTS.get,
        "key": DEMO_ACTOR_KEY,
        "label_visibility": "collapsed",
    }
    if selector is not None:
        return selector(**widget, default=default, on_change=retain_demo_actor) or default
    return st.radio(**widget, index=options.index(default), horizontal=True)


def workspace_header(fixed_actor, demo_enabled):
    state = st.session_state
    card = st.container(border=True, key="erp_identity_card")
    actor_id = fixed_actor
    if demo_enabled:
        with card:
            actor_id = choose_demo_actor()

    if state.get("workspace_actor") != actor_id:
        for key in ("audit_proposal", "audit_trace", "audit_notice", "assignment_notice"):
            state.pop(key, None)
        state.workspace_actor = actor_id

    if not actor_id:
        card.info("请在服务端配置 ERP_ACTOR_ID，或设置 DEMO_MODE=1 开启本地演示，再重启应用。")
        return None
    try:
        workspace = workspace_tool(actor_id, "list_claims")
    except Exception as error:
        card.error(f"MCP 工作区加载失败（{type(error).__name__}）。请检查账号与数据库初始化。")
        return None

    actor = workspace["actor"]
    role_code = actor["role"]
    role, permissions = ROLE_PERMISSIONS[role_code]
    region = actor["region"] or "北京、广州"
    mode = "演示模式" if demo_enabled else "身份锁定"
    card.html(
        f'<div class="erp-identity-row"><div class="erp-identity">'
        f'<span class="erp-identity-account">'
        f'<span class="erp-role erp-role--{role_code.lower()}">{role}</span>'
        f'<span class="erp-account">{escape(actor["user_id"])}</span>'
        f'<span class="erp-mode">{mode}</span></span>'
        f'<span class="erp-identity-meta">管辖 <strong>{escape(region)}</strong></span>'
        f'<span class="erp-identity-meta">{permissions}</span></div></div>',
    )
    return workspace


def workspace_tool(actor_id, name, **arguments):
    return asyncio.run(call_workspace_tool(name, arguments, actor_id=actor_id))


def supervisor_panel(actor_id, auditors):
    choices = {row["user_id"]: f"{row['display_name']}（{row['region']}）" for row in auditors}
    with st.form("assign_claims"):
        auditor_id = st.selectbox("分配给审计专员", choices, format_func=choices.get)
        count = st.number_input("分配条数", min_value=1, max_value=100, value=1)
        if st.form_submit_button("分配待审单据", disabled=not choices):
            result = workspace_tool(actor_id, "assign_claims", auditor_id=auditor_id, count=count)
            st.session_state["assignment_notice"] = f"已分配 {result['assigned']} 条单据。"
            st.rerun()
    if st.session_state.get("assignment_notice"):
        st.success(st.session_state["assignment_notice"])
    st.subheader("访问与操作日志")
    region = st.selectbox("筛选归属区", ["全部", "北京", "广州"])
    page = st.number_input("日志页码", min_value=1, value=1)
    result = workspace_tool(actor_id, "list_audit_access_logs", region="" if region == "全部" else region,
                            limit=50, offset=(page - 1) * 50)
    st.dataframe(result["logs"], hide_index=True)


def audit_tab(workspace):
    st.header("报销单 AI 自动审计")
    if workspace is None:
        return
    actor = workspace["actor"]
    actor_id = actor["user_id"]
    claims = {row["claim_id"]: row for row in workspace["claims"]}
    with st.container(border=True):
        st.subheader("报销单列表")
        st.dataframe(list(claims.values()), hide_index=True)

    with st.container(border=True):
        if actor["role"] == "SUPERVISOR":
            st.subheader("排单与日志")
            try:
                supervisor_panel(actor_id, workspace["auditors"])
            except Exception as error:
                st.error(f"主管操作失败（{type(error).__name__}）。请核对分配或日志状态。")
        elif actor["role"] == "FINANCE":
            st.subheader("经办单据详情")
            with st.form("finance_claim_detail"):
                claim_id = st.selectbox("选择经办单据", list(claims))
                if st.form_submit_button("查看详情", disabled=not claims):
                    try:
                        st.json(workspace_tool(actor_id, "get_claim", claim_id=claim_id))
                    except Exception:
                        st.error("单据不可访问。")
        else:
            st.subheader("AI 深度审计工作台")
            auditor_workbench(actor_id, claims)


def auditor_workbench(actor_id, claims):
    state = st.session_state
    pending = state.get("audit_proposal")
    eligible = [claim_id for claim_id, claim in claims.items() if claim["status"] == "PENDING"]
    picker, action = st.columns([2, 1], vertical_alignment="bottom")
    claim_id = picker.selectbox("选择待审报销单", eligible, disabled=bool(pending) or not eligible)
    start = action.button("启动 AI 深度审计 Agent", type="primary", disabled=bool(pending) or not eligible)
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
            claim = workspace_tool(actor_id, "get_claim", claim_id=claim_id)
            result = asyncio.run(run_audit(claim, policy, trace, actor_id=actor_id))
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
                outcome = asyncio.run(confirm_freeze(pending, actor_id=actor_id))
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


if load_dotenv is not None:
    load_dotenv(ROOT / ".env", override=False)
fixed_actor = os.environ.get("ERP_ACTOR_ID")
demo_enabled = not fixed_actor and os.environ.get("DEMO_MODE", "").strip().lower() in {"1", "true"}
st.set_page_config(
    page_title="车企智能费控与合规审计系统",
    layout="wide",
    initial_sidebar_state="collapsed",
)
st.markdown(PAGE_STYLE, unsafe_allow_html=True)
st.title("车企智能费控与合规审计系统")
policy_tab, review_tab = st.tabs(["差旅政策问答", "报销单 AI 自动审计"])
with policy_tab:
    policy_lookup()
with review_tab:
    audit_tab(workspace_header(fixed_actor, demo_enabled))
