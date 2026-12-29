"""发票待办：直接入账与忽略状态测试（v1.41）。"""

from __future__ import annotations

from ingest import invoice_tasks, matcher
from ledger import store


def test_post_invoice_direct_income():
    invoice = store.table("invoices").append({
        "invoice_no": "TASKPOST001", "invoice_date": "2026-05-01", "direction": "销项",
        "seller": "本公司", "buyer": "客户A", "total_inclusive": 500, "invoice_type": "普票", "status": "待匹配",
    })
    result = matcher.post_invoice_direct(str(invoice["id"]))
    assert result["ok"] is True
    assert result["ledger"]["kind"] == "收入"
    assert store.table("invoices").get(str(invoice["id"]))["status"] == "已入账"
    assert any(row.get("invoice_no") == "TASKPOST001" for row in store.table("income").read())


def test_ignore_and_restore():
    invoice_tasks.ignore("INV|TEST", note="冲突")
    assert "INV|TEST" in invoice_tasks.ignored_keys()
    invoice_tasks.restore("INV|TEST")
    assert "INV|TEST" not in invoice_tasks.ignored_keys()


def test_direct_post_unpaid_uses_receivable_and_paid_uses_bank():
    from ledger import store

    invoice = store.table("invoices").append({
        "invoice_no": "TASKSETTLE001", "invoice_date": "2026-06-01", "direction": "销项",
        "seller": "本公司", "buyer": "客户", "total_inclusive": 1000, "status": "待匹配",
    })
    result = matcher.post_invoice_direct(str(invoice["id"]), settlement="unpaid")
    entry_no = result["journal"]["entry_no"]
    lines = [line for line in store.table("journal_lines").read() if line.get("entry_no") == entry_no]
    assert any("应收账款" in str(line.get("account")) and line.get("direction") == "借" for line in lines)

    invoice2 = store.table("invoices").append({
        "invoice_no": "TASKSETTLE002", "invoice_date": "2026-06-01", "direction": "销项",
        "seller": "本公司", "buyer": "客户", "total_inclusive": 1000, "status": "待匹配",
    })
    result2 = matcher.post_invoice_direct(str(invoice2["id"]), settlement="paid")
    entry_no2 = result2["journal"]["entry_no"]
    lines2 = [line for line in store.table("journal_lines").read() if line.get("entry_no") == entry_no2]
    assert any("银行存款" in str(line.get("account")) and line.get("direction") == "借" for line in lines2)


def test_unpaid_direct_post_creates_open_item_and_settle():
    from ledger import open_items, store

    invoice = store.table("invoices").append({
        "invoice_no": "OPEN001", "invoice_date": "2026-07-01", "direction": "销项",
        "seller": "本公司", "buyer": "赊销客户", "total_inclusive": 5000, "status": "待匹配",
    })
    matcher.post_invoice_direct(str(invoice["id"]), settlement="unpaid")
    items = open_items.list_open_items(kind="应收")
    item = next(row for row in items if row.get("invoice_no") == "OPEN001")
    result = open_items.settle(str(item["id"]), amount=2000, date="2026-07-10", method="bank")
    assert result["item"]["status"] == "部分结清"
    assert result["remaining"] == 3000
    result2 = open_items.settle(str(item["id"]), amount=3000, date="2026-07-20", method="bank")
    assert result2["item"]["status"] == "已结清"


def test_post_invoice_direct_batch_paid_posts_all_and_is_idempotent():
    """全选批量入账：多张销项/进项按已付款一起入账；再次提交全部拒绝不重复。"""
    income_inv = store.table("invoices").append({
        "invoice_no": "BATCH001", "invoice_date": "2026-12-01", "direction": "销项",
        "seller": "本公司", "buyer": "客户A", "item_name": "技术服务费",
        "total_inclusive": 1000, "invoice_type": "普票", "status": "待匹配",
    })
    expense_inv = store.table("invoices").append({
        "invoice_no": "BATCH002", "invoice_date": "2026-12-02", "direction": "进项",
        "seller": "供应商B", "buyer": "本公司", "item_name": "办公用品",
        "total_inclusive": 600, "invoice_type": "普票", "status": "待匹配",
    })
    result = matcher.post_invoice_direct_batch([income_inv["id"], expense_inv["id"]], settlement="paid")
    assert result["ok"] is True
    assert result["posted_count"] == 2 and result["failed_count"] == 0
    assert result["total_amount"] == 1600.0
    assert store.table("invoices").get(income_inv["id"])["status"] == "已入账"
    assert store.table("invoices").get(expense_inv["id"])["status"] == "已入账"
    assert store.table("income").count() == 1 and store.table("expense").count() == 1
    assert store.table("open_items").count() == 0  # paid→银行，不挂应收应付

    again = matcher.post_invoice_direct_batch([income_inv["id"], expense_inv["id"]], settlement="paid")
    assert again["posted_count"] == 0 and again["failed_count"] == 2
    assert store.table("invoices").count() == 2
    assert store.table("income").count() == 1 and store.table("expense").count() == 1
    assert store.table("journal_entries").count() == 2


def test_post_invoice_direct_batch_continues_on_failure_and_unpaid_creates_open_items():
    """单张失败不阻塞其余；未付款批量入账生成应收/应付。"""
    inv1 = store.table("invoices").append({
        "invoice_no": "BATCH003", "invoice_date": "2026-12-03", "direction": "销项",
        "seller": "本公司", "buyer": "客户C", "total_inclusive": 300, "status": "待匹配",
    })
    inv2 = store.table("invoices").append({
        "invoice_no": "BATCH004", "invoice_date": "2026-12-04", "direction": "进项",
        "seller": "供应商D", "buyer": "本公司", "total_inclusive": 200, "status": "待匹配",
    })
    result = matcher.post_invoice_direct_batch([inv1["id"], "NOT-EXIST", inv2["id"]], settlement="unpaid")
    assert result["posted_count"] == 2 and result["failed_count"] == 1
    assert result["ok"] is False
    assert result["failures"][0]["invoice_id"] == "NOT-EXIST"
    assert store.table("invoices").get(inv1["id"])["status"] == "已入账"
    assert store.table("invoices").get(inv2["id"])["status"] == "已入账"
    items = store.table("open_items").read()
    assert any(row.get("invoice_no") == "BATCH003" for row in items)
    assert any(row.get("invoice_no") == "BATCH004" for row in items)
