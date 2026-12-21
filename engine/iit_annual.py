"""居民个人综合所得年度汇算辅助测算（v1.68）。

仅做工资薪金为主的综合所得年度测算；劳务报酬、稿酬、特许权使用费可合并到
``annual_income`` 由用户按收入额口径填入（需先按税法规定换算），本模块不自动拆分。
"""

from __future__ import annotations

from typing import Any

import config
from engine.iit import IIT_RATE_TABLE, IIT_SOURCES, LAST_VERIFIED

DISCLAIMER = config.DISCLAIMER
BASIC_ANNUAL_DEDUCTION = 60_000.0


def _rate_for(taxable: float) -> tuple[float, float]:
    for upper, rate, quick in IIT_RATE_TABLE:
        if taxable <= upper:
            return rate, quick
    _, rate, quick = IIT_RATE_TABLE[-1]
    return rate, quick


def calc_iit_annual(
    annual_income: float,
    *,
    social_insurance: float = 0.0,
    housing_fund: float = 0.0,
    special_additional: float = 0.0,
    other_deduction: float = 0.0,
    tax_prepaid: float = 0.0,
    period: str = "",
) -> dict[str, Any]:
    """年度综合所得汇算：应纳税额 − 已预扣/已缴 = 应补（退）税额。"""
    income = round(float(annual_income or 0), 2)
    basic = BASIC_ANNUAL_DEDUCTION
    social = max(round(float(social_insurance or 0), 2), 0.0)
    housing = max(round(float(housing_fund or 0), 2), 0.0)
    special = max(round(float(special_additional or 0), 2), 0.0)
    other = max(round(float(other_deduction or 0), 2), 0.0)
    prepaid = max(round(float(tax_prepaid or 0), 2), 0.0)
    warnings: list[str] = []
    if income < 0:
        warnings.append("年度收入为负数，已按 0 处理。")
        income = 0.0
    total_deduction = round(basic + social + housing + special + other, 2)
    taxable = round(max(income - total_deduction, 0.0), 2)
    rate, quick = _rate_for(taxable)
    tax_due = round(max(taxable * rate - quick, 0.0), 2)
    balance = round(tax_due - prepaid, 2)
    payable = round(max(balance, 0.0), 2)
    refund = round(max(-balance, 0.0), 2)
    return {
        "period": period,
        "annual_income": income,
        "basic_deduction": basic,
        "social_insurance": social,
        "housing_fund": housing,
        "special_additional": special,
        "other_deduction": other,
        "total_deduction": total_deduction,
        "taxable_income": taxable,
        "applicable_rate": rate,
        "quick_deduction": quick,
        "tax_due": tax_due,
        "tax_prepaid": prepaid,
        "refund": refund,
        "payable": payable,
        "balance": balance,
        "note": (
            f"年度综合所得收入 {income:,.2f} 元，减除费用及各项扣除 {total_deduction:,.2f} 元，"
            f"应纳税所得额 {taxable:,.2f} 元，适用税率 {rate * 100:.0f}%、速算扣除数 {quick:,.2f} 元，"
            f"年度应纳税额 {tax_due:,.2f} 元；已预扣/已缴 {prepaid:,.2f} 元，"
            + (f"应退 {refund:,.2f} 元。" if refund > 0 else f"应补 {payable:,.2f} 元。")
        ),
        "warnings": warnings,
        "policy_sources": [dict(item) for item in IIT_SOURCES],
        "last_verified": LAST_VERIFIED,
        "disclaimer": DISCLAIMER,
        "scope_note": "以工资薪金为主；劳务报酬/稿酬/特许权使用费需按税法口径换算后填入；年度汇算以个人所得税 APP/电子税务局为准。",
    }


__all__ = ["calc_iit_annual", "BASIC_ANNUAL_DEDUCTION"]
