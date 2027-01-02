"""票据池/银行流水池查询与统计（v1.71.0）。"""

from __future__ import annotations

from ui.components import pool_query as PQ


def _invoice(**overrides):
    base = {
        "id": "INV001", "invoice_no": "SALE-001", "invoice_date": "2026-03-15",
        "invoice_type": "专票", "direction": "销项", "seller": "昆明霖尚科技有限公司",
        "buyer": "客户甲", "item_name": "*技术服务*软件开发", "amount_exclusive": 10000.0,
        "tax_amount": 300.0, "total_inclusive": 10300.0, "status": "已入账",
        "note": "正常销售", "source_file": "a.xml",
    }
    base.update(overrides)
    return base


def _tx(**overrides):
    base = {
        "id": "BTX001", "transaction_date": "2026-03-20", "direction": "收入",
        "amount": 10300.0, "counterparty": "客户甲", "summary": "软件服务费",
        "transaction_no": "BANK-001", "account_no": "6222****1234", "status": "已入账",
        "note": "", "source_file": "bank.xlsx",
    }
    base.update(overrides)
    return base


def test_filter_invoices_by_seller_buyer_and_keyword():
    rows = [
        _invoice(),
        _invoice(id="INV002", invoice_no="PUR-001", invoice_date="2026-04-02", direction="进项",
                 invoice_type="普票", seller="供应商乙有限公司", buyer="昆明霖尚科技有限公司",
                 item_name="*电子设备*笔记本", amount_exclusive=5000.0, tax_amount=50.0,
                 total_inclusive=5050.0),
        _invoice(id="INV003", invoice_no="PUR-002", invoice_date="2026-05-03", direction="进项",
                 invoice_type="专票", seller="供应商丙有限公司", buyer="昆明霖尚科技有限公司",
                 item_name="*生产生活服务*咨询费", amount_exclusive=20000.0, tax_amount=600.0,
                 total_inclusive=20600.0),
        _invoice(id="INV004", invoice_no="RED-001", invoice_date="2026-04-10", direction="销项",
                 seller="昆明霖尚科技有限公司", buyer="客户甲", amount_exclusive=-2000.0,
                 tax_amount=-60.0, total_inclusive=-2060.0, note="红字发票"),
    ]
    assert [r["id"] for r in PQ.filter_invoices(rows, seller="供应商乙有限公司")] == ["INV002"]
    assert [r["id"] for r in PQ.filter_invoices(rows, buyer="客户甲")] == ["INV001", "INV004"]
    assert [r["id"] for r in PQ.filter_invoices(rows, keyword="PUR-001")] == ["INV002"]
    assert [r["id"] for r in PQ.filter_invoices(rows, keyword="客户甲 红字")] == ["INV004"]
    # 无符合条件的记录
    assert PQ.filter_invoices(rows, keyword="不存在的客户") == []


def test_filter_invoices_by_direction_type_status_date_and_amount():
    rows = [
        _invoice(),
        _invoice(id="INV002", invoice_no="PUR-001", invoice_date="2026-04-02", direction="进项",
                 invoice_type="普票", seller="供应商乙有限公司", buyer="昆明霖尚科技有限公司",
                 total_inclusive=5050.0, amount_exclusive=5000.0, tax_amount=50.0, status="待匹配"),
        _invoice(id="INV003", invoice_no="PUR-002", invoice_date="2026-05-03", direction="进项",
                 invoice_type="专票", seller="供应商丙有限公司", buyer="昆明霖尚科技有限公司",
                 total_inclusive=20600.0, amount_exclusive=20000.0, tax_amount=600.0),
    ]
    assert [r["id"] for r in PQ.filter_invoices(rows, direction="进项")] == ["INV002", "INV003"]
    assert [r["id"] for r in PQ.filter_invoices(rows, invoice_type="普票")] == ["INV002"]
    assert [r["id"] for r in PQ.filter_invoices(rows, status="待匹配")] == ["INV002"]
    assert [r["id"] for r in PQ.filter_invoices(rows, date_from="2026-04-01", date_to="2026-04-30")] == ["INV002"]
    assert [r["id"] for r in PQ.filter_invoices(rows, amount_min=5000, amount_max=6000)] == ["INV002"]
    # 日期写反时自动交换
    assert [r["id"] for r in PQ.filter_invoices(rows, date_from="2026-05-31", date_to="2026-05-01")] == ["INV003"]


def test_summarize_invoices_includes_input_output_and_red_negative():
    rows = [
        _invoice(),  # 销项 10300
        _invoice(id="INV002", invoice_no="PUR-001", direction="进项", amount_exclusive=5000.0,
                 tax_amount=50.0, total_inclusive=5050.0),
        _invoice(id="INV003", invoice_no="PUR-002", direction="进项", amount_exclusive=20000.0,
                 tax_amount=600.0, total_inclusive=20600.0),
        _invoice(id="INV004", invoice_no="RED-001", seller="昆明霖尚科技有限公司", buyer="客户甲",
                 amount_exclusive=-2000.0, tax_amount=-60.0, total_inclusive=-2060.0),
    ]
    summary = PQ.summarize_invoices(rows)
    assert summary["count"] == 4
    assert summary["total_inclusive"] == 33890.0  # 10300 + 5050 + 20600 - 2060
    assert summary["amount_exclusive"] == 33000.0
    assert summary["tax_amount"] == 890.0
    assert summary["by_direction"]["进项"] == {
        "count": 2, "total_inclusive": 25650.0, "amount_exclusive": 25000.0, "tax_amount": 650.0,
    }
    assert summary["by_direction"]["销项"] == {
        "count": 2, "total_inclusive": 8240.0, "amount_exclusive": 8000.0, "tax_amount": 240.0,
    }


def test_summarize_invoices_empty():
    summary = PQ.summarize_invoices([])
    assert summary["count"] == 0
    assert summary["total_inclusive"] == 0.0
    assert summary["by_direction"]["进项"]["count"] == 0
    assert summary["by_direction"]["销项"]["count"] == 0


def test_filter_transactions_by_conditions():
    rows = [
        _tx(),
        _tx(id="BTX002", transaction_date="2026-04-05", direction="支出", amount=1200.0,
            counterparty="供应商乙有限公司", summary="购买笔记本", transaction_no="BANK-002"),
        _tx(id="BTX003", transaction_date="2026-05-06", direction="收入", amount=500.0,
            counterparty="客户乙", summary="咨询费尾款", transaction_no="BANK-003", status="待匹配"),
    ]
    assert [r["id"] for r in PQ.filter_transactions(rows, direction="收入")] == ["BTX001", "BTX003"]
    assert [r["id"] for r in PQ.filter_transactions(rows, direction="支出")] == ["BTX002"]
    assert [r["id"] for r in PQ.filter_transactions(rows, counterparty="供应商乙有限公司")] == ["BTX002"]
    assert [r["id"] for r in PQ.filter_transactions(rows, keyword="咨询费")] == ["BTX003"]
    assert [r["id"] for r in PQ.filter_transactions(rows, keyword="BANK-002")] == ["BTX002"]
    assert [r["id"] for r in PQ.filter_transactions(rows, date_from="2026-04-01", date_to="2026-04-30")] == ["BTX002"]
    assert [r["id"] for r in PQ.filter_transactions(rows, amount_min=500, amount_max=600)] == ["BTX003"]
    assert [r["id"] for r in PQ.filter_transactions(rows, status="待匹配")] == ["BTX003"]


def test_summarize_transactions_income_expense_net():
    rows = [
        _tx(),
        _tx(id="BTX002", direction="支出", amount=1200.0, counterparty="供应商乙有限公司"),
        _tx(id="BTX003", direction="收入", amount=500.0, counterparty="客户乙"),
    ]
    summary = PQ.summarize_transactions(rows)
    assert summary["count"] == 3
    assert summary["income"] == 10800.0
    assert summary["expense"] == 1200.0
    assert summary["net"] == 9600.0
    assert summary["by_direction"]["收入"] == {"count": 2, "amount": 10800.0}
    assert summary["by_direction"]["支出"] == {"count": 1, "amount": 1200.0}


def test_distinct_values_and_date_bounds():
    rows = [
        _invoice(seller="乙", buyer="甲"),
        _invoice(seller="甲", buyer="甲"),
        _invoice(seller="", buyer="丙"),
    ]
    assert PQ.distinct_values(rows, "seller") == ["乙", "甲"]
    assert PQ.distinct_values(rows, "buyer") == ["丙", "甲"]
    assert PQ.date_bounds(rows, "invoice_date") == ("2026-03-15", "2026-03-15")
    assert PQ.date_bounds([], "invoice_date") == ("", "")


def test_group_invoices_by_seller_and_buyer():
    rows = [
        _invoice(seller="甲", buyer="客户A", total_inclusive=10300.0, amount_exclusive=10000.0, tax_amount=300.0),
        _invoice(id="INV002", seller="甲", buyer="客户B", direction="进项", total_inclusive=5050.0,
                 amount_exclusive=5000.0, tax_amount=50.0),
        _invoice(id="INV003", seller="乙", buyer="客户A", total_inclusive=20600.0,
                 amount_exclusive=20000.0, tax_amount=600.0),
        _invoice(id="INV004", seller="", buyer="客户A", total_inclusive=100.0, amount_exclusive=100.0, tax_amount=0.0),
    ]
    by_seller = PQ.group_invoices_by_party(rows, "seller")
    assert [item["name"] for item in by_seller] == ["乙", "甲", "（未填写）"]
    jia = next(item for item in by_seller if item["name"] == "甲")
    assert jia["count"] == 2
    assert jia["total_inclusive"] == 15350.0
    assert jia["input_count"] == 1 and jia["input_total"] == 5050.0
    assert jia["output_count"] == 1 and jia["output_total"] == 10300.0
    by_buyer = PQ.group_invoices_by_party(rows, "buyer")
    assert by_buyer[0]["name"] == "客户A" and by_buyer[0]["count"] == 3
    assert by_buyer[0]["total_inclusive"] == 31000.0
    try:
        PQ.group_invoices_by_party(rows, "direction")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("不支持的汇总字段应报错")


def test_group_transactions_by_counterparty():
    rows = [
        _tx(counterparty="客户甲", direction="收入", amount=10300.0),
        _tx(id="BTX002", counterparty="客户甲", direction="支出", amount=300.0),
        _tx(id="BTX003", counterparty="供应商乙", direction="支出", amount=1200.0),
        _tx(id="BTX004", counterparty="", direction="收入", amount=100.0),
    ]
    grouped = PQ.group_transactions_by_counterparty(rows)
    assert [item["counterparty"] for item in grouped] == ["客户甲", "供应商乙", "（未填写）"]
    jia = grouped[0]
    assert jia["count"] == 2 and jia["income_count"] == 1 and jia["expense_count"] == 1
    assert jia["income"] == 10300.0 and jia["expense"] == 300.0 and jia["net"] == 10000.0
    assert grouped[1]["net"] == -1200.0
