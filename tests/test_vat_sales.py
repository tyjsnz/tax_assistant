"""增值税取数：销项发票 + 未开票收入 + 收入台账对账（v1.65）。"""

from __future__ import annotations

import pytest

from filing import vat_return
from ledger import income_ledger, store


def _invoice(**overrides):
    row = {
        "invoice_no": "INV-2026-Q4-001",
        "invoice_date": "2026-11-15",
        "direction": "销项",
        "invoice_type": "专票",
        "seller": "本公司",
        "buyer": "客户",
        "total_inclusive": 45000,
        "amount_exclusive": 44554.46,
        "tax_amount": 445.54,
        "status": "待匹配",
    }
    row.update(overrides)
    return store.table("invoices").append(row)


def test_vat_uses_invoice_date_and_not_receipt_period():
    inv = _invoice()
    # 收款在次年 1 月；开票在 2026Q4，应归 2026Q4。
    income_ledger.add_income("2027-01-10", "客户", 45000, invoice_type="专票", invoice_no=inv["invoice_no"], note="跨期收款")
    q4 = vat_return.build_vat_return("2026Q4")
    assert q4["totals"]["total_inclusive"] == 45000.0
    assert q4["totals"]["special_inclusive"] == 45000.0
    assert q4["totals"]["line_24"] == 445.54
    assert q4["data"]["source"] == "invoices+ledger"
    q1_next = vat_return.build_vat_return("2027Q1")
    assert q1_next["totals"]["total_inclusive"] == 0.0
    assert any("不在本期" in w or "跨期" in w for w in q1_next["warnings"])


def test_invoice_not_booked_still_in_vat_and_warns():
    _invoice(invoice_no="INV-NOT-BOOKED", total_inclusive=10100, invoice_type="普票")
    bundle = vat_return.build_vat_return("2026Q4")
    assert bundle["totals"]["total_inclusive"] == 10100.0
    assert any("收入台账未找到" in w for w in bundle["warnings"])


def test_uninvoiced_income_included_with_warning():
    _invoice(invoice_no="INV-1", total_inclusive=50000, invoice_type="专票")
    income_ledger.add_income("2026-12-01", "客户", 10100, invoice_type="未开票", note="未开票收入")
    bundle = vat_return.build_vat_return("2026Q4")
    assert bundle["totals"]["total_inclusive"] == 60100.0
    assert any("未开票收入" in w for w in bundle["warnings"])


def test_fallback_to_ledger_when_no_invoice_pool():
    income_ledger.add_income("2026-10-15", "客户", 10100, invoice_type="普票")
    bundle = vat_return.build_vat_return("2026Q4")
    assert bundle["data"]["source"] == "ledger"
    assert bundle["totals"]["total_inclusive"] == 10100.0
    assert any("未导入销项发票" in w for w in bundle["warnings"])


def test_line2_only_includes_agent_issued_special_invoices():
    store.table("invoices").append({
        "invoice_no": "SELF-001", "invoice_date": "2026-11-10", "direction": "销项",
        "invoice_type": "专票", "issue_method": "自开", "total_inclusive": 45000, "status": "待匹配",
    })
    store.table("invoices").append({
        "invoice_no": "AGENT-001", "invoice_date": "2026-11-11", "direction": "销项",
        "invoice_type": "专票", "issue_method": "税务机关代开", "total_inclusive": 20200, "status": "待匹配",
    })
    bundle = vat_return.build_vat_return("2026Q4")
    assert bundle["totals"]["special_exclusive"] == pytest.approx((45000 + 20200) / 1.01, abs=0.02)
    assert bundle["totals"]["special_agent_exclusive"] == pytest.approx(20000.0)
    main = next(section for section in bundle["sections"] if "主表" in section["title"])
    lines = {str(line["line_no"]): line["value"] for line in main["lines"]}
    assert lines["2"] == pytest.approx(20000.0)
