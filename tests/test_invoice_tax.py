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
