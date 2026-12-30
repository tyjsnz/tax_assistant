"""增值税及附加税费计算（确定性代码，禁止 LLM 参与计算）。

适用对象：按季申报的增值税小规模纳税人（3% 征收率减按 1%，季度销售额 30 万元以下免征）。

计算口径
--------
1. 含税销售额换算为不含税销售额：``不含税 = 含税 / (1 + 1%)``。
2. 免税判定：以**全部销售额（含开具专用发票的销售额）**判断是否超过季度免税额度。
   依据按所属期间动态匹配（见 :mod:`engine.policy_params`）：
   - 2023-01-01 ~ 2025-12-31：财政部 税务总局公告2023年第19号；
   - 2026-01-01 ~ 2027-12-31：《增值税法》施行后，按财政部 税务总局公告2026年第10号第一条，
     按季申报起征点为季度销售额 30 万元（不含税）。
   可用 ``limit_basis="ordinary"`` 切换为仅以普票+未开票销售额判断（与部分简化口径一致）。
3. 免税额度内：普通发票与未开票部分免征增值税；**专用发票部分不免**，按 1% 缴纳。
4. 超过免税额度：全部销售额按 1% 缴纳，不再免税。
5. 应纳税额减征额 = 应征销售额 × (3% - 1%)，用于申报表第22栏。
   2026 年起 3% 减按 1% 仅适用于**除销售、出租不动产或者转让土地使用权之外**的应税交易
   （2026 年第 10 号公告第三条第三项第 6 目）。
6. 附加税费：城建税按地区税率 × 六税两费减半；销售额未超起征点时，教育费附加、
   地方教育附加按财税〔2016〕12号免征；超过起征点时再按 12% × 50% 计（六税两费依据
   财政部 税务总局公告2023年第12号）。
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import config
from engine.money import dec, pct, round2, yuan
from engine.policy_params import get_params

DISCLAIMER = config.DISCLAIMER


def _vat_policy_source(params: dict[str, Any]) -> str:
    """取本期间增值税优惠的核心依据（文号 + 条款 + 期间），避免硬编码文号。

    2023—2025 年引用财政部 税务总局公告2023年第19号；
    2026 年起引用增值税法 + 财政部 税务总局公告2026年第10号（第一条起征点、
    第三条第三项第 6 目减按 1%）。
    """
    items = [item for item in (params.get("policy_sources") or []) if item.get("applies_to") == "vat"]
    wanted = [
        item
        for item in items
        if "起征点" in str(item.get("title") or "") or "减按 1%" in str(item.get("title") or "")
    ] or items[:1]
    groups: dict[str, dict[str, Any]] = {}
    for item in wanted:
        source_text = str(item.get("source") or "").strip()
        match = re.search(r"\s+(第.+)$", source_text)
        base = source_text[: match.start()].strip() if match else source_text
        clause = match.group(1).strip() if match else ""
        group = groups.setdefault(
            base,
            {"clauses": [], "effective": item.get("effective_date") or "", "expiry": item.get("expiry_date") or ""},
        )
        if clause and clause not in group["clauses"]:
            group["clauses"].append(clause)
    parts: list[str] = []
    for base, info in groups.items():
        text = base
        if info["clauses"]:
            text += "（" + "、".join(info["clauses"]) + "）"
        if info["effective"]:
            text += f"：{info['effective']} 起"
            if info["expiry"] and info["expiry"] not in {"长期", ""}:
                text += f"至 {info['expiry']}"
        parts.append(text)
    return "；".join(parts) if parts else "以主管税务机关公布的最新政策为准"


def _derive_standard3_inclusive(period: str, total_inclusive: float, special_inclusive: float) -> float:
    """从发票池识别本期 3% 专票（放弃 1% 减税）的含税金额。

    小规模纳税人就某一笔收入放弃减税、按 3% 开具专票的，该笔按 3% 计算增值税；
    不能再用默认 1% 估算。仅在调用方未显式传入 ``standard3_inclusive`` 时兜底。
    """
    text = str(period or "").strip().upper()
    if not re.search(r"\d{4}Q[1-4]", text):
        return 0.0
    try:
        from engine.tax_calendar import period_range
        from ledger.store import table

        start, end = period_range(text)
        start_text, end_text = start.isoformat(), end.isoformat()
        rows = [
            row for row in table("invoices").read()
            if str(row.get("direction") or "") == "销项"
            and start_text <= str(row.get("invoice_date") or "") <= end_text
        ]
    except Exception:  # noqa: BLE001 - 引擎可在无台账环境独立运行
        return 0.0
    total = 0.0
    for row in rows:
        try:
            exclusive = float(row.get("amount_exclusive") or 0)
            tax = float(row.get("tax_amount") or 0)
            inclusive = float(row.get("total_inclusive") or 0)
        except (TypeError, ValueError):
            continue
        if abs(exclusive) < 0.005:
            continue
        if abs(abs(tax / exclusive) - 0.03) <= 0.003:
            total += inclusive
    return round2(min(max(total, 0.0), max(float(total_inclusive or 0), 0.0), max(float(special_inclusive or 0), 0.0)))


def calc_vat(
    quarterly_total_inclusive: float,
    special_invoice_inclusive: float = 0.0,
    period: str = "",
    *,
    levy_rate: float | None = None,
    exemption_limit: float | None = None,
    surtax_rate: float | None = None,
    liutax_discount: float | None = None,
    limit_basis: str = "total",
    city_maintenance_tax_rate: float | None = None,
    standard3_inclusive: float | None = None,
) -> dict[str, Any]:
    """计算季度增值税及附加税费。

    参数
    ----
    quarterly_total_inclusive : 季度含税总销售额（元）
    special_invoice_inclusive : 其中开具增值税专用发票的含税金额（元），默认 0
    period                    : 所属季度，如 ``2026Q1``，用于政策版本匹配
    levy_rate                 : 覆盖征收率（默认 1%）
    standard3_inclusive       : 其中按 3% 征收的含税金额（小规模放弃 1% 减税开具的 3% 专票）；
                                不传时尝试从本期发票池自动识别
    exemption_limit           : 覆盖季度免税额度（默认 300,000 元）
    surtax_rate               : 覆盖附加税费综合率（默认 6%，已含减半）
    liutax_discount           : 覆盖六税两费减半比例（默认 0.5）
    limit_basis               : ``total``（全部销售额，法定口径）或 ``ordinary``（仅普票+未开票）
    city_maintenance_tax_rate : 城建税税率（市区 7%、县城/镇 5%、其他 1%）；默认取当前公司地区参数，
                                教育费附加 3%、地方教育附加 2% 全国统一

    返回
    ----
    dict：含 ``vat_payable``、``vat_exempt``、``surtax``、``within_exemption_limit`` 等字段，
    以及可直接用于申报表填报的栏次数据与解释性 ``note``。
    """
    params = get_params(period)
    warnings: list[str] = list(params.get("warnings") or [])

    levy = Decimal(str(levy_rate if levy_rate is not None else params["vat_levy_rate"]))
    standard_rate = Decimal(str(params["vat_standard_rate"]))
    limit = Decimal(str(exemption_limit if exemption_limit is not None else params["vat_exemption_limit_quarter"]))
    # 城建税税率按公司所在地区取值（市区 7%/县城或镇 5%/其他 1%）；教育费附加 3%、地方教育附加 2% 全国统一
    if city_maintenance_tax_rate is None:
        try:
            city_rate_float = float(config.get_region().get("city_maintenance_tax_rate", 0.07))
        except Exception:  # noqa: BLE001 - 地区配置异常时回退市区 7%
            city_rate_float = 0.07
    else:
        city_rate_float = float(city_maintenance_tax_rate)
    if city_rate_float not in (0.07, 0.05, 0.01):
        city_rate_float = 0.07
    city_rate = Decimal(str(city_rate_float))
    education_rate = Decimal(str(config.EDUCATION_SURTAX_RATE))
    local_education_rate = Decimal(str(config.LOCAL_EDUCATION_SURTAX_RATE))
    full_surtax_rate = city_rate + education_rate + local_education_rate
    discount = Decimal(str(liutax_discount if liutax_discount is not None else params["liutax_liangfei_discount"]))
    if surtax_rate is not None:
        # 外部直接给定综合附加税率时，视为已含减半，不再二次打折
        effective_surtax_rate = Decimal(str(surtax_rate))
        discount = Decimal("1")
    else:
        effective_surtax_rate = full_surtax_rate * discount

    total_inclusive = Decimal(str(round2(quarterly_total_inclusive)))
    special_inclusive = Decimal(str(round2(special_invoice_inclusive)))
    if total_inclusive < 0 or special_inclusive < 0:
        raise ValueError("销售额不能为负数")
    if special_inclusive > total_inclusive:
        warnings.append("专票含税金额大于含税总销售额，已按总销售额封顶计算，请核对录入数据。")
        special_inclusive = total_inclusive

    divisor = Decimal("1") + levy
    # 3% 专票（放弃 1% 减税）：单独按 3% 计税，不参与 1% 减征。
    if standard3_inclusive is None:
        standard3_inclusive = (
            _derive_standard3_inclusive(period, total_inclusive, special_inclusive) if period else 0.0
        )
    waiver_inclusive = min(max(Decimal(str(round2(standard3_inclusive))), Decimal("0")), total_inclusive)
    waiver_special_inclusive = min(waiver_inclusive, special_inclusive)
    normal_total_inclusive = (total_inclusive - waiver_inclusive).quantize(Decimal("0.01"))
    normal_special_inclusive = (special_inclusive - waiver_special_inclusive).quantize(Decimal("0.01"))
    waiver_exclusive = (waiver_inclusive / (Decimal("1") + standard_rate)).quantize(Decimal("0.01"))
    waiver_special_exclusive = (waiver_special_inclusive / (Decimal("1") + standard_rate)).quantize(Decimal("0.01"))
    normal_total_exclusive = (normal_total_inclusive / divisor).quantize(Decimal("0.01"))
    normal_special_exclusive = (normal_special_inclusive / divisor).quantize(Decimal("0.01"))
    normal_ordinary_exclusive = (normal_total_exclusive - normal_special_exclusive).quantize(Decimal("0.01"))
    total_exclusive = (normal_total_exclusive + waiver_exclusive).quantize(Decimal("0.01"))
    special_exclusive = (normal_special_exclusive + waiver_special_exclusive).quantize(Decimal("0.01"))
    ordinary_exclusive = (total_exclusive - special_exclusive).quantize(Decimal("0.01"))

    # ---- 免税判定 -----------------------------------------------------------
    basis_amount = total_exclusive if limit_basis == "total" else ordinary_exclusive
    within_limit = basis_amount <= limit
    basis_label = "全部销售额（含专票）" if limit_basis == "total" else "普票+未开票销售额"

    # ---- 应纳税额 -----------------------------------------------------------
    if within_limit:
        taxable_normal = normal_special_exclusive       # 1% 专票部分不免
        exempt_sales = normal_ordinary_exclusive        # 1% 普票+未开票免征
    else:
        taxable_normal = normal_total_exclusive         # 超过额度：1% 部分全部应征
        exempt_sales = Decimal("0.00")

    vat_normal = (taxable_normal * levy).quantize(Decimal("0.01"))
    vat_waiver = (waiver_exclusive * standard_rate).quantize(Decimal("0.01"))
    vat_payable = (vat_normal + vat_waiver).quantize(Decimal("0.01"))
    vat_at_standard = ((taxable_normal * standard_rate) + vat_waiver).quantize(Decimal("0.01"))
    vat_reduction = (vat_at_standard - vat_payable).quantize(Decimal("0.01"))
    if vat_reduction < 0:
        vat_reduction = Decimal("0.00")
    taxable_sales = (taxable_normal + waiver_exclusive).quantize(Decimal("0.01"))

    # 展示口径：按 1% 计算的减免额（与规范文档示例一致）
    vat_exempt = (exempt_sales * levy).quantize(Decimal("0.01"))
    # 申报表口径：第19栏「本期免税额」= 免税销售额 × 3%
    vat_exempt_at_standard = (exempt_sales * standard_rate).quantize(Decimal("0.01"))

    # ---- 附加税费 -----------------------------------------------------------
    # 财税〔2016〕12号：按月销售额≤10万/按季≤30万的缴纳义务人，免征教育费附加、
    # 地方教育附加。销售额未超起征点时，即使专票部分要缴增值税，也只缴城建税（减半）。
    education_exempt = total_exclusive <= limit
    if vat_payable > 0:
        city_full = (vat_payable * city_rate).quantize(Decimal("0.01"))
        city_after = (city_full * discount).quantize(Decimal("0.01"))
        if education_exempt:
            edu_full = Decimal("0.00")
            edu_after = Decimal("0.00")
            local_full = Decimal("0.00")
            local_after = Decimal("0.00")
            warnings.append(
                "本期销售额未超过起征点：教育费附加、地方教育附加免征；"
                "专票部分仍需缴纳增值税及城建税（城建税按六税两费减半）。"
            )
        else:
            edu_full = (vat_payable * education_rate).quantize(Decimal("0.01"))
            edu_after = (edu_full * discount).quantize(Decimal("0.01"))
            local_full = (vat_payable * local_education_rate).quantize(Decimal("0.01"))
            local_after = (local_full * discount).quantize(Decimal("0.01"))
        surtax_full = (city_full + edu_full + local_full).quantize(Decimal("0.01"))
        surtax = (city_after + edu_after + local_after).quantize(Decimal("0.01"))
        surtax_discount = (surtax_full - surtax).quantize(Decimal("0.01"))
    else:
        surtax_full = Decimal("0.00")
        surtax = Decimal("0.00")
        surtax_discount = Decimal("0.00")
        city_after = edu_after = local_after = Decimal("0.00")

    total_tax = (vat_payable + surtax).quantize(Decimal("0.01"))

    # ---- 解释文本 -----------------------------------------------------------
    if total_inclusive == 0:
        note = "本期无销售额，可进行增值税零申报（零申报也需按期提交）。"
    elif waiver_inclusive > 0:
        parts: list[str] = []
        if normal_total_inclusive > 0:
            if within_limit:
                parts.append(
                    f"1% 征收率部分：不含税 {yuan(normal_total_exclusive)} 元 ≤ 免税额度 {yuan(limit)} 元，"
                    f"其中 1% 专票 {yuan(normal_special_exclusive)} 元应缴增值税 {yuan(vat_normal)} 元，"
                    f"1% 普票+未开票免征增值税 {yuan(vat_exempt)} 元"
                )
            else:
                parts.append(
                    f"1% 征收率部分：不含税 {yuan(normal_total_exclusive)} 元，超过免税额度，"
                    f"应缴增值税 {yuan(vat_normal)} 元"
                )
        parts.append(
            f"3% 专票（已放弃 1% 减税）含税 {yuan(waiver_inclusive)} 元，不含税 {yuan(waiver_exclusive)} 元，"
            f"按 3% 缴纳增值税 {yuan(vat_waiver)} 元，不适用 1% 减征"
        )
        note = "；".join(parts) + "。"
    elif within_limit and vat_payable == 0:
        note = (
            f"{basis_label}不含税 {yuan(exempt_sales)} 元 ≤ 免税额度 {yuan(limit)} 元，"
            f"免征增值税 {yuan(vat_exempt)} 元，附加税费同步免征。"
        )
    elif within_limit and vat_payable > 0:
        note = (
            f"{basis_label}不含税 {yuan(basis_amount)} 元 ≤ 免税额度 {yuan(limit)} 元；"
            f"其中专票不含税 {yuan(special_exclusive)} 元不免税，应缴增值税 {yuan(vat_payable)} 元，"
            f"普票+未开票部分免征增值税 {yuan(vat_exempt)} 元。"
        )
    else:
        note = (
            f"{basis_label}不含税 {yuan(basis_amount)} 元 > 免税额度 {yuan(limit)} 元，"
            f"不再享受免税，全部销售额按 {pct(levy)} 征收率缴纳增值税 {yuan(vat_payable)} 元。"
        )

    return {
        # ---- 规范文档要求的字段 ----
        "quarter": period or params["policy_start"],
        "period": period or params["policy_start"],
        "total_inclusive": round2(total_inclusive),
        "total_exclusive": round2(total_exclusive),
        "ordinary_exclusive": round2(ordinary_exclusive),
        "special_exclusive": round2(special_exclusive),
        "vat_payable": round2(vat_payable),
        "vat_exempt": round2(vat_exempt),
        "surtax": round2(surtax),
        "within_exemption_limit": bool(within_limit),
        "note": note,
        "disclaimer": DISCLAIMER,
        # ---- 扩展字段：申报表栏次与明细 ----
        "special_inclusive": round2(special_inclusive),
        "ordinary_inclusive": round2(total_inclusive - special_inclusive),
        "exemption_limit": round2(limit),
        "limit_basis": basis_label,
        "levy_rate": float(levy),
        "standard_rate": float(standard_rate),
        "vat_at_standard": round2(vat_at_standard),
        "vat_reduction": round2(vat_reduction),
        "vat_exempt_at_standard": round2(vat_exempt_at_standard),
        "standard3_inclusive": round2(waiver_inclusive),
        "standard3_exclusive": round2(waiver_exclusive),
        "standard3_tax": round2(vat_waiver),
        "normal_taxable_exclusive": round2(taxable_normal),
        "surtax_full": round2(surtax_full),
        "surtax_discount": round2(surtax_discount),
        "surtax_rate": round2(effective_surtax_rate * 100) / 100,
        "surtax_rate_full": round2(full_surtax_rate * 100) / 100,
        "city_maintenance_tax_rate": float(city_rate),
        "education_surtax_rate": float(education_rate),
        "local_education_surtax_rate": float(local_education_rate),
        "region": config.get_region(),
        "liutax_discount": float(discount),
        "education_surtax_exempt": bool(education_exempt),
        "total_tax": round2(total_tax),
        "tax_burden": (round2(total_tax / total_exclusive) if total_exclusive > 0 else 0.0),
        "policy_version": params["policy_version"],
        "policy_version_id": params["policy_version_id"],
        "policy_sources": params["policy_sources"],
        "policy_basis": params["policy_sources"],
        "vat_policy_source": _vat_policy_source(params),
        "vat_reduction_scope": params.get("vat_reduction_scope", ""),
        "vat_reduction_exclusions": params.get("vat_reduction_exclusions", []),
        "vat_threshold_per_transaction": params.get("vat_threshold_per_transaction", 0.0),
        "superseded_documents": params.get("superseded_documents", []),
        "last_verified": params["last_verified"],
        "warnings": warnings,
        # ---- 申报表栏次（小规模纳税人增值税及附加税费申报表） ----
        "return_lines": {
            "line_1_taxable_sales": round2(taxable_sales),          # 第1栏 应征增值税不含税销售额(3%征收率)
            "line_18_tax_amount": round2(vat_at_standard),          # 第18栏 应纳税额
            "line_19_tax_exempt_amount": round2(vat_exempt_at_standard),  # 第19栏 本期免税额
            "line_22_reduction": round2(vat_reduction),            # 第22栏 应纳税额减征额
            "line_24_payable": round2(vat_payable),                # 第24栏 本期应补（退）税额
            "line_10_exempt_sales": round2(exempt_sales),          # 第10栏 小微企业免税销售额
            "surtax_city": round2(city_after if vat_payable > 0 else 0),  # 城建税（地区税率，减半）
            "surtax_education": round2(edu_after if vat_payable > 0 else 0),  # 未超起征点免征
            "surtax_local_education": round2(local_after if vat_payable > 0 else 0),
        },
        "breakdown": [
            {"label": "季度含税销售额", "value": round2(total_inclusive)},
            {"label": "不含税销售额", "value": round2(total_exclusive)},
            {"label": "其中：专票不含税", "value": round2(special_exclusive)},
            {"label": "其中：普票+未开票不含税", "value": round2(ordinary_exclusive)},
            {"label": "应缴增值税", "value": round2(vat_payable)},
            {"label": "减免增值税", "value": round2(vat_exempt)},
            {"label": "其中：3%专票（放弃减税）含税", "value": round2(waiver_inclusive)},
            {"label": "其中：3%专票增值税", "value": round2(vat_waiver)},
            {"label": "应缴附加税费", "value": round2(surtax)},
            {"label": "合计应纳税费", "value": round2(total_tax)},
        ],
    }
