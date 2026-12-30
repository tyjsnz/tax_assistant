"""开票算税测试（v1.58）。"""

from __future__ import annotations

from engine import invoice_tax


def test_special_invoice_90k_at_1pct():
    result = invoice_tax.calculate_impact(existing_total=0, existing_special=0, new_amount=90000, new_is_special=True, rate=0.01)
    assert result["after"]["vat_payable"] == 891.09
    assert result["delta_total_tax"] == 922.28


def test_ordinary_invoice_within_limit_exempt():
    result = invoice_tax.calculate_impact(existing_total=0, existing_special=0, new_amount=90000, new_is_special=False, rate=0.01)
    assert result["after"]["vat_payable"] == 0
    assert result["after"]["within_exemption_limit"] is True


def test_existing_plus_new_over_limit():
    result = invoice_tax.calculate_impact(existing_total=250000, existing_special=0, new_amount=90000, new_is_special=False, rate=0.01)
    assert result["projected_total"] == 340000
    assert result["after"]["within_exemption_limit"] is False
    assert result["after"]["vat_payable"] > 0


def test_3pct_special_invoice_uses_3_percent_not_1_percent():
    """3% 专票（放弃 1% 减税）：应缴增值税按 3%，不能按 1% 估算。"""
    from ledger import store

    store.table("invoices").append({
        "invoice_no": "3PCT-Q1-001", "invoice_date": "2026-02-25", "direction": "销项",
        "invoice_type": "专票", "seller": "本公司", "buyer": "客户",
        "total_inclusive": 451060.0, "amount_exclusive": 437922.33, "tax_amount": 13137.67,
        "status": "已入账",
    })
    totals = invoice_tax.invoice_totals("2026Q1")
    assert totals["standard3_inclusive"] == 451060.0
    assert totals["special_inclusive"] == 451060.0
    summary = invoice_tax.year_summary(2026)
    q1 = summary["rows"][0]
    assert q1["period"] == "2026Q1"
    assert q1["standard3_inclusive"] == 451060.0
    assert q1["vat"] == 13137.67
    assert q1["surtax"] == 788.26
    assert q1["total_tax"] == 13925.93
    assert summary["total_vat"] == 13137.67
