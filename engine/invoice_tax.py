"""开票算税：按本期已开票 + 本次拟开票，估算增值税及附加（v1.58）。

仅面向小规模纳税人；税额由 :func:`engine.calc_vat` 确定性计算。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from engine.money import round2
from engine.vat import calc_vat
from engine.tax_calendar import period_range
from ledger import store


def _range(period: str) -> tuple[str, str]:
    start, end = period_range(period)
    return start.isoformat(), end.isoformat()


def _is_special(row: dict[str, Any]) -> bool:
    return "专" in str(row.get("invoice_type") or "")


def _is_standard3(row: dict[str, Any]) -> bool:
    """是否按 3% 开票（3% 专票 = 放弃 1% 减税；3% 普票同理按票面税额）。"""
    try:
        exclusive = float(row.get("amount_exclusive") or 0)
        tax = float(row.get("tax_amount") or 0)
    except (TypeError, ValueError):
        return False
    if abs(exclusive) < 0.005:
        return False
    return abs(abs(tax / exclusive) - 0.03) <= 0.003


def invoice_totals(period: str) -> dict[str, Any]:
    """汇总某期间销项发票（含税），区分专票/普票。"""
    start, end = _range(period)
    rows = [
        row for row in store.table("invoices").read()
        if str(row.get("direction") or "") == "销项" and start <= str(row.get("invoice_date") or "") <= end
    ]
    total = round2(sum(float(row.get("total_inclusive") or 0) for row in rows))
    special = round2(sum(float(row.get("total_inclusive") or 0) for row in rows if _is_special(row)))
    standard3 = round2(sum(float(row.get("total_inclusive") or 0) for row in rows if _is_standard3(row)))
    return {
        "period": period,
        "start": start,
        "end": end,
        "count": len(rows),
        "total_inclusive": total,
        "special_inclusive": special,
        "ordinary_inclusive": round2(total - special),
        "standard3_inclusive": standard3,
    }


def _policy_period(period: str) -> str:
    text = str(period or "").strip().upper()
    if "Q" in text:
        return text
    if len(text) == 7 and text[4] == "-":
        return f"{text[:4]}Q{(int(text[5:7]) - 1) // 3 + 1}"
    return f"{date.today().year}Q{(date.today().month - 1) // 3 + 1}"


def calculate_impact(
    *,
    existing_total: float,
    existing_special: float,
    new_amount: float,
    new_is_special: bool,
    rate: float = 0.01,
    scope: str = "quarter",
    period: str = "",
    existing_standard3: float = 0.0,
) -> dict[str, Any]:
    """计算开票后的本期累计税额与本次新增税额。

    ``scope=quarter`` 免税额度 30 万；``scope=month`` 免税额度 10 万。
    """
    existing_total = max(0.0, round2(existing_total))
    existing_special = min(max(0.0, round2(existing_special)), existing_total)
    existing_standard3 = min(max(0.0, round2(existing_standard3)), existing_total)
    new_amount = max(0.0, round2(new_amount))
    new_special = existing_special + (new_amount if new_is_special else 0.0)
    new_total = round2(existing_total + new_amount)
    limit = 100_000.0 if scope == "month" else 300_000.0
    policy_period = _policy_period(period)
    # 选择 3% 征收率开具的本次发票视为放弃 1% 减税，按 3% 计征。
    new_waiver = new_amount if abs(rate - 0.03) < 0.0001 else 0.0
    before = calc_vat(
        existing_total, existing_special, period=policy_period, levy_rate=rate,
        exemption_limit=limit, standard3_inclusive=existing_standard3,
    )
    after = calc_vat(
        new_total, new_special, period=policy_period, levy_rate=rate,
        exemption_limit=limit, standard3_inclusive=round2(existing_standard3 + new_waiver),
    )
    delta_vat = round2(float(after["vat_payable"]) - float(before["vat_payable"]))
    delta_surtax = round2(float(after["surtax"]) - float(before["surtax"]))
    delta_total = round2(float(after["total_tax"]) - float(before["total_tax"]))
    return {
        "scope": scope,
        "period": period,
        "limit": limit,
        "rate": rate,
        "existing_total": existing_total,
        "existing_special": existing_special,
        "existing_standard3": existing_standard3,
        "new_amount": new_amount,
        "new_is_special": bool(new_is_special),
        "projected_total": new_total,
        "projected_special": round2(new_special),
        "projected_ordinary": round2(new_total - new_special),
        "projected_standard3": round2(existing_standard3 + new_waiver),
        "before": before,
        "after": after,
        "delta_vat": delta_vat,
        "delta_surtax": delta_surtax,
        "delta_total_tax": delta_total,
        "note": after.get("note") or (
            "本次开票后仍在免税额度内，普票部分免征增值税；专票部分不免税。"
            if after.get("within_exemption_limit") and float(after.get("vat_payable") or 0) > 0
            else ("本次开票后超过免税额度，全部销售额按征收率计税。" if not after.get("within_exemption_limit") else "本次开票后仍免征增值税。")
        ),
        "disclaimer": "估算仅供参考，实际以电子税务局申报表为准。",
    }


def year_summary(year: int) -> dict[str, Any]:
    """按季度汇总当年已开票金额与增值税估算。"""
    rows = []
    total_invoice = 0.0
    total_vat = 0.0
    total_surtax = 0.0
    total_tax = 0.0
    for quarter in (1, 2, 3, 4):
        period = f"{year}Q{quarter}"
        totals = invoice_totals(period)
        calc = calc_vat(
            totals["total_inclusive"], totals["special_inclusive"], period=period,
            standard3_inclusive=totals.get("standard3_inclusive", 0.0),
        )
        row = {
            "period": period,
            "count": totals["count"],
            "total_inclusive": totals["total_inclusive"],
            "special_inclusive": totals["special_inclusive"],
            "standard3_inclusive": totals.get("standard3_inclusive", 0.0),
            "vat": float(calc.get("vat_payable") or 0),
            "surtax": float(calc.get("surtax") or 0),
            "total_tax": float(calc.get("total_tax") or 0),
        }
        rows.append(row)
        total_invoice = round2(total_invoice + row["total_inclusive"])
        total_vat = round2(total_vat + row["vat"])
        total_surtax = round2(total_surtax + row["surtax"])
        total_tax = round2(total_tax + row["total_tax"])
    return {
        "year": year,
        "rows": rows,
        "total_invoice": total_invoice,
        "total_vat": total_vat,
        "total_surtax": total_surtax,
        "total_tax": total_tax,
        "disclaimer": "按发票池销项发票估算，不等同于实际申报税额/完税凭证。",
    }


__all__ = ["invoice_totals", "calculate_impact", "year_summary"]
