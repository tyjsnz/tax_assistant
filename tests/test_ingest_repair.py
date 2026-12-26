"""票据匹配修复：默认日期窗口、18 天账期、假入账修复、匹配诊断（v1.68.3）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from ledger.store import table
from ui.components import ingest_api as IA

import ingest.bank_parser as bank_parser
import ingest.invoice_parser as invoice_parser
import ingest.matcher as matcher

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ingest"


def _save_45000_pair(*, invoice_date="2026-12-07", transaction_date="2026-12-25"):
    base_inv = invoice_parser.parse_invoice_file(FIXTURES / "invoice_sales.xml")["invoices"][0]
    inv = {
        **base_inv,
        "invoice_no": "26532000002150445391",
        "invoice_date": invoice_date,
        "direction": "销项",
        "seller": "昆明霖尚科技有限公司",
        "buyer": "湖南省烟草公司郴州市公司",
        "total_inclusive": 45000.0,
        "amount_exclusive": 44554.46,
        "tax_amount": 445.54,
        "status": "待匹配",
    }
    base_tx = bank_parser.parse_bank_file(FIXTURES / "bank_cmb.csv")["transactions"][0]
    tx = {
        **base_tx,
        "transaction_date": transaction_date,
        "direction": "收入",
        "amount": 45000.0,
        "counterparty": "湖南省烟草公司郴州市公司",
        "summary": "技术服务费",
        "transaction_no": "MANUAL-45000",
        "status": "待匹配",
    }
    invoice_parser.save_invoices([inv])
    bank_parser.save_transactions([tx])
    return table("invoices").read()[0], table("bank_transactions").read()[0]


def test_exact_amount_18_days_apart_matches_with_new_default_window():
    """发票 12-07、到账 12-25（18 天）：旧默认 15 天失败；新默认 30 天应匹配，80 分。"""
    _save_45000_pair()
    result = matcher.suggest_matches()
    assert result["count"] == 1
    match = table("matches").read()[0]
    assert match["score"] == 80.0
    assert int(match["date_diff"]) == 18
    assert "18 天" in match["note"]


def test_explain_unmatched_tells_date_window_reason():
    _save_45000_pair(invoice_date="2026-01-01", transaction_date="2026-04-01")
    rows = matcher.explain_unmatched()
    assert rows
    assert any("超过匹配窗口 30 天" in row["诊断"] for row in rows)
    # 用户可把窗口调大后匹配成功
    result = matcher.suggest_matches(date_window_days=100)
    assert result["count"] == 1


def test_unbacked_booked_detected_and_reset_restores_real_posting():
    inv, tx = _save_45000_pair()
    # 模拟旧版误操作：只把池状态改成已入账，没有生成台账。
    table("invoices").update(inv["id"], {"status": "已入账"})
    table("bank_transactions").update(tx["id"], {"status": "已入账"})
    assert table("income").count() == 0
    issues = matcher.find_unbacked_booked()
    assert {item["kind"] for item in issues} == {"invoice", "transaction"}
    reset = matcher.reset_unbacked_booked()
    assert reset["reset"] == 2
    assert table("invoices").get(inv["id"])["status"] == "待匹配"
    assert table("bank_transactions").get(tx["id"])["status"] == "待匹配"
    # 重置后重新匹配并入账，台账终于出现 45000 收入。
    result = matcher.suggest_matches()
    assert result["count"] == 1
    confirmed = matcher.confirm_match(result["created"][0]["id"])
    assert confirmed["ok"] is True
    assert confirmed["ledger"]["record"]["inclusive_amount"] == 45000.0
    assert table("income").count() == 1
    assert table("invoices").get(inv["id"])["status"] == "已入账"
    assert table("bank_transactions").get(tx["id"])["status"] == "已入账"
    assert matcher.find_unbacked_booked() == []
    assert matcher._transaction_has_ledger(table("bank_transactions").get(tx["id"]))


def test_update_pool_row_rejects_manual_booked_status():
    inv, _ = _save_45000_pair()
    with pytest.raises(ValueError, match="不能手动把.*已入账"):
        IA.update_pool_row("invoices", inv["id"], {"status": "已入账"})
    # 备注仍可更新；待匹配/已忽略允许
    updated = IA.update_pool_row("invoices", inv["id"], {"note": "备注测试"})
    assert updated["note"] == "备注测试"


def test_direct_posting_invalidates_pending_suggestion_and_blocks_double_post():
    inv, tx = _save_45000_pair()
    create = matcher.suggest_matches()
    assert create["count"] == 1
    match = table("matches").read()[0]
    # 发票有银行流水时也可直接入账（如未收款），但应让待确认建议失效。
    posted = matcher.post_invoice_direct(inv["id"], settlement="unpaid")
    assert posted["ok"] is True
    assert table("income").count() == 1
    assert table("matches").get(match["id"])["status"] == "已忽略"
    with pytest.raises(ValueError, match="已忽略|已是「已入账」状态"):
        matcher.confirm_match(match["id"])
    # 即使把建议恢复，发票已入账也不能重复确认。
    table("matches").update(match["id"], {"status": "建议"})
    with pytest.raises(ValueError, match="已是「已入账」状态"):
        matcher.confirm_match(match["id"])
    with pytest.raises(ValueError, match="已经是「已入账」状态"):
        matcher.post_invoice_direct(inv["id"], settlement="paid")
    # 未收款直接入账会生成应收。
    from ledger import open_items
    assert any(str(row.get("invoice_no")) == inv["invoice_no"] for row in open_items.list_open_items(kind="应收"))


def test_direct_posting_task_has_counterparty_and_item_name():
    inv, _ = _save_45000_pair()
    from ingest import invoice_reconcile
    from ingest.invoice_parser import invoice_counterparty, invoice_item_name

    inv_row = table("invoices").get(inv["id"])
    assert invoice_counterparty(inv_row) == "湖南省烟草公司郴州市公司"  # 销项显示购买方
    tasks = invoice_reconcile.build_tasks()
    task = next(item for item in tasks if item["invoice_id"] == inv["id"])
    assert task["counterparty"] == "湖南省烟草公司郴州市公司"
    # 手工补 item_name 后任务应带上票面项目
    table("invoices").update(inv["id"], {"item_name": "技术服务费"})
    task = next(item for item in invoice_reconcile.build_tasks() if item["invoice_id"] == inv["id"])
    assert task["item_name"] == "技术服务费"
    assert invoice_item_name(table("invoices").get(inv["id"])) == "技术服务费"
