"""经营分析测试（v1.64）。"""

from __future__ import annotations

from ledger import expense_ledger, income_ledger
from management import analysis


def test_project_profit_and_untagged():
    today = "2026-12-15"
    income_ledger.add_income(today, "客户A", 10100, project="项目甲", exclusive_amount=10000, vat_amount=100)
    income_ledger.add_income(today, "客户B", 5050, project="", exclusive_amount=5000, vat_amount=50)
    expense_ledger.add_expense(today, "差旅", 2000, project="项目甲")
    expense_ledger.add_expense(today, "房租", 1000)
    data = analysis.build_analysis("本月", today=__import__("datetime").date(2026, 12, 15))
    assert data["revenue"] == 15000
    assert data["expense"] == 3000
    assert data["profit"] == 12000
    by_project = {row["project"]: row for row in data["project_rows"]}
    assert by_project["项目甲"]["profit"] == 8000
    assert data["untagged"]["income"] == 1
    assert data["untagged"]["expense"] == 1


def test_export_analysis(tmp_path):
    target = analysis.export_analysis("本季度", tmp_path / "analysis.xlsx")
    assert target.exists()
    from openpyxl import load_workbook
    assert "项目利润" in load_workbook(target).sheetnames


def test_untagged_rows_include_ids_for_inline_tagging():
    import pytest
    from datetime import date
    from ledger import expense_ledger, income_ledger

    today = date.today().isoformat()
    income = income_ledger.add_income(today, "客户C", 10100, project="", exclusive_amount=10000, vat_amount=100)
    expense = expense_ledger.add_expense(today, "公共费用", 500, project="")
    data = analysis.build_analysis("本季度")
    assert data["untagged_rows"]["income"][0]["id"] == income["id"]
    assert data["untagged_rows"]["expense"][0]["id"] == expense["id"]
    assert data["untagged_rows"]["income"][0]["amount"] == pytest.approx(10000.0)


def test_period_includes_month_end_accrual_before_month_end():
    """12-29 看本年/本季度/本月：已生成的 12-31 工资应计入，不被“截止今天”排除。"""
    from datetime import date
    from ledger import expense_ledger, income_ledger

    today = date(2026, 12, 29)
    income_ledger.add_income("2026-12-29", "客户D", 10100, exclusive_amount=10000, vat_amount=100)
    expense_ledger.add_expense("2026-12-31", "工资（2026-12）", 47760, category="工资")
    for key in ("本月", "本季度", "本年"):
        data = analysis.build_analysis(key, today=today)
        assert data["end"] in ("2026-12-31",), (key, data["start"], data["end"])
        assert data["expense"] == 47760
        assert data["revenue"] == 10000
        assert data["profit"] == -37760
    # 次年 1 月的记录不能进入本年的完整期间
    income_ledger.add_income("2027-01-01", "客户E", 1010, exclusive_amount=1000, vat_amount=10)
    assert analysis.build_analysis("本年", today=today)["revenue"] == 10000
