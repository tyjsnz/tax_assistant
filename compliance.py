"""适用性与合规门槛（P0-5）。

当前版本只支持：中国境内、小规模纳税人、按季申报增值税、已选择地区（城建税税率确定）、
不涉及销售/出租不动产或转让土地使用权（1% 优惠不适用这些项目）。
不支持的场景必须明确拦住，不能用默认税率硬算。
"""

from __future__ import annotations

from typing import Any

import config

SUPPORTED_TAXPAYER = "小规模纳税人"
SUPPORTED_LEVY_METHOD = "按季申报"
PLACEHOLDER_NAMES = {"", "某科技有限公司"}
PLACEHOLDER_CREDITS = {"", "91530000MA0000000X"}


def company_profile(company: dict[str, Any] | None = None) -> dict[str, Any]:
    company = company or config.get_company()
    blockers: list[str] = []
    warnings: list[str] = []
    taxpayer = str(company.get("taxpayer_type") or "").strip()
    levy = str(company.get("vat_levy_method") or "").strip()
    if taxpayer != SUPPORTED_TAXPAYER:
        blockers.append(
            f"当前仅支持小规模纳税人；当前企业为「{taxpayer or '未设置'}」。一般纳税人请勿使用本工具的增值税/申报结果。"
        )
    if levy != SUPPORTED_LEVY_METHOD:
        blockers.append(
            f"当前仅支持按季申报增值税；当前申报周期为「{levy or '未设置'}」。按月申报暂不支持，请勿按本表申报。"
        )
    region = config.get_region()
    province = str(company.get("province") or region.get("province") or "").strip()
    rate = region.get("city_maintenance_tax_rate")
    if not province:
        blockers.append("未设置企业所在省份/地区：无法确定城建税税率（不能默认按 7% 计算）。请到设置选择地区。")
    if rate not in (0.07, 0.05, 0.01):
        blockers.append("城建税税率未确认：请到设置选择市区（7%）/县城或镇（5%）/其他（1%）。")
    if str(company.get("name") or "").strip() in PLACEHOLDER_NAMES or str(
        company.get("unified_social_credit_code") or ""
    ).strip() in PLACEHOLDER_CREDITS:
        warnings.append("企业名称/统一社会信用代码仍是示例或为空：请先到设置填写真实信息，再导出/申报。")
    if not str(company.get("industry") or "").strip():
        warnings.append("未填写所属行业：会影响小型微利企业、研发加计扣除等资格判断。")
    return {
        "blockers": blockers,
        "warnings": warnings,
        "can_calculate": not blockers,
        "can_submit": not blockers and not warnings,
        "taxpayer_type": taxpayer,
        "vat_levy_method": levy,
        "province": province,
        "city_maintenance_tax_rate": rate,
    }


def require_vat_supported(company: dict[str, Any] | None = None) -> dict[str, Any]:
    """增值税申报/开票算税前调用；不支持的硬条件直接报错。"""
    status = company_profile(company)
    if status["blockers"]:
        raise ValueError("当前企业不满足本工具适用范围：" + "；".join(status["blockers"]))
    return status


def real_estate_warning(has_real_estate: bool) -> str | None:
    """不动产/租赁/土地使用权不适用 1% 优惠，必须提示。"""
    if has_real_estate:
        return (
            "销售/出租不动产或转让土地使用权：不适用 3% 减按 1% 优惠，可能适用 5% 征收率；"
            "本工具的申报表/开票算税不支持该情形，请咨询税务师或主管税务机关。"
        )
    return None


__all__ = ["company_profile", "require_vat_supported", "real_estate_warning"]
