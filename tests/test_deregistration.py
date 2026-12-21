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


def test_deregistration_checks_all_history_not_just_current_quarter():
    from ledger import store

    store.table("filings").append({
        "period": "2025Q4", "form_id": "VAT_QUARTERLY", "form_name": "增值税申报表",
        "status": "已确认", "data_json": {}, "note": "测试历史未申报",
    })
    plan = deregistration.build_plan()
    check = next(item for item in plan["checks"] if item["key"] == "filing")
    assert check["status"] == "warn"
    assert "2025Q4" in check["detail"]
    assert "全部历史期间" in check["label"] or "历史" in check["label"]


def test_deregistration_external_items_are_not_green():
    checks = deregistration.health_checks()
    keys = {item["key"] for item in checks}
    for key in ("tax_arrears", "invoices_cancel", "social_arrears", "housing_fund", "disability_fund", "licenses"):
        assert key in keys
        item = next(item for item in checks if item["key"] == key)
        assert item["external"] is True
        assert item["status"] == "warn"
        assert "需外部确认" in item["detail"]
