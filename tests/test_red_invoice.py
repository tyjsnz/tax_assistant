"""红字（负数）发票入账：直接入账 / 匹配入账 / 红字冲销凭证（v1.68.8）。"""

from __future__ import annotations

import pytest

from ledger import journal
from ledger.store import table
import ingest.matcher as matcher


def _red_invoice(**overrides):
    base = {
        "invoice_no": "RED-26532000001907308741",
        "invoice_date": "2026-11-12",
        "direction": "销项",
        "invoice_type": "普票",
        "seller": "禄劝云睿网络科技开发有限公司",
        "buyer": "财付通支付科技有限公司",
        "item_name": "*生产生活服务*其他生产生活服务",
        "amount_exclusive": -751.69,
        "tax_amount": -7.52,
        "total_inclusive": -759.21,
        "status": "待匹配",
    }
    base.update(overrides)
    return table("invoices").append(base)


def test_red_sales_invoice_direct_posting_unpaid_generates_reversal():
    inv = _red_invoice()
    result = matcher.post_invoice_direct(inv["id"], settlement="unpaid")
    assert result["ok"] is True
    record = result["ledger"]["record"]
    assert record["inclusive_amount"] == pytest.approx(-759.21)
    assert record["exclusive_amount"] == pytest.approx(-751.69)
    assert record["vat_amount"] == pytest.approx(-7.52)
    assert table("invoices").get(inv["id"])["status"] == "已入账"
    assert table("income").count() == 1
    # 红字未收款不生成应收（应收/应付不支持负数）
    assert table("open_items").count() == 0
    assert any("红字" in w for w in result["warnings"])
    assert any("不生成应收" in w for w in result["warnings"])
    # 凭证是反向的：借 主营业务收入 + 应交税费，贷 应收账款，金额均为正
    entry = result["journal"]
    assert entry["voucher_type"] == "收入"
    debits = {l["account"]: l["amount"] for l in entry["lines"] if l["direction"] == "借"}
    credits = {l["account"]: l["amount"] for l in entry["lines"] if l["direction"] == "贷"}
    assert debits["主营业务收入"] == pytest.approx(751.69)
    assert debits["应交税费—应交增值税"] == pytest.approx(7.52)
    assert credits["应收账款"] == pytest.approx(759.21)
    assert sum(debits.values()) == pytest.approx(sum(credits.values()))
    assert journal.trial_balance()["balanced"] is True


def test_red_sales_invoice_direct_posting_paid_credits_bank():
    inv = _red_invoice(invoice_no="RED-PAID-001")
    result = matcher.post_invoice_direct(inv["id"], settlement="paid")
    entry = result["journal"]
    credits = {l["account"]: l["amount"] for l in entry["lines"] if l["direction"] == "贷"}
    assert credits["银行存款"] == pytest.approx(759.21)
    assert table("open_items").count() == 0


def test_red_purchase_invoice_direct_posting_reverses_expense():
    inv = _red_invoice(
        invoice_no="RED-PURCHASE-001", direction="进项",
        seller="昆明先达光电有限公司", buyer="禄劝云睿网络科技开发有限公司",
        amount_exclusive=-751.69, tax_amount=-7.52, total_inclusive=-759.21,
    )
    result = matcher.post_invoice_direct(inv["id"], settlement="paid")
    record = result["ledger"]["record"]
    assert record["amount"] == pytest.approx(-759.21)
    assert table("expense").count() == 1
    entry = result["journal"]
    debits = {l["account"]: l["amount"] for l in entry["lines"] if l["direction"] == "借"}
    credits = {l["account"]: l["amount"] for l in entry["lines"] if l["direction"] == "贷"}
    assert debits["银行存款"] == pytest.approx(759.21)
    assert any(account.startswith("管理费用") and amount == pytest.approx(759.21) for account, amount in credits.items())
    assert sum(debits.values()) == pytest.approx(sum(credits.values()))
    assert journal.trial_balance()["balanced"] is True


def test_red_sales_invoice_matches_refund_bank_expense():
    inv = _red_invoice()
    tx = table("bank_transactions").append({
        "transaction_date": "2026-11-20", "direction": "支出", "amount": 759.21,
        "counterparty": "财付通支付科技有限公司", "summary": "退款", "transaction_no": "RED-REFUND-001",
        "status": "待匹配",
    })
    result = matcher.suggest_matches()
    assert result["count"] == 1
    match = table("matches").read()[0]
    assert "红字" in match["note"]
    confirmed = matcher.confirm_match(match["id"])
    assert confirmed["ok"] is True
    record = confirmed["ledger"]["record"]
    assert record["inclusive_amount"] == pytest.approx(-759.21)
    assert table("invoices").get(inv["id"])["status"] == "已入账"
    assert table("bank_transactions").get(tx["id"])["status"] == "已入账"
    assert confirmed["journal"]["voucher_type"] == "收入"
    assert journal.trial_balance()["balanced"] is True


def test_red_invoice_tax_exempt_zero_tax_does_not_add_fake_vat():
    inv = _red_invoice(
        invoice_no="RED-TAXFREE-001", amount_exclusive=-144.28, tax_amount=0.0, total_inclusive=-144.28,
    )
    result = matcher.post_invoice_direct(inv["id"], settlement="paid")
    record = result["ledger"]["record"]
    assert record["inclusive_amount"] == pytest.approx(-144.28)
    assert record["exclusive_amount"] == pytest.approx(-144.28)
    assert record["vat_amount"] == pytest.approx(0.0)
    debits = {l["account"]: l["amount"] for l in result["journal"]["lines"] if l["direction"] == "借"}
    assert "应交税费—应交增值税" not in debits


def test_red_invoice_only_quarter_vat_filing_does_not_crash():
    """只有红字发票导致负数销售额：增值税申报测算按0并警告，不能抛 ValueError。"""
    from filing.vat_return import build_vat_return
    from ledger import income_ledger

    income_ledger.add_income(
        "2026-11-12", "财付通支付科技有限公司", -759.21,
        invoice_type="普票", description="红字冲销", invoice_no="RED-VAT-001", allow_negative=True,
    )
    bundle = build_vat_return("2026Q4")
    assert bundle["summary"]["level"] != "ERROR"
    assert any("销售额为负数" in warning for warning in bundle.get("warnings") or [])
    line1 = next(line for line in bundle["sections"][0]["lines"] if str(line.get("line_no")) == "1")
    assert line1["value"] == 0.0
