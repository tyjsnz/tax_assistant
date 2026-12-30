"""Agent 编排层：对话循环、工具调用、无 API Key 的本地确定性回复。

流程
----
1. :func:`run_turn`：有 API Key 时，用「税小智」System Prompt + 实时上下文 + 历史消息
   发起对话；模型返回 tool_calls 时调用 :func:`agent.tools.call_tool`，把结果回灌给模型，
   最多循环 ``max_rounds`` 轮，最终输出中文答复并附免责声明；
2. 无 API Key 或 DeepSeek 调用失败时，自动回退 :func:`local_reply`：
   基于 :mod:`agent.intent_router` + :mod:`engine` + :mod:`ledger` + :mod:`knowledge`
   生成确定性中文回复，``error`` 字段说明降级原因；
3. :func:`build_context` 汇总企业画像、现行政策参数、本季度台账摘要、最近申报截止日，
   作为 System Prompt 的实时上下文。

安全：算税数字全部来自工具（确定性引擎），模型只负责解释；输出统一附
``config.DISCLAIMER``。
"""

from __future__ import annotations

import json
from typing import Iterator, Any

import config
import engine
from agent import intent_router, tools
from agent.llm_client import DeepSeekClient, DeepSeekError, get_client
from agent.prompt_templates import (
    DISCLAIMER,
    OFFLINE_HINT,
    build_system_prompt,
)
from engine.money import pct, round2, yuan

#: 工具结果回灌给模型时的最大字符数（避免上下文过长）
_MAX_TOOL_CONTENT = 6000


# =============================================================================
# 实时上下文
# =============================================================================
def _ledger_snapshot() -> tuple[list[str], dict[str, Any]]:
    """本季度台账摘要（优先 ledger.reports.dashboard，降级为直接读台账）。"""
    lines: list[str] = []
    data: dict[str, Any] = {}
    quarter = engine.current_quarter()
    try:
        from ledger.reports import quarterly_summary

        summary = quarterly_summary(quarter)
        data = summary
        lines.append(
            f"- 本季度（{engine.period_label(quarter)}）收入含税 ¥{yuan(summary.get('income_inclusive'))}，"
            f"不含税 ¥{yuan(summary.get('income_exclusive'))}，"
            f"费用 ¥{yuan(summary.get('expense'))}，利润约 ¥{yuan(summary.get('profit'))}"
        )
        lines.append(
            f"- 本季度增值税 ¥{yuan(summary.get('vat'))}，附加税费 ¥{yuan(summary.get('surtax'))}，"
            f"研发费用 ¥{yuan(summary.get('rd_cost'))}（加计扣除 ¥{yuan(summary.get('rd_deduction'))}）"
        )
        counts = {}
        try:
            from ledger.store import storage_stats

            counts = storage_stats()
        except Exception:  # noqa: BLE001
            counts = {}
        lines.append(
            f"- 台账笔数：收入 {counts.get('income', 0)} 笔、费用 {counts.get('expense', 0)} 笔、"
            f"研发 {counts.get('rd', 0)} 条、合同 {counts.get('contracts', 0)} 份"
        )
    except Exception:  # noqa: BLE001 - 台账报表未就绪时按收入/费用台账汇总
        try:
            from ledger.income_ledger import period_totals as income_totals

            income = income_totals(quarter)
            lines.append(
                f"- 本季度（{engine.period_label(quarter)}）收入 {income.get('count', 0)} 笔，"
                f"含税 ¥{yuan(income.get('total_inclusive'))}，不含税 ¥{yuan(income.get('total_exclusive'))}"
                f"（专票含税 ¥{yuan(income.get('special_inclusive'))}）"
            )
            data["income"] = income
        except Exception:  # noqa: BLE001
            try:
                from ledger import store

                start, end = engine.period_range(quarter)
                rows = store.table("income").filter(start=start.isoformat(), end=end.isoformat())
                total_inclusive = round2(sum(row.get("inclusive_amount", 0) for row in rows))
                total_exclusive = round2(sum(row.get("exclusive_amount", 0) for row in rows))
                data["income"] = {"count": len(rows), "total_inclusive": total_inclusive}
                lines.append(
                    f"- 本季度（{engine.period_label(quarter)}）收入 {len(rows)} 笔，"
                    f"含税 ¥{yuan(total_inclusive)}，不含税 ¥{yuan(total_exclusive)}"
                )
            except Exception:  # noqa: BLE001
                lines.append("- 本季度台账暂无可用数据（尚未记账或台账模块未就绪）")
        try:
            from ledger.expense_ledger import period_totals as expense_totals

            expense = expense_totals(quarter)
            data["expense"] = expense
            lines.append(
                f"- 本季度费用 {expense.get('count', 0)} 笔，合计 ¥{yuan(expense.get('total'))}"
                f"（研发相关 ¥{yuan(expense.get('rd_total'))}）"
            )
        except Exception:  # noqa: BLE001
            try:
                from ledger import store

                start, end = engine.period_range(quarter)
                rows = store.table("expense").filter(start=start.isoformat(), end=end.isoformat())
                total = round2(sum(row.get("amount", 0) for row in rows))
                data["expense"] = {"count": len(rows), "total": total}
                lines.append(f"- 本季度费用 {len(rows)} 笔，合计 ¥{yuan(total)}")
            except Exception:  # noqa: BLE001
                pass
    return lines, data


def build_context() -> str:
    """构建 System Prompt 的实时上下文：企业画像、政策参数、台账摘要、最近截止日。

    未开启 ``ai_context_consent`` 时不发送企业名称、税号、客户、金额摘要；AI 服务
    在 ``run_turn`` 中也会回退为本地规则模式，避免“本地优先”变成误宣传。
    """
    parts: list[str] = []
    consent = config.is_ai_context_consent()
    if not consent:
        parts.append(
            "【企业信息】用户未授权将企业名称/税号/金额摘要发送给 AI；"
            "请只用公开政策和通用规则回答，不要猜测企业的具体金额或客户。"
        )
    else:
        try:
            company = config.get_company()
            parts.append(
                "【企业信息】"
                f"{company.get('name')}（{company.get('taxpayer_type')}，{company.get('industry')}）；"
                f"主管税务机关：{company.get('tax_authority')}；"
                f"今天：{config.today().isoformat()}。"
            )
        except Exception:  # noqa: BLE001
            pass

    try:
        quarter = engine.current_quarter()
        describe = engine.describe_policy(quarter)
        rate_lines = []
        for item in (describe.get("rates") or [])[:6]:
            rate_lines.append(f"{item.get('项目')}：{item.get('取值')}（{item.get('依据')}）")
        parts.append(
            "【现行政策参数】" + f"当前期间 {engine.period_label(quarter)}；" + "；".join(rate_lines)
            + f"；最后核验：{describe.get('last_verified') or '—'}。"
        )
    except Exception:  # noqa: BLE001
        pass

    if consent:
        try:
            from agent.company_scope import company_choices

            company_rows = company_choices()
            if company_rows:
                parts.append(
                    "【系统内账套列表】"
                    + "；".join(
                        f"{row.get('name')}（简称 {row.get('short_name') or '—'}，ID {row.get('id')}）"
                        for row in company_rows
                    )
                    + "。用户点名其他公司查询收入/费用/利润时，调用 query_company_summary 的 company 参数（只读，不会切换当前公司）；"
                    "不要因为不是当前公司而拒绝。"
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            ledger_lines, _ = _ledger_snapshot()
            if ledger_lines:
                parts.append("【本季度台账摘要】\n" + "\n".join(ledger_lines))
        except Exception:  # noqa: BLE001
            pass

    try:
        next_item = engine.next_deadline()
        if next_item:
            parts.append(
                "【最近申报截止日】"
                f"{next_item.get('due_date')}（{next_item.get('label') or ''}）：{next_item.get('name')}；"
                f"税款所属期 {next_item.get('tax_period_label') or '—'}。零申报也需按期提交。"
            )
    except Exception:  # noqa: BLE001
        pass

    parts.append(
        "【安全约束】算税数字必须来自工具调用；政策回答必须标注文号与生效日期；"
        "不编造政策、不建议逃税避税、不主动建议转账；输出末尾附免责声明。"
    )
    return "\n".join(parts)


# =============================================================================
# 本地确定性回复
# =============================================================================
def _ensure_disclaimer(text: str) -> str:
    """确保回复末尾带统一免责声明。"""
    content = (text or "").strip()
    if not content:
        content = "抱歉，我暂时无法回答这个问题。请换个说法，或告诉我具体的收入、费用、期间等信息。"
    if DISCLAIMER not in content:
        content = content.rstrip() + "\n\n" + DISCLAIMER
    return content


def _get_ledger_vat(period: str) -> dict[str, Any] | None:
    """从收入台账取数并计算增值税（用于用户未提供金额的算税提问）。"""
    if not period:
        return None
    try:
        from ledger.income_ledger import period_totals

        totals = period_totals(period)
        total = totals.get("total_inclusive") or 0
        special = totals.get("special_inclusive") or 0
        count = totals.get("count") or 0
        if total <= 0 and count == 0:
            return None
        result = engine.calc_vat(total, special, period)
        result["_from_ledger"] = True
        result["_ledger_count"] = count
        return result
    except Exception:  # noqa: BLE001
        pass
    try:
        from ledger import store

        start, end = engine.period_range(period)
        rows = store.table("income").filter(start=start.isoformat(), end=end.isoformat())
        if not rows:
            return None
        total = round2(sum(row.get("inclusive_amount", 0) for row in rows))
        special = round2(
            sum(row.get("inclusive_amount", 0) for row in rows if str(row.get("invoice_type")) == "专票")
        )
        if total <= 0:
            return None
        result = engine.calc_vat(total, special, period)
        result["_from_ledger"] = True
        result["_ledger_count"] = len(rows)
        return result
    except Exception:  # noqa: BLE001
        return None


def _vat_reply(data: dict[str, Any], *, from_ledger: bool = False) -> str:
    """用自然语言解释 calc_vat 结果（数字全部来自引擎）。"""
    period = data.get("period") or ""
    label = engine.period_label(period) if period else "本季度"
    within = bool(data.get("within_exemption_limit"))
    source_line = "（数据来自本季度收入台账）" if from_ledger else ""
    lines = [f"{label}增值税测算{source_line}：", ""]
    lines.append(
        f"- 含税销售额 ¥{yuan(data.get('total_inclusive'))}，换算不含税 ¥{yuan(data.get('total_exclusive'))}；"
    )
    lines.append(
        f"- 其中专票不含税 ¥{yuan(data.get('special_exclusive'))}，"
        f"普票+未开票不含税 ¥{yuan(data.get('ordinary_exclusive'))}；"
    )
    lines.append(
        f"- {'未超过' if within else '已超过'}季度免税额度 ¥{yuan(data.get('exemption_limit'))}"
        f"（不含税销售额 {'≤' if within else '>'} 30 万元）；"
    )
    lines.append(
        f"- **应缴增值税 ¥{yuan(data.get('vat_payable'))}**；免征增值税 ¥{yuan(data.get('vat_exempt'))}；"
        f"应缴附加税费 ¥{yuan(data.get('surtax'))}（六税两费减半后）；"
        f"合计应纳税费 **¥{yuan(data.get('total_tax'))}**。"
    )
    note = data.get("note")
    if note:
        lines.extend(["", f"说明：{note}"])
    for warning in (data.get("warnings") or [])[:3]:
        lines.append(f"⚠️ {warning}")
    lines.extend(
        [
            "",
            "📌 政策依据："
            + str(data.get("vat_policy_source") or "以主管税务机关公布的最新政策为准")
            + "；六税两费减半按财政部 税务总局公告2023年第12号（2023-01-01 至 2027-12-31）。",
        ]
    )
    return "\n".join(lines)


def _income_amount_hint() -> str:
    return (
        "请告诉我具体金额，例如：「今天收到云图科技 5000 元技术服务费，开了普票」。"
        "金额支持「万 / 元 / 块」等说法，我会自动换算并记入收入台账、生成分录。"
    )


def _iit_reply(data: dict[str, Any]) -> str:
    """用自然语言解释工资薪金个税累计预扣结果（数字全部来自 engine）。"""
    period = data.get("period") or ""
    label = engine.period_label(period) if period else "本期"
    if data.get("one_time_basic_deduction"):
        basic_note = "按 60,000 元一次性扣除"
    else:
        basic_note = f"5,000 元/月 × 已实际申报 {data.get('months_declared')} 个月"
    social_total = (data.get("cumulative_social_insurance") or 0) + (data.get("cumulative_housing_fund") or 0)
    lines = [
        f"{label}工资薪金个人所得税（累计预扣法）：",
        "",
        f"- 本年累计收入 ¥{yuan(data.get('cumulative_income'))}；",
        f"- 累计减除费用 ¥{yuan(data.get('cumulative_basic_deduction'))}（{basic_note}）；",
        f"- 累计专项扣除（三险一金）¥{yuan(social_total)}，"
        f"累计专项附加扣除 ¥{yuan(data.get('cumulative_special_additional'))}，"
        f"累计其他扣除 ¥{yuan(data.get('cumulative_other_deduction'))}；",
        f"- 累计应纳税所得额 ¥{yuan(data.get('cumulative_taxable_income'))}，"
        f"适用预扣率 {pct(data.get('applicable_rate'))}、速算扣除数 ¥{yuan(data.get('quick_deduction'))}；",
        f"- 累计应纳税额 ¥{yuan(data.get('cumulative_tax'))}，"
        f"累计已预扣 ¥{yuan(data.get('cumulative_tax_withheld'))}；",
        f"- **本期应预扣预缴 ¥{yuan(data.get('tax_payable'))}**。",
    ]
    if data.get("note"):
        lines.extend(["", f"说明：{data['note']}"])
    sources = data.get("policy_sources") or []
    if sources:
        lines.extend(["", "📌 政策依据："])
        for source in sources[:4]:
            lines.append(
                f"- {source.get('source')}（{source.get('effective_date')} 起）：{source.get('title')}"
            )
    for warning in (data.get("warnings") or [])[:3]:
        lines.append(f"⚠️ {warning}")
    if data.get("zero_declaration_note"):
        lines.extend(["", f"⚠️ {data['zero_declaration_note']}"])
    return "\n".join(lines)


def _cit_settlement_reply(data: dict[str, Any]) -> str:
    """用自然语言解释企业所得税年度汇算清缴结果（数字全部来自 engine）。"""
    year = data.get("year") or ""
    small = "符合" if data.get("qualifies_small_low_profit") else "不符合"
    label = data.get("payable_label") or "应补税额"
    amount = data.get("refund") or data.get("payable")
    lines = [
        f"{year} 年度企业所得税汇算清缴（辅助测算）：",
        "",
        f"- 会计利润 ¥{yuan(data.get('accounting_profit'))}；",
        f"- 纳税调整增加 ¥{yuan((data.get('limit_adjustment_add') or 0) + (data.get('manual_adjustment_add') or 0))}，"
        f"纳税调整减少 ¥{yuan(data.get('manual_adjustment_reduce'))}，"
        f"研发费用加计扣除 ¥{yuan(data.get('research_deduction'))}；",
    ]
    for item in data.get("limit_adjustment_items") or []:
        if not item.get("actual"):
            continue
        lines.append(
            f"  · {item['label']}：发生额 ¥{yuan(item['actual'])}，限额 ¥{yuan(item['limit'])}，"
            f"可扣除 ¥{yuan(item['deductible'])}，调增 ¥{yuan(item['adjustment_add'])}"
        )
    for item in data.get("manual_adjustment_items") or []:
        lines.append(f"  · {item['item_type']}（{item['direction']}）¥{yuan(item['adjustment_amount'])}")
    loss_result = data.get("loss_carryforward") or {}
    for line in loss_result.get("lines") or []:
        lines.append(
            f"  · {line['year']} 年度亏损 ¥{yuan(line['loss_amount'])}，"
            f"本年弥补 ¥{yuan(line['used_this_year'])}，剩余 ¥{yuan(line['remaining_after'])}（{line['status']}）"
        )
    lines.extend(
        [
            f"- 弥补以前年度亏损 ¥{yuan(data.get('loss_used'))} 后，"
            f"应纳税所得额 ¥{yuan(data.get('taxable_income'))}；",
            f"- {small}小型微利企业条件，适用税率 {pct(data.get('applicable_rate'))}"
            + ("（实际税负 5%）" if data.get("qualifies_small_low_profit") else "")
            + f"，应纳所得税额 ¥{yuan(data.get('corporate_tax'))}"
            f"（减免 ¥{yuan(data.get('tax_reduction'))}）；",
            f"- 已预缴企业所得税 ¥{yuan(data.get('prepaid_tax'))}；"
            f"**{label} ¥{yuan(amount)}**。",
        ]
    )
    if data.get("note"):
        lines.extend(["", f"说明：{data['note']}"])
    year_int = int(str(year)[:4]) if str(year)[:4].isdigit() else config.today().year
    lines.extend(
        [
            "",
            "📌 年度汇算口径：",
            "1. 以会计利润为起点，按税法做**纳税调增 / 调减**：业务招待费按发生额 60% 与营业收入 5‰ 孰低；"
            "广告费和业务宣传费不超过营业收入 15%；职工福利费 14%、职工教育经费 8%、工会经费 2%（以工资薪金总额为基数）；",
            "2. 纳税调整后所得可弥补**以前年度亏损**：一般企业 5 年，高新技术企业/科技型中小企业 10 年；",
            "3. 符合**小型微利企业**条件的，减按 25% 计入应纳税所得额、20% 税率，实际税负 **5%**；",
            f"4. 次年 **5 月 31 日**前（{year_int + 1}-05-31）在电子税务局完成企业所得税年度申报（A 类），多退少补。",
            "",
            "📌 资料准备：年度财务报表、总账/明细账与发票凭证、工资表与社保缴纳记录、研发项目资料与研发费用辅助账、"
            "纳税调整明细及依据、以前年度亏损台账、季度预缴申报表与完税凭证、优惠事项留存备查资料。",
        ]
    )
    sources = data.get("policy_sources") or []
    if sources:
        lines.extend(["", "📌 政策依据："])
        for source in sources[:5]:
            lines.append(
                f"- {source.get('source')}（{source.get('effective_date')} 起）：{source.get('title')}"
            )
    for warning in (data.get("warnings") or [])[:5]:
        lines.append(f"⚠️ {warning}")
    return "\n".join(lines)


def _compose_local(intent: str, text: str, route: dict[str, Any], result: dict[str, Any] | None) -> str:
    """根据意图与工具结果组织本地中文回复。"""
    arguments = route.get("arguments") or {}

    if intent == "calc_cit_loss":
        if result and result.get("ok"):
            return str(result.get("display") or "")
        error = str((result or {}).get("error") or "")
        return (
            "企业所得税弥补亏损测算暂时失败。"
            + (f"原因：{error}\n" if error else "")
            + "请确认已录入年度利润、以前年度亏损台账或已归档 2025 年度申报表；也可以直接说"
            "「2026 年利润 77836.62，以前年度亏损 379574.78，要交多少企业所得税」。"
        )

    if intent == "query_data":
        if result and result.get("ok"):
            return str(result.get("display") or "")
        error = str((result or {}).get("error") or "")
        return (
            "没有查到对应的经营数据。"
            + (f"原因：{error}\n" if error else "")
            + "请提供公司简称（如 霖尚、云睿）和期间（本年/本季度/本月）；"
            "系统内现有公司可在侧边栏「当前公司」查看。"
        )

    if intent == "calc_vat":
        if result and result.get("ok"):
            return _vat_reply(result["data"])
        period = arguments.get("period") or engine.current_quarter()
        ledger_result = _get_ledger_vat(period)
        if ledger_result:
            return _vat_reply(ledger_result, from_ledger=True)
        if result and result.get("error"):
            if "缺少必填参数" in result["error"]:
                return (
                    "我可以直接用确定性算税引擎帮你算，请补充本季度含税销售额，"
                    "例如：「这个季度开了 8 万普票，增值税怎么算」。\n"
                    "如果你已经把收入记入台账，也可以说「这个季度增值税要交多少」，我会自动从台账取数。"
                )
            return f"增值税测算暂时失败：{result['error']}"
        return (
            f"台账中 {engine.period_label(period)} 暂无收入记录（可零申报）；"
            "如已发生收入，请先记账或直接告诉我季度含税销售额。"
        )

    if intent in ("calc_corp_tax", "calc_cit_prepay", "calc_rd", "calc_stamp_tax"):
        if result and result.get("ok"):
            return result["display"]
        if result and result.get("error"):
            return f"计算失败：{result['error']}"
        return "请提供计算的期间或金额信息，我会调用确定性算税引擎计算。"

    if intent == "payroll_correction":
        if result and result.get("ok"):
            return result["display"]
        if result and result.get("error"):
            return f"离职纠错扫描失败：{result['error']}"
        return (
            "这个问题可以这样处理：\n"
            "1. **先停申报**：扣缴端「人员信息采集」把员工状态改为「离职」并填写离职日期；\n"
            "2. **再更正**：综合所得申报 → 正常工资薪金 → 选择误申报月份 → 更正申报 → 删除该员工或收入改 0，"
            "并按月份顺序逐月更正；\n"
            "3. **联动处理**：多缴申请退（抵）税，少缴补税；企业所得税做纳税调增；社保减员退费；账务红冲；\n"
            "4. **留痕**：保存员工申诉撤销截图、更正记录、退税/补税凭证与情况说明。\n\n"
            "⚠️ 员工撤销个税 APP 申诉 ≠ 申报已更正，错误数据仍必须更正。"
            "你可以告诉我员工姓名，我会扫描公司数据并生成更正测算。"
        )

    if intent == "iit":
        if result and result.get("ok"):
            return _iit_reply(result["data"])
        if result and result.get("error"):
            if "缺少必填参数" in result["error"]:
                return (
                    "个税（工资薪金累计预扣法）需要两个关键数据：\n"
                    "1. **本年累计工资薪金收入**（元），例如「月薪 1.5 万」；\n"
                    "2. **本年已实际申报月份数**（0—12），例如「今年已申报 11 个月」。\n"
                    "也可以把五险一金、专项附加扣除、已预扣税额一起告诉我，例如：\n"
                    "「月薪 1.5 万，五险一金每月 3000，专项附加扣除每月 2000，今年已申报 11 个月，个税怎么算」。\n\n"
                    "⚠️ 2026 年扣缴端升级后，5,000 元/月减除费用按**实际申报月份**累计："
                    "未申报的月份额度作废、不再补发；即使当月未发工资，也建议做零申报（收入填 0）以保留额度。"
                )
            return f"个税计算失败：{result['error']}"
        return (
            "请告诉我本年累计工资收入与已实际申报月份数，我会用累计预扣法计算本期应预扣个税；"
            "例如：「月薪 1.5 万，今年已申报 11 个月，个税怎么算」。"
        )

    if intent == "cit_settlement":
        if result and result.get("ok"):
            return _cit_settlement_reply(result["data"])
        if result and result.get("error"):
            if "请至少提供" in result["error"] or "缺少必填参数" in result["error"]:
                return (
                    "企业所得税年度汇算清缴需要以下数据（有多少给多少，我会先测算）：\n"
                    "1. 年度不含税营业收入、成本费用（或直接给会计利润总额）；\n"
                    "2. 工资薪金总额、业务招待费 / 广告费 / 职工福利费 / 职工教育经费 / 工会经费实际发生额；\n"
                    "3. 研发费用加计扣除额、以前年度亏损、本年度已预缴所得税、从业人数与资产总额（小微判定）。\n"
                    "例如：「2026 年度汇算清缴，收入 100 万，成本 60 万，工资 20 万，业务招待费 3 万，广告费 20 万，已预缴 2 万」。\n\n"
                    "📌 年度汇算口径：会计利润 → 纳税调增/调减 → 弥补以前年度亏损（一般 5 年）→ "
                    "应纳税所得额 → 小型微利企业 5% / 法定 25% → 应补（退）税额。\n"
                    "📌 申报期限：次年 **5 月 31 日**前完成年度汇算清缴（多退少补）。\n"
                    "📌 资料准备：年度财务报表、账簿凭证与发票、工资表与社保、研发辅助账、"
                    "纳税调整明细及依据、以前年度亏损台账、季度预缴申报表与完税凭证。"
                )
            return f"汇算清缴测算失败：{result['error']}"
        return (
            "请提供年度收入、成本费用（或会计利润）等数据，我会按年度汇算口径测算应纳税所得额、"
            "应纳所得税额与应补（退）税额；例如：「2026 年度汇算清缴，收入 100 万，成本 60 万」。"
        )

    if intent in ("income", "expense"):
        if result and result.get("ok"):
            return result["display"]
        if result and result.get("error"):
            if "缺少必填参数" in result["error"]:
                return ("请告诉我具体金额和用途，例如：" if intent == "income" else "请告诉我费用金额和用途，例如：") + (
                    "「今天收到云图科技 5000 元技术服务费，开了普票」"
                    if intent == "income"
                    else "「今天买了办公用品花了 500 元」"
                )
            return f"记账失败：{result['error']}"
        return _income_amount_hint()

    if intent == "policy":
        query = str(arguments.get("query") or text).strip()
        try:
            from knowledge.retriever import answer as policy_answer

            answer = policy_answer(query)
            reply = answer.get("answer") or ""
            if reply:
                return reply
        except Exception:  # noqa: BLE001 - 知识库异常时退回工具检索结果
            pass
        if result and result.get("ok"):
            return result["display"]
        if result and result.get("error"):
            return f"政策检索失败：{result['error']}"
        return "政策知识库暂时不可用，请稍后重试或咨询主管税务机关。"

    if intent == "filing_check":
        if result and result.get("ok"):
            return result["display"]
        if result and result.get("error"):
            return (
                "申报核对需要申报表截图（本地 OCR 识别）或栏次文本。当前暂时无法完成自动核对："
                f"{result['error']}\n"
                "你也可以把申报表栏次粘贴成「第10栏 101980.20」这样的文本发给我。"
            )
        return "请上传申报表截图，或粘贴「栏次 金额」文本，我来逐栏核对。"

    if intent == "calendar":
        if result and result.get("ok"):
            display = result["display"]
            if "近期没有" not in display:
                return display
        try:
            return engine.reminder_text()
        except Exception:  # noqa: BLE001
            return "近期申报提醒：每季度终了后 15 日内申报增值税及附加、企业所得税预缴；"
            "个税按月于次月 15 日内申报；年度汇算清缴于次年 5 月 31 日前完成。零申报也需按期提交。"

    if intent == "red_bill":
        amounts = (route.get("arguments") or {}).get("amounts") or []
        lines = [
            "“红利账单”反映的是你享受的税费减免合计，通常由以下几部分构成：",
            "",
            "1. **增值税免税**：季度不含税销售额不超过 30 万元的部分免征增值税"
            "（按 1% 口径约等于免税销售额 × 1%）；",
            "2. **3% 减按 1%**：开具专票或超过免税标准的部分，按 1% 而非 3% 缴纳，少缴的 2% 即为减征额；",
            "3. **六税两费减半**：城建税、教育费附加、地方教育附加、印花税等减半；",
            "4. **企业所得税小微优惠**：符合小型微利企业条件的，实际税负 5%（减免应纳税所得额的 20%）。",
            "",
        ]
        try:
            from knowledge.retriever import answer as policy_answer

            kb = policy_answer("红利账单 减免税额构成 小规模纳税人")
            if kb.get("answer"):
                lines.append("📚 知识库参考：")
                lines.append(kb["answer"].split("\n\n" + DISCLAIMER)[0][:800])
        except Exception:  # noqa: BLE001
            pass
        if amounts:
            try:
                sample = engine.calc_vat(amounts[0], 0.0, engine.current_quarter())
                lines.extend(
                    [
                        "",
                        f"以你提到的 ¥{yuan(amounts[0])} 为例（假设为该季度含税销售额、全部普票）：",
                        f"- 不含税销售额 ¥{yuan(sample['total_exclusive'])}，"
                        f"免征增值税 ¥{yuan(sample['vat_exempt'])}；",
                        f"- 若为专票或超过免税标准，则应缴增值税 ¥{yuan(sample['vat_payable'])}，"
                        f"减征额 ¥{yuan(sample['vat_reduction'])}。",
                    ]
                )
            except Exception:  # noqa: BLE001
                pass
        lines.append("")
        lines.append("如果你想精确核对某笔红利账单，可以告诉我所属季度和销售额，我用引擎逐项拆解。")
        return "\n".join(lines)

    if intent == "journal":
        lines = [
            "我按业务类型给你标准分录模板（金额按含税价 ÷ 1.01 换算）：",
            "",
            "**1. 收到服务费（开普票）**",
            "借：银行存款（含税金额）",
            "贷：主营业务收入（不含税金额）",
            "贷：应交税费—应交增值税（含税 − 不含税）",
            "",
            "**2. 支付办公费 / 房租（小规模进项不可抵扣）**",
            "借：管理费用—办公费 / 房租",
            "贷：银行存款",
            "",
            "**3. 计提工资**",
            "借：管理费用—工资",
            "贷：应付职工薪酬",
            "",
            "**4. 季度末免征增值税结转**",
            "借：应交税费—应交增值税",
            "贷：其他收益（或营业外收入）",
            "",
        ]
        amounts = (route.get("arguments") or {}).get("amounts") or []
        if amounts:
            try:
                from ledger.models import derive_exclusive

                inclusive = amounts[0]
                exclusive, vat = derive_exclusive(inclusive)
                lines.extend(
                    [
                        f"以你提到的 ¥{yuan(inclusive)} 为例：",
                        f"借：银行存款 ¥{yuan(inclusive)}",
                        f"贷：主营业务收入 ¥{yuan(exclusive)}",
                        f"贷：应交税费—应交增值税 ¥{yuan(vat)}",
                    ]
                )
            except Exception:  # noqa: BLE001
                pass
        return "\n".join(lines)

    # chat / 兜底
    return (
        f"你好，我是「税小智」，{config.COMPANY.get('short_name', '某科技')}的税务与记账助手。我可以帮你：\n"
        "1. 🧮 算税：增值税、企业所得税、研发加计扣除、印花税（确定性引擎计算）；\n"
        "2. 📒 记账：自然语言记收入 / 费用，自动生成分录；\n"
        "3. 📋 申报：生成申报表草稿、核对申报表（支持截图 OCR）；\n"
        "4. 📅 提醒：申报日历与截止日；\n"
        "5. 📚 政策：小规模纳税人、小微优惠、研发加计等政策检索（带文号与生效日期）。\n\n"
        "你可以直接说：「这个季度开了 8 万普票，增值税怎么算？」或「今天收到云图科技 5000 块」。\n\n"
        + OFFLINE_HINT
    )


def local_reply(text: str) -> dict[str, Any]:
    """无 API Key 时的确定性回复（基于规则 + 工具 + 知识库）。

    返回
    ----
    ``{"reply", "intent", "tool_calls": [{"name", "arguments", "result"}], "used_llm": False,
       "error", "disclaimer"}``
    """
    user_text = str(text or "").strip()
    route = intent_router.route(user_text)
    intent = route.get("intent") or "chat"
    tool_name = route.get("tool")
    arguments = dict(route.get("arguments") or {})
    tool_calls: list[dict[str, Any]] = []
    result: dict[str, Any] | None = None

    if tool_name:
        result = tools.call_tool(tool_name, arguments)
        tool_calls.append({"name": tool_name, "arguments": arguments, "result": result})

    reply = _compose_local(intent, user_text, route, result)
    return {
        "reply": _ensure_disclaimer(reply),
        "intent": intent,
        "intent_label": intent_router.INTENTS.get(intent, intent),
        "tool_calls": tool_calls,
        "used_llm": False,
        "error": None,
        "disclaimer": DISCLAIMER,
        "reply_hint": route.get("reply_hint", ""),
    }


# =============================================================================
# LLM 对话循环
# =============================================================================
def _sanitize_history(history: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """只保留最近若干轮 user / assistant 文本消息（防止注入非法角色与超长历史）。"""
    cleaned: list[dict[str, str]] = []
    for message in (history or [])[-10:]:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        content = message.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str) or not content.strip():
            continue
        cleaned.append({"role": role, "content": content[:4000]})
    return cleaned


def _tool_message(result: dict[str, Any]) -> str:
    """把工具结果压缩为回灌给模型的消息内容（保留 display 与标量数据）。"""
    data = result.get("data")
    brief: dict[str, Any] = {"ok": result.get("ok"), "display": result.get("display") or ""}
    if result.get("error"):
        brief["error"] = result["error"]
    if isinstance(data, dict):
        scalars = {
            key: value
            for key, value in data.items()
            if isinstance(value, (int, float, str, bool)) and key != "raw"
        }
        if scalars:
            brief["data"] = scalars
    text = json.dumps(brief, ensure_ascii=False, default=str)
    if len(text) > _MAX_TOOL_CONTENT:
        text = text[:_MAX_TOOL_CONTENT] + "…（内容过长已截断）"
    return text


def _build_messages(
    history: list[dict[str, Any]] | None,
    user_text: str,
    *,
    extra_context: str = "",
) -> list[dict[str, Any]]:
    company = config.get_company()
    if not config.is_ai_context_consent():
        company = {**company, "name": "某企业（已脱敏）", "tax_authority": "已脱敏", "industry": "已脱敏"}
    system = build_system_prompt(company=company) + "\n\n" + build_context()
    if extra_context:
        system += "\n\n" + extra_context
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    messages.extend(_sanitize_history(history))
    messages.append({"role": "user", "content": user_text})
    return messages


def run_turn(
    user_text: str,
    history: list[dict[str, Any]] | None = None,
    *,
    api_key: str | None = None,
    model: str | None = None,
    allow_tools: bool = True,
    max_rounds: int = 4,
) -> dict[str, Any]:
    """执行一轮 Agent 对话。

    参数
    ----
    user_text : 用户输入
    history   : 历史消息（``[{"role": "user"|"assistant", "content": str}]``）
    api_key   : 覆盖 API Key（默认读设置页 / 环境变量）
    model     : 覆盖模型名（默认 deepseek-chat）
    allow_tools : 是否允许 function calling（默认 True）
    max_rounds  : 工具循环最大轮数（默认 4）

    返回
    ----
    ``{"reply", "intent", "tool_calls", "used_llm", "error", "disclaimer", "model"?}``
    """
    text = str(user_text or "").strip()
    if not text:
        fallback = local_reply("")
        fallback["reply"] = "请输入你的问题，例如：「这个季度开了 8 万普票，增值税怎么算？」\n\n" + DISCLAIMER
        fallback["error"] = "用户输入为空"
        return fallback

    intent_info = intent_router.detect_intent(text)

    # 经营数据查询 / 亏损弥补后企业所得税测算：本地确定性返回，不依赖外部模型，
    # 避免模型输出 DSML 工具调用原文或选错工具。
    if intent_info["intent"] in ("query_data", "calc_cit_loss"):
        local = local_reply(text)
        local["intent"] = intent_info["intent"]
        local["used_llm"] = False
        local["error"] = None
        return local

    client: DeepSeekClient = get_client(api_key=api_key, model=model)

    # ---- 无 Key：直接本地确定性回复 --------------------------------------
    if not client.configured:
        result = local_reply(text)
        result["intent"] = intent_info["intent"]
        result["error"] = "未配置 DeepSeek API Key，已使用本地规则模式回答（算税、台账、政策检索不受影响）。"
        return result

    # ---- 隐私门禁：未授权 AI 数据共享时，即使有 Key 也不发送财务数据 ----
    if not config.is_ai_context_consent():
        result = local_reply(text)
        result["intent"] = intent_info["intent"]
        result["used_llm"] = False
        result["error"] = (
            "未开启「允许 AI 发送企业名称/金额摘要」授权，已使用本地规则模式；"
            "请到设置页开启并阅读说明后再使用 DeepSeek 对话。"
        )
        return result

    messages = _build_messages(history, text)
    tool_calls_record: list[dict[str, Any]] = []
    try:
        final_content = ""
        rounds = max(1, int(max_rounds))
        for _ in range(rounds):
            response = client.chat(messages, tools=tools.tool_specs() if allow_tools else None)
            content = (response.get("content") or "").strip()
            calls = response.get("tool_calls") or []
            if not calls:
                final_content = content
                break
            assistant_tool_calls = []
            for index, call in enumerate(calls):
                assistant_tool_calls.append(
                    {
                        "id": call.get("id") or f"call_{index + 1}",
                        "type": "function",
                        "function": {
                            "name": call.get("name") or "",
                            "arguments": json.dumps(call.get("arguments") or {}, ensure_ascii=False),
                        },
                    }
                )
            messages.append({"role": "assistant", "content": content, "tool_calls": assistant_tool_calls})
            for index, call in enumerate(calls):
                name = str(call.get("name") or "")
                arguments = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
                result = tools.call_tool(name, arguments)
                tool_calls_record.append({"name": name, "arguments": arguments, "result": result})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": assistant_tool_calls[index]["id"],
                        "content": _tool_message(result),
                    }
                )
        if not final_content and tool_calls_record:
            # 工具轮数用尽仍未给出文本：再要一次纯文本总结
            response = client.chat(
                messages
                + [{"role": "user", "content": "请基于以上工具结果，用中文简要总结结论与关键数字（保留 2 位小数）。"}],
                temperature=0.3,
            )
            final_content = (response.get("content") or "").strip()

        if not final_content:
            fallback = local_reply(text)
            fallback["error"] = "DeepSeek 未返回有效文本，已切换本地规则模式回答。"
            fallback["intent"] = intent_info["intent"]
            return fallback

        if intent_info["intent"] != "chat" :
            # 规则识别到的意图仅用于记录；以模型实际行为为准
            pass
        return {
            "reply": _ensure_disclaimer(final_content),
            "intent": intent_info["intent"],
            "tool_calls": tool_calls_record,
            "used_llm": True,
            "error": None,
            "disclaimer": DISCLAIMER,
            "model": client.model,
        }
    except DeepSeekError as exc:
        fallback = local_reply(text)
        fallback["intent"] = intent_info["intent"]
        fallback["used_llm"] = False
        fallback["error"] = f"DeepSeek 调用失败：{exc}（已切换本地规则模式回答）"
        return fallback
    except Exception as exc:  # noqa: BLE001 - 任何异常都降级，保证对话可用
        fallback = local_reply(text)
        fallback["intent"] = intent_info["intent"]
        fallback["used_llm"] = False
        fallback["error"] = f"AI 助手异常：{exc}（已切换本地规则模式回答）"
        return fallback


#: 本地优先的只读/测算意图：有本地确定性答案时直接返回，不调用 DeepSeek
LOCAL_FIRST_INTENTS = {
    "calc_vat", "calc_corp_tax", "calc_cit_prepay", "cit_settlement", "calc_rd",
    "calc_stamp_tax", "iit", "payroll_correction", "filing_check", "calendar", "journal",
    "income", "expense", "query_data", "calc_cit_loss",
}

#: 写台账指令：必须每次执行，绝不能用旧缓存“回答”，否则会漏记/错记
WRITE_INTENTS = {"income", "expense"}

#: 确定性经营数据查询：每次重新取数，不允许用旧缓存（公司数据会变化）
NO_CACHE_INTENTS = {"query_data", "calc_cit_loss"}


def run_turn_stream(
    user_text: str,
    history: list[dict[str, Any]] | None = None,
    *,
    api_key: str | None = None,
    model: str | None = None,
    allow_tools: bool = True,
) -> Iterator[dict[str, Any]]:
    """流式执行一轮对话（本地优先 + SSE + 问答缓存）。

    yield 事件：
    * ``{"type": "meta", "source": "cache|local|llm", "intent": ..., "qa_id": ...}``
    * ``{"type": "text", "text": "增量文本"}``
    * ``{"type": "done", "reply": 完整回答, "qa_id": ..., "source": ..., "intent": ..., "tool_calls": [...]}``
    """
    text = str(user_text or "").strip()
    if not text:
        yield {"type": "meta", "source": "local", "intent": "chat"}
        yield {"type": "text", "text": "请输入你的问题，例如：「这个季度开了 8 万普票，增值税怎么算？」\n\n" + DISCLAIMER}
        yield {"type": "done", "reply": "请输入问题", "source": "local", "intent": "chat", "qa_id": "", "tool_calls": []}
        return

    from ledger import qa as qa_store

    route = intent_router.route(text)
    intent = str(route.get("intent") or "chat")
    tool_name = route.get("tool")
    arguments = dict(route.get("arguments") or {})

    # ① 本地缓存（写台账/经营数据查询不允许命中缓存；含 DSML/<details> 的坏答案也不复用）
    try:
        cached = None if intent in (WRITE_INTENTS | NO_CACHE_INTENTS) else qa_store.find_cached(text)
    except Exception:  # noqa: BLE001 - 问答缓存不可用时不影响回答
        cached = None
    if cached:
        cached_answer = str(cached.get("answer") or "")
        if "DSML" in cached_answer or "<details" in cached_answer:
            cached = None
    if cached:
        try:
            qa_store.record_hit(str(cached.get("id")))
        except Exception:  # noqa: BLE001
            pass
        reply = str(cached.get("answer") or "").strip()
        yield {"type": "meta", "source": "cache", "intent": intent, "qa_id": str(cached.get("id"))}
        yield {"type": "text", "text": reply}
        yield {
            "type": "done", "reply": reply, "source": "cache", "intent": intent,
            "qa_id": str(cached.get("id")), "tool_calls": [],
        }
        return

    # ①' 已审核问答知识库：高置信直接本地回答；中置信注入 LLM 上下文
    kb_context = ""
    try:
        from ledger import qa_knowledge

        kb_hits = qa_knowledge.search(text)
        best = kb_hits[0] if kb_hits else None
        if best and float(best.get("score") or 0) >= qa_knowledge.HIGH_CONFIDENCE:
            qa_knowledge.record_hit(str(best.get("id")))
            reply = _ensure_disclaimer(str(best.get("answer") or ""))
            qa_record = None
            try:
                qa_record = qa_store.log_qa(
                    text, reply, intent=intent, source="knowledge",
                    tool_calls=[{"name": "qa_knowledge", "id": str(best.get("id"))}],
                )
            except Exception:  # noqa: BLE001
                pass
            qa_id = str((qa_record or {}).get("id") or "")
            yield {"type": "meta", "source": "knowledge", "intent": intent, "qa_id": qa_id}
            yield {"type": "text", "text": reply}
            yield {"type": "done", "reply": reply, "source": "knowledge", "intent": intent, "qa_id": qa_id,
                   "tool_calls": [{"name": "qa_knowledge", "id": str(best.get("id"))}]}
            return
        kb_context = qa_knowledge.format_context(kb_hits)
    except Exception:  # noqa: BLE001 - 知识库不可用不影响回答
        kb_context = ""

    tool_calls_record: list[dict[str, Any]] = []
    # ② 本地优先：确定性工具/规则能答的直接本地回答
    if tool_name and intent in LOCAL_FIRST_INTENTS:
        result = tools.call_tool(str(tool_name), arguments)
        tool_calls_record.append({"name": tool_name, "arguments": arguments, "result": {"ok": result.get("ok")}})
        if result.get("ok"):
            reply = _ensure_disclaimer(_compose_local(intent, text, route, result))
            qa_record = None
            try:
                qa_record = qa_store.log_qa(
                    text, reply, intent=intent, source="local", tool_calls=tool_calls_record
                )
            except Exception:  # noqa: BLE001
                pass
            qa_id = str((qa_record or {}).get("id") or "")
            yield {"type": "meta", "source": "local", "intent": intent, "qa_id": qa_id}
            yield {"type": "text", "text": reply}
            yield {"type": "done", "reply": reply, "source": "local", "intent": intent, "qa_id": qa_id,
                   "tool_calls": tool_calls_record}
            return

    # ③ 无 Key：本地规则回答
    client: DeepSeekClient = get_client(api_key=api_key, model=model)
    if not client.configured:
        fallback = local_reply(text)
        reply = _ensure_disclaimer(str(fallback.get("reply") or ""))
        qa_record = None
        try:
            qa_record = qa_store.log_qa(
                text, reply, intent=intent, source="local", tool_calls=fallback.get("tool_calls") or []
            )
        except Exception:  # noqa: BLE001
            pass
        qa_id = str((qa_record or {}).get("id") or "")
        yield {"type": "meta", "source": "local", "intent": intent, "qa_id": qa_id}
        yield {"type": "text", "text": reply}
        yield {"type": "done", "reply": reply, "source": "local", "intent": intent, "qa_id": qa_id,
               "tool_calls": fallback.get("tool_calls") or []}
        return

    # ④ LLM：使用与主助手相同的非流式工具循环（原生 tool_calls 与 DSML 文本调用都能解析执行），
    # 再把最终回复一次性整体输出。这样全局悬浮助手不会漏出 DSML 工具标记，也不会漏掉工具结果。
    result = run_turn(text, history, api_key=api_key, model=model, allow_tools=allow_tools)
    reply = _ensure_disclaimer(str(result.get("reply") or ""))
    if not reply.strip():
        reply = "（未能生成回复，请换个问法，或到设置页检查 API Key）\n\n" + DISCLAIMER
    source = "llm" if result.get("used_llm") else "local"
    tool_calls_record = list(result.get("tool_calls") or [])
    error_text = str(result.get("error") or "")
    qa_record = None
    try:
        qa_record = qa_store.log_qa(
            text,
            reply,
            intent=str(result.get("intent") or intent),
            source=source,
            model=str(result.get("model") or client.model) if source == "llm" else "",
            tool_calls=tool_calls_record,
        )
    except Exception:  # noqa: BLE001
        pass
    qa_id = str((qa_record or {}).get("id") or "")
    meta_event: dict[str, Any] = {"type": "meta", "source": source, "intent": intent, "qa_id": qa_id}
    if source == "llm":
        meta_event["model"] = str(result.get("model") or client.model)
    yield meta_event
    yield {"type": "text", "text": reply}
    yield {
        "type": "done",
        "reply": reply,
        "source": source,
        "intent": intent,
        "qa_id": qa_id,
        "tool_calls": tool_calls_record,
        "error": error_text,
    }


#: 兼容别名（CONTRACTS 4.5）
def run_agent(
    user_text: str,
    history: list[dict[str, Any]] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """``run_turn`` 的兼容别名。"""
    return run_turn(user_text, history, **kwargs)
