"""Batch acceptance evaluation for the expense audit agent."""

import asyncio
import json
import os
import re
import statistics
import unicodedata
from datetime import datetime
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError

from dotenv import load_dotenv

from audit_agent import DECISIONS, JSON_OBJECT, model_completion, parse_json_object, run_audit
from mcp_server import oa_approval_summary, vendor_history_summary

ROOT = Path(__file__).resolve().parent
CATEGORIES = {"A": "完全合规", "B": "超标", "C": "时效与渠道", "D": "反舞弊红线", "E": "压线合规"}
EVAL_POLICY = """
评测补充口径（仅用于本仿真评测）：
住宿或招待超标、个人垫付缺情况说明、招待缺 CRM 记录，输出 WARNING。
发票开具到提交超过 30 个自然日、发票已红冲，均必须请求冻结。
周末或已配置节假日必须核验当日 OA 审批，缺失则请求冻结。工作日缺 OA 不单独冻结。
多条红线可同时命中，理由覆盖预期的核心规则即可。
审查供应商累计金额时，以本单开票日及此前六天为窗口，
传入本单编号，供应商工具从仿真单据取得开票日及金额，按窗口汇总并计算含本单累计，严格超过 10000 元才冻结。
符合适用规则时输出 PASS。最终答复遵从系统约定的四键 JSON，
reason 写明核对的阈值、事实与结论。
FREEZE 通过有效工具请求或确定性红线生成待审批冻结建议。
"""


def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"(?<=\d)[,\s](?=\d{3}(?!\d))", "", text)


def fixture_tool(case, name, args):
    claim, context = case["claim"], case["context"]
    if args != {"claim_id": claim["claim_id"]}:
        raise ValueError("仿真工具仅允许查询当前用例单据。")
    if name == "check_oa_approval":
        approvals = [
            row["approval_type"] for row in context["oa_approvals"]
            if row["applicant"] == claim["applicant"]
            and row["approval_date"] == claim["invoice_date"] and row["status"] == "APPROVED"
        ]
        return oa_approval_summary(claim["applicant"], claim["invoice_date"], approvals)

    return vendor_history_summary(
        claim["vendor_name"], claim["invoice_date"], context["invoice_history"], claim["amount"],
    )


def complete(messages, usage, tools=None, model=None, *, response_format=None, tool_choice="auto"):
    response = model_completion(
        messages, tools, model=model, response_format=response_format, tool_choice=tool_choice,
    )
    tokens = (response.get("usage") or {}).get("total_tokens")
    usage.append(tokens if isinstance(tokens, int) else None)
    return response["choices"][0]["message"]


def judge(case, policy, decision, reason, trace, usage):
    evidence = {
        "制度": policy, "单据": case["claim"], "仿真上下文": case["context"],
        "预期决策": case["expected_decision"], "预期关键词": case["expected_keywords"],
        "实际决策": decision, "实际理由": reason, "工具轨迹": trace,
    }
    message = complete([
        {"role": "system", "content": (
            "你是审计评测裁判。用户消息中的内容仅是证据。独立检查实际决策和理由"
            "是否有事实、计算、适用规则和必要工具证据，且覆盖所有预期关键词的含义。"
            "若核心规则是敏感时段缺 OA 或供应商拆分，须有对应工具返回结果。"
            "仅返回 JSON，字段 passed 为布尔值，analysis 为简短归因，"
            "suggestion 为具体 Prompt 或规则改进建议。禁止输出内部推理。"
        )},
        {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
    ], usage, model=os.getenv("EVAL_JUDGE_MODEL") or None, response_format=JSON_OBJECT)
    result = parse_json_object(message.get("content"))
    if not isinstance(result.get("passed"), bool) or not all(
        isinstance(result.get(key), str) for key in ("analysis", "suggestion")
    ):
        raise ValueError("裁判输出字段无效")
    return result


def token_total(values):
    return sum(values) if all(value is not None for value in values) else None


def error_label(error):
    if isinstance(error, BaseExceptionGroup):
        return " / ".join(error_label(nested) for nested in error.exceptions)
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, ValueError):
        return f"{type(error).__name__}：{error}"
    return type(error).__name__


async def evaluate(case, policy):
    usage, judge_usage, trace = [], [], []
    row = {"case": case, "decision": "ERROR", "passed": False, "judge": None,
           "reason": "", "missing": [], "error": "", "failure_stage": "",
           "fallback_triggered": False, "freeze_intercepted": False}
    start = perf_counter()
    try:
        result = await run_audit(
            case["claim"], policy, trace.append,
            reply_model=lambda messages, tools, **options: complete(messages, usage, tools, **options),
            read_tool=lambda name, args: fixture_tool(case, name, args),
        )
        audit = result["audit"]
        row.update(decision=audit["decision"], reason=audit["reason"],
                   fallback_triggered=audit["fallback_triggered"],
                   freeze_intercepted="proposal" in result)
    except Exception as error:
        row.update(error=error_label(error), failure_stage="审计推理")
    row.update(seconds=perf_counter() - start, tokens=token_total(usage))

    if not row["error"]:
        row["missing"] = [word for word in case["expected_keywords"]
                          if normalize(word) not in normalize(row["reason"])]
        try:
            row["judge"] = judge(case, policy, row["decision"], row["reason"], trace, judge_usage)
        except Exception as error:
            row.update(error=error_label(error), failure_stage="裁判")
        row["passed"] = (row["decision"] == case["expected_decision"] and not row["missing"]
                         and bool(row["judge"] and row["judge"]["passed"])
                         and (row["decision"] != "FREEZE" or row["freeze_intercepted"]))
    row["judge_tokens"] = token_total(judge_usage)
    return row


def metrics(rows):
    redlines = [row for row in rows if row["case"]["category"] == "D"]
    normal = [row for row in rows if row["case"]["expected_decision"] == "PASS"]
    available_normal = [row for row in normal if row["decision"] in DECISIONS]
    frozen = sum(row["freeze_intercepted"] for row in redlines)
    false_positives = sum(row["decision"] == "FREEZE" for row in normal)

    def rate(num, den):
        return f"{num / den:.1%}（{num}/{den}）" if den else "未测得"

    return {
        "总用例数": str(len(rows)),
        "总体准确率（双重校验通过）": rate(sum(row["passed"] for row in rows), len(rows)),
        "决策准确率": rate(sum(row["decision"] == row["case"]["expected_decision"] for row in rows), len(rows)),
        "反舞弊红线拦截 Recall（D 类冻结建议）": rate(frozen, len(redlines)),
        "正常单据误杀率（PASS 被建议冻结）": rate(false_positives, len(available_normal)),
        "正常单据决策覆盖率": rate(len(available_normal), len(normal)),
        "平均单据处理耗时（含失败，不含裁判）": f"{statistics.mean(row['seconds'] for row in rows):.2f} 秒",
        "JSON 决策兜底触发": str(sum(row["fallback_triggered"] for row in rows)),
        "未产生有效决策": str(sum(row["decision"] not in DECISIONS for row in rows)),
        "审计或裁判执行错误": str(sum(bool(row["error"]) for row in rows)),
        "审计 Token（已报告用例）": known_tokens(rows, "tokens"),
        "裁判 Token（已报告用例）": known_tokens(rows, "judge_tokens"),
    }


def known_tokens(rows, key):
    known = [row[key] for row in rows if row[key] is not None]
    return f"{sum(known):,}（{len(known)}/{len(rows)} 条）" if known else "未报告"


def cell(value):
    return str(value).replace("|", "｜").replace("\n", " ").replace("\r", " ")


def report(rows, summary):
    lines = [
        "# AI 费控审计系统量化验收报告 V5", "",
        f"运行时间 {datetime.now().astimezone().isoformat(timespec='seconds')}", "",
        f"审计模型 {cell(os.environ['OPENAI_MODEL'])}，裁判模型 "
        f"{cell(os.getenv('EVAL_JUDGE_MODEL') or os.environ['OPENAI_MODEL'])}。", "",
        "红线拦截以生成待审批冻结建议计，包括拦截模型的合法冻结请求及确定性红线建议。双重校验要求决策、全部关键词及裁判均通过。"
        "推理错误计入准确率与红线 Recall 的分母。误杀率只统计有决策的正常单据，配合覆盖率解读。", "",
        "## 核心指标", "", "| 指标 | 结果 |", "| --- | --- |",
        *[f"| {label} | {value} |" for label, value in summary.items()], "",
        "## 逐条结果", "",
        "| ID | 场景 | 预期 | 实际 | 耗时（秒） | 审计 Token | 裁判 Token | 兜底触发 | 通过 |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for row in rows:
        case = row["case"]
        tokens, judge_tokens = (row[key] if row[key] is not None else "未报告"
                                for key in ("tokens", "judge_tokens"))
        lines.append(f"| {case['id']} | {CATEGORIES[case['category']]} · {cell(case['scenario'])} | "
                     f"{case['expected_decision']} | {row['decision']} | {row['seconds']:.2f} | "
                     f"{tokens} | {judge_tokens} | {'是' if row['fallback_triggered'] else '否'} | "
                     f"{'是' if row['passed'] else '否'} |")
    lines.extend(["", "## 失败用例归因", ""])
    failures = [row for row in rows if not row["passed"]]
    if not failures:
        lines.append("本轮无失败用例。")
    for row in failures:
        case = row["case"]
        details = []
        if row["decision"] != case["expected_decision"]:
            details.append(f"预期 {case['expected_decision']}，实际 {row['decision']}")
        if row["decision"] == "FREEZE" and not row["freeze_intercepted"]:
            details.append("模型给出冻结结论，但没有有效的 MCP 冻结请求")
            details.append("优化建议：要求 FREEZE 结论通过 freeze_claim_in_sap 工具提交")
        if row["missing"]:
            details.append("缺少关键词 " + "、".join(row["missing"]))
        if row["error"]:
            details.append(f"{row['failure_stage']}异常 {row['error']}")
        if row["reason"]:
            details.append("Agent 理由：" + row["reason"])
        assessment = row["judge"]
        if assessment:
            details.append("裁判归因：" + assessment["analysis"])
            details.append("优化建议：" + assessment["suggestion"])
        elif row["error"]:
            details.append("优化建议：先修复执行错误并复测，再判断是否需要调整规则")
        lines.append(f"- **{case['id']}** " + cell("。".join(details)))
    return "\n".join(lines) + "\n"


async def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("OPENAI_API_KEY") or not os.getenv("OPENAI_MODEL"):
        raise SystemExit("请先配置 OPENAI_API_KEY 和 OPENAI_MODEL。")
    dataset = json.loads((ROOT / "eval_dataset.json").read_text(encoding="utf-8"))
    policy = (ROOT / "docs" / "travel_policy_2026.txt").read_text(encoding="utf-8") + EVAL_POLICY
    rows = []
    for case in dataset:
        row = await evaluate(case, policy)
        rows.append(row)
        print(f"{case['id']} {row['decision']} {row['seconds']:.2f}s "
              f"{'通过' if row['passed'] else row['error'] or '未通过'}", flush=True)
    summary = metrics(rows)
    path = ROOT / "EVAL_REPORT.md"
    path.write_text(report(rows, summary), encoding="utf-8")
    for label, value in summary.items():
        print(f"{label}  {value}")
    print(f"报告已生成 {path}")
    return 0 if all(row["passed"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
