"""增值税销售额取数：销项发票 + 未开票收入，并与收入台账对账（v1.65）。

为什么不能只用收入台账：
* 收入台账的日期是「收款日期」，而增值税纳税义务时间通常与开票/收款/合同约定相关；
* 发票已经开具但尚未收款/尚未入账的，纳税义务可能已经发生；
* 所以增值税申报优先用销项发票（按开票日期归属），未开票收入按收入台账日期归属，
  同时输出与收入台账的差异，交给用户/会计确认。
"""

from __future__ import annotations

from typing import Any

from engine.money import round2
from engine.tax_calendar import period_range
from ledger import income_ledger, store

_SALES_DIRECTION = "销项"
_IGNORED = "已忽略"


def _is_special(invoice_type: Any) -> bool:
    return "专" in str(invoice_type or "")


def _is_standard3(row: dict[str, Any]) -> bool:
    """3% 专票（放弃 1% 减税）或 3% 普票：票面税额/不含税 ≈ 3%。"""
    try:
        exclusive = float(row.get("amount_exclusive", row.get("exclusive_amount", 0)) or 0)
        tax = float(row.get("tax_amount", row.get("vat_amount", 0)) or 0)
    except (TypeError, ValueError):
        return False
    if abs(exclusive) < 0.005:
        return False
    return abs(abs(tax / exclusive) - 0.03) <= 0.003


def _split_exclusive(total_inclusive: float, special_inclusive: float, standard3_inclusive: float) -> tuple[float, float]:
    """按 3% 专票/1% 其他拆分不含税金额，供展示与对账。"""
    std3 = min(max(round2(standard3_inclusive), 0.0), max(round2(total_inclusive), 0.0))
    total_excl = round2(max(total_inclusive - std3, 0.0) / 1.01 + std3 / 1.03)
    std3_special = min(std3, max(special_inclusive, 0.0))
    special_excl = round2(max(special_inclusive - std3_special, 0.0) / 1.01 + std3_special / 1.03)
    return total_excl, special_excl


def _empty_bucket() -> dict[str, Any]:
    return {"inclusive": 0.0, "exclusive": 0.0, "count": 0}


def _exclusive(inclusive: float) -> float:
    # 本系统面向小规模 1% 征收率；5% 等特殊项目不在当前申报表支持范围。
    return round2(float(inclusive or 0) / 1.01)


def _invoice_no(row: dict[str, Any]) -> str:
    return str(row.get("invoice_no") or "").strip()


def collect_sales_totals(period: str) -> dict[str, Any]:
    """按发票日期归属销项发票，并合并未开票收入。

    返回结构与 ``income_ledger.period_totals`` 兼容，另带 ``source``、``warnings``、
    ``reconciliation``。当发票池完全没有销项发票时回退收入台账，并明确标注估算。
    """
    start_d, end_d = period_range(str(period))
    start, end = start_d.isoformat(), end_d.isoformat()
    all_sales = [
        row for row in store.table("invoices").read() if str(row.get("direction") or "") == _SALES_DIRECTION
    ]

    if not all_sales:
        data = dict(income_ledger.period_totals(period))
        try:
            ledger_rows = income_ledger.list_income(start=start, end=end)
            std3_ledger = round2(sum(float(r.get("inclusive_amount") or 0) for r in ledger_rows if _is_standard3(r)))
        except Exception:  # noqa: BLE001
            std3_ledger = 0.0
        data["standard3_inclusive"] = min(max(std3_ledger, 0.0), max(float(data.get("total_inclusive") or 0), 0.0))
        data["standard3_exclusive"] = round2(data["standard3_inclusive"] / 1.03)
        data["total_exclusive"], data["special_exclusive"] = _split_exclusive(
            float(data.get("total_inclusive") or 0), float(data.get("special_inclusive") or 0), data["standard3_inclusive"]
        )
        data["ordinary_exclusive"] = round2(data["total_exclusive"] - data["special_exclusive"])
        data["source"] = "ledger"
        data["special_agent_inclusive"] = 0.0
        data["special_agent_exclusive"] = 0.0
        data["warnings"] = [
            "未导入销项发票：当前增值税按收入台账估算，且无法区分自开/税务机关代开专票（第2栏按0填列）。若已开票或有跨期收款，请先导入发票并核对纳税义务时间。"
        ]
        data["reconciliation"] = {
            "source": "ledger",
            "invoice_count": 0,
            "ignored_invoice_count": 0,
            "ledger_count": data.get("count", 0),
            "ledger_total_inclusive": data.get("total_inclusive", 0.0),
            "invoiced_total_inclusive": 0.0,
            "invoice_date_mismatch_count": 0,
            "ledger_missing_invoice_count": 0,
        }
        return data

    counted: dict[str, dict[str, Any]] = {}
    ignored: list[dict[str, Any]] = []
    other_period: list[dict[str, Any]] = []
    all_invoice_nos: set[str] = set()
    for row in all_sales:
        no = _invoice_no(row) or f"__NO__{row.get('id')}"
        all_invoice_nos.add(no)
        status = str(row.get("status") or "")
        date = str(row.get("invoice_date") or "")[:10]
        if status == _IGNORED or "作废" in status or "红冲" in status:
            if start <= date <= end:
                ignored.append(row)
            continue
        if not date:
            continue
        if start <= date <= end:
            if no in counted:
                continue  # 同号只计一次，避免重复
            counted[no] = row
        else:
            other_period.append(row)

    income_rows = income_ledger.list_income(start=start, end=end)
    ledger_matched: list[dict[str, Any]] = []
    ledger_other_period: list[dict[str, Any]] = []
    ledger_missing_invoice: list[dict[str, Any]] = []
    uninvoiced: list[dict[str, Any]] = []
    for row in income_rows:
        no = str(row.get("invoice_no") or "").strip()
        if not no:
            uninvoiced.append(row)
        elif no in counted:
            ledger_matched.append(row)
        elif no in all_invoice_nos:
            ledger_other_period.append(row)
        else:
            ledger_missing_invoice.append(row)

    buckets = {"专票": _empty_bucket(), "普票": _empty_bucket(), "未开票": _empty_bucket()}
    total_inclusive = 0.0
    special_inclusive = 0.0
    standard3_inclusive = 0.0
    count = 0

    def add(inclusive: float, kind: str) -> None:
        nonlocal total_inclusive, special_inclusive, count
        inclusive = round2(inclusive)
        total_inclusive = round2(total_inclusive + inclusive)
        if kind == "专票":
            special_inclusive = round2(special_inclusive + inclusive)
        bucket = buckets[kind]
        bucket["inclusive"] = round2(float(bucket["inclusive"]) + inclusive)
        bucket["exclusive"] = round2(float(bucket.get("exclusive") or 0) + _exclusive(inclusive))
        bucket["count"] = int(bucket["count"]) + 1
        count += 1

    invoice_total = 0.0
    invoice_special = 0.0
    special_agent_inclusive = 0.0
    for row in counted.values():
        inclusive = float(row.get("total_inclusive") or 0)
        kind = "专票" if _is_special(row.get("invoice_type")) else "普票"
        add(inclusive, kind)
        if _is_standard3(row):
            standard3_inclusive = round2(standard3_inclusive + inclusive)
        invoice_total = round2(invoice_total + inclusive)
        if kind == "专票":
            invoice_special = round2(invoice_special + inclusive)
            method = str(row.get("issue_method") or "")
            if "代开" in method:
                special_agent_inclusive = round2(special_agent_inclusive + inclusive)

    uninvoiced_total = 0.0
    for row in uninvoiced + ledger_missing_invoice:
        inclusive = float(row.get("inclusive_amount") or 0)
        kind = "专票" if str(row.get("invoice_type") or "") == "专票" else "未开票"
        # 收入台账中未匹配发票号的专票，按专票计入（并提示核对）
        add(inclusive, kind)
        if _is_standard3(row):
            standard3_inclusive = round2(standard3_inclusive + inclusive)
        uninvoiced_total = round2(uninvoiced_total + inclusive)

    ordinary_inclusive = round2(total_inclusive - special_inclusive)
    standard3_inclusive = min(max(round2(standard3_inclusive), 0.0), max(total_inclusive, 0.0), max(special_inclusive, 0.0))
    total_exclusive, special_exclusive = _split_exclusive(total_inclusive, special_inclusive, standard3_inclusive)
    ordinary_exclusive = round2(total_exclusive - special_exclusive)

    warnings: list[str] = []
    if not counted and not uninvoiced:
        warnings.append("本期没有销项发票和未开票收入，将生成零申报；请确认是否真的没有应税销售。")
    if standard3_inclusive > 0:
        warnings.append(
            f"本期含 3% 专票（放弃 1% 减税）含税 {standard3_inclusive:.2f} 元；该部分按 3% 计算增值税，不适用 1% 减征。"
        )
    ledger_matched_total = round2(sum(float(r.get("inclusive_amount") or 0) for r in ledger_matched))
    if ledger_matched and abs(ledger_matched_total - invoice_total) > 0.01:
        warnings.append(
            f"收入台账与发票金额存在差异：发票含税 {invoice_total:.2f} 元，对应台账含税 {ledger_matched_total:.2f} 元；请核对。"
        )
    if ledger_other_period:
        warnings.append(
            f"有 {len(ledger_other_period)} 笔收入台账的发票号对应发票不在本期：已按发票开票日期归属，避免重复/跨期，请确认。"
        )
    if ledger_missing_invoice:
        warnings.append(
            f"有 {len(ledger_missing_invoice)} 笔收入台账填了发票号，但发票池未找到：已按收入台账日期暂计入，请导入发票核对。"
        )
    if uninvoiced:
        warnings.append(
            f"有 {len(uninvoiced)} 笔未开票收入，按收入台账日期归属；请确认纳税义务发生时间。"
        )
    if ignored:
        warnings.append(
            f"本期有 {len(ignored)} 张销项发票状态为已忽略/作废/红冲，未计入增值税销售额；请确认是否应计入。"
        )
    missing_invoice_rows = [
        row for row in counted.values()
        if _invoice_no(row) and not any(str(ir.get("invoice_no") or "").strip() == _invoice_no(row) for ir in income_rows)
    ]
    if missing_invoice_rows:
        warnings.append(
            f"有 {len(missing_invoice_rows)} 张销项发票已开具但收入台账未找到对应收入：已计入增值税销售额，请确认账务收入是否入账。"
        )

    return {
        "period": str(period),
        "start": start,
        "end": end,
        "total_inclusive": total_inclusive,
        "special_inclusive": special_inclusive,
        "ordinary_inclusive": ordinary_inclusive,
        "standard3_inclusive": standard3_inclusive,
        "standard3_exclusive": round2(standard3_inclusive / 1.03),
        "total_exclusive": total_exclusive,
        "special_exclusive": special_exclusive,
        "ordinary_exclusive": ordinary_exclusive,
        "count": count,
        "by_invoice_type": buckets,
        "special_agent_inclusive": special_agent_inclusive,
        "special_agent_exclusive": _exclusive(special_agent_inclusive),
        "source": "invoices+ledger",
        "warnings": warnings,
        "reconciliation": {
            "source": "invoices+ledger",
            "invoice_count": len(counted),
            "invoice_total_inclusive": invoice_total,
            "invoice_special_inclusive": invoice_special,
            "special_agent_inclusive": special_agent_inclusive,
            "ledger_count": len(income_rows),
            "ledger_matched_count": len(ledger_matched),
            "ledger_other_period_count": len(ledger_other_period),
            "ledger_missing_invoice_count": len(ledger_missing_invoice),
            "uninvoiced_count": len(uninvoiced),
            "uninvoiced_total_inclusive": uninvoiced_total,
            "ignored_invoice_count": len(ignored),
            "invoice_not_in_ledger_count": len(missing_invoice_rows),
            "invoice_total_in_ledger_matched": round2(sum(float(r.get("inclusive_amount") or 0) for r in ledger_matched)),
        },
    }


__all__ = ["collect_sales_totals"]
