"""P0-5 适用性门槛测试（v1.65）。"""

from __future__ import annotations

import pytest

from compliance import company_profile, require_vat_supported
from filing import vat_return


def _company(**patch):
    base = {
        "name": "昆明测试科技有限公司",
        "unified_social_credit_code": "91530100TEST000001",
        "taxpayer_type": "小规模纳税人",
        "vat_levy_method": "按季申报",
        "province": "云南省",
        "city": "昆明市",
        "industry": "软件和信息技术服务业",
        "region_id": "yunnan-kunming-urban",
        "city_maintenance_tax_rate": 0.07,
    }
    base.update(patch)
    return base


def test_supported_small_scale_quarterly():
    status = company_profile(_company())
    assert status["blockers"] == []
    assert status["can_calculate"] is True


def test_general_taxpayer_is_blocked(monkeypatch):
    monkeypatch.setattr("compliance.config.get_company", lambda: _company(taxpayer_type="一般纳税人"))
    with pytest.raises(ValueError, match="一般纳税人|小规模"):
        require_vat_supported()
    with pytest.raises(ValueError, match="小规模"):
        vat_return.build_vat_return("2026Q4")


def test_monthly_filing_is_blocked(monkeypatch):
    monkeypatch.setattr("compliance.config.get_company", lambda: _company(vat_levy_method="按月申报"))
    with pytest.raises(ValueError, match="按季"):
        require_vat_supported()


def test_missing_region_is_blocked(monkeypatch):
    monkeypatch.setattr("compliance.config.get_company", lambda: _company(province="", region_id=""))
    with pytest.raises(ValueError, match="地区|省份|城建税"):
        require_vat_supported()


def test_placeholder_company_warns_but_can_calculate(monkeypatch):
    monkeypatch.setattr("compliance.config.get_company", lambda: _company(name="某科技有限公司", unified_social_credit_code="91530000MA0000000X"))
    status = company_profile()
    assert status["blockers"] == []
    assert status["warnings"]
    assert status["can_submit"] is False
