"""公司注销向导测试（v1.63）。"""

from __future__ import annotations

from closing import deregistration


def test_plan_and_progress():
    deregistration.save_progress([True, False, False, False, False, False, False, False], mode="一般注销")
    plan = deregistration.build_plan()
    assert plan["total"] == 8
    assert plan["done"] == 1
    assert plan["progress"]["mode"] == "一般注销"
    assert len(plan["checks"]) >= 5


def test_export_checklist(tmp_path):
    target = deregistration.export_checklist(tmp_path / "dereg.xlsx")
    assert target.exists()
    from openpyxl import load_workbook
    assert load_workbook(target).sheetnames == ["注销步骤"]
