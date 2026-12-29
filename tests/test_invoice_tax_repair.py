"""发票票面税额与收入台账/凭证一致性检查 + 一键修正（v1.69.6）。"""

from __future__ import annotations

from ledger import income_ledger, invoice_tax_repair, journal, store
from ledger.store import table


def _make_mismatch(*, ledger_exclusive=17326.73, ledger_tax=173.27, invoice_exclusive=16990.29, invoice_tax=509.71, inclusive=17500.0):
    no = "3PCT-REPAIR-001"
    store.table("invoices").append({
        "invoice_no": no, "invoice_code": "", "invoice_date": "2026-12-23", "direction": "销项",
        "seller": "昆明霖尚科技有限公司", "buyer": "测试客户", "invoice_type": "专票",
        "amount_exclusive": invoice_exclusive, "tax_amount": invoice_tax, "total_inclusive": inclusive,
        "item_name": "*生产生活服务*技术服务费", "status": "已入账",
    })
    rec = income_ledger.add_income(
        "2026-12-23", "测试客户", inclusive, exclusive_amount=ledger_exclusive, vat_amount=ledger_tax,
        invoice_no=no, invoice_type="专票", description="专票 " + no,
    )
    entry = journal.build_income_entry(rec, debit_account="应收账款")
    posted = journal.post_entry(entry)
    return rec, posted


def test_detects_and_one_click_repairs_ledger_and_voucher():
    rec, posted = _make_mismatch()
    mismatches = invoice_tax_repair.income_tax_mismatches()
    assert len(mismatches) == 1
    item = mismatches[0]
    assert item["income_id"] == rec["id"]
    assert item["entry_no"] == posted["entry_no"]
    assert item["kind"] == "台账+凭证"
    assert item["ledger_exclusive"] == 17326.73 and item["ledger_tax"] == 173.27
    assert item["invoice_exclusive"] == 16990.29 and item["invoice_tax"] == 509.71
    assert item["diff_amount"] == 336.44  # 收入/税额单边差，不重复相加
    assert item["journal_valid"] is True

    result = invoice_tax_repair.repair_income_tax_mismatches([rec["id"]])
    assert result["ok"] is True and result["count"] == 1
    assert result["total_diff"] == 336.44
    assert len(result["backups"]) >= 28  # 修正前自动备份全部台账
    assert all(store.Path(p).exists() for p in result["backups"])

    fixed = income_ledger.get_income(rec["id"])
    assert fixed["exclusive_amount"] == 16990.29
    assert fixed["vat_amount"] == 509.71
    assert fixed["inclusive_amount"] == 17500.0
    assert "按发票票面税额一键修正" in fixed["note"]

    entry = journal.get_entry(posted["entry_no"])
    by_account = {line["account"]: line for line in entry["lines"]}
    assert by_account["主营业务收入"]["amount"] == 16990.29
    assert by_account["应交税费—应交增值税"]["amount"] == 509.71
    assert by_account["应收账款"]["amount"] == 17500.0
    assert entry["total_amount"] == 17500.0
    assert journal.trial_balance()["balanced"] is True
    assert invoice_tax_repair.income_tax_mismatches() == []


def test_journal_only_mismatch_is_detected_and_fixed():
    rec, posted = _make_mismatch()
    # 先把台账改对（模拟“只改了台账、没改凭证”），再确认仍能被识别为「仅凭证」
    income_ledger.update_income(rec["id"], {"exclusive_amount": 16990.29, "vat_amount": 509.71})
    mismatches = invoice_tax_repair.income_tax_mismatches()
    assert len(mismatches) == 1
    assert mismatches[0]["kind"] == "仅凭证"
    assert mismatches[0]["ledger_bad"] is False and mismatches[0]["journal_bad"] is True
    assert mismatches[0]["diff_amount"] == 336.44  # 凭证收入行 17326.73 → 16990.29

    result = invoice_tax_repair.repair_income_tax_mismatches([rec["id"]])
    assert result["ok"] is True and result["count"] == 1
    entry = journal.get_entry(posted["entry_no"])
    by_account = {line["account"]: line for line in entry["lines"]}
    assert by_account["主营业务收入"]["amount"] == 16990.29
    assert by_account["应交税费—应交增值税"]["amount"] == 509.71
    assert invoice_tax_repair.income_tax_mismatches() == []


def test_correct_1_percent_invoice_not_flagged():
    no = "1PCT-OK-001"
    store.table("invoices").append({
        "invoice_no": no, "invoice_date": "2026-12-24", "direction": "销项",
        "seller": "本公司", "buyer": "客户", "invoice_type": "专票",
        "amount_exclusive": 44554.46, "tax_amount": 445.54, "total_inclusive": 45000.0,
        "status": "已入账",
    })
    rec = income_ledger.add_income(
        "2026-12-24", "客户", 45000.0, exclusive_amount=44554.46, vat_amount=445.54,
        invoice_no=no, invoice_type="专票", description="技术服务费",
    )
    posted = journal.post_entry(journal.build_income_entry(rec, debit_account="应收账款"))
    assert invoice_tax_repair.income_tax_mismatches() == []
    result = invoice_tax_repair.repair_income_tax_mismatches()
    assert result["count"] == 0 and result["total_diff"] == 0


def test_closed_period_blocks_repair_without_changing_data():
    rec, posted = _make_mismatch()
    lock = table("periods").append({"period": "2026-12", "period_type": "月", "status": "已结账", "closed_by": "测试"})
    try:
        result = invoice_tax_repair.repair_income_tax_mismatches([rec["id"]], create_backup=False)
        assert result["ok"] is False
        assert result["count"] == 0
        assert result["failed"] and result["failed"][0]["invoice_no"] == "3PCT-REPAIR-001"
        assert income_ledger.get_income(rec["id"])["exclusive_amount"] == 17326.73
        assert invoice_tax_repair.income_tax_mismatches()
    finally:
        table("periods").delete(lock["id"])


def test_direct_posting_uses_invoice_tax_for_3_percent_special_invoice():
    """当前版本直接入账：按发票票面 3% 税额拆收入/税，不再一律按 1%。"""
    from ingest import matcher

    no = "CURRENT-3PCT-001"
    store.table("invoices").append({
        "invoice_no": no, "invoice_date": "2026-12-23", "direction": "销项",
        "seller": "昆明霖尚科技有限公司", "buyer": "客户", "invoice_type": "专票",
        "amount_exclusive": 16990.29, "tax_amount": 509.71, "total_inclusive": 17500.0,
        "item_name": "*生产生活服务*技术服务费", "status": "待匹配",
    })
    invoice = next(r for r in table("invoices").read() if r.get("invoice_no") == no)
    result = matcher.post_invoice_direct(invoice["id"], settlement="unpaid")
    record = result["ledger"]["record"]
    assert record["exclusive_amount"] == 16990.29
    assert record["vat_amount"] == 509.71
    assert record["inclusive_amount"] == 17500.0
    lines = {line["account"]: line for line in journal.get_entry(result["journal"]["entry_no"])["lines"]}
    assert lines["主营业务收入"]["amount"] == 16990.29
    assert lines["应交税费—应交增值税"]["amount"] == 509.71
    assert invoice_tax_repair.income_tax_mismatches() == []
