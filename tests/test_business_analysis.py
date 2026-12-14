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
