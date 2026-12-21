"""印花税计算（确定性代码）。

口径：印花税按合同所列金额（不含增值税）乘以适用税率；小规模纳税人享受「六税两费」
减半征收（财政部 税务总局公告2023年第12号），不含证券交易印花税。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

import config
from engine.money import pct, round2, yuan
from engine.policy_params import get_params

DISCLAIMER = config.DISCLAIMER


def calc_stamp_tax(
    contracts: Iterable[dict[str, Any]] | None = None,
    *,
    books: Iterable[dict[str, Any]] | None = None,
    small_scale: bool = True,
    liutax_discount: float | None = None,
    period: str = "",
) -> dict[str, Any]:
    """计算应缴印花税（P1-4）。

    * 合同必须确认价格口径：不含税 / 含税且未单列增值税 / 含税且已单列增值税；
      未确认 (``未确认``) 的合同不计算并给出警告。
    * 营业账簿独立台账：计税依据 = 实收资本 + 资本公积，不再混在合同金额中。
    """
    params = get_params(period)
    rates: dict[str, float] = dict(params["stamp_tax_rates"])
    discount = Decimal(str(liutax_discount if liutax_discount is not None else params["liutax_liangfei_discount"]))
    if not small_scale:
        discount = Decimal("1")

    warnings: list[str] = list(params.get("warnings") or [])
    items: list[dict[str, Any]] = []
    contract_items: list[dict[str, Any]] = []
    book_items: list[dict[str, Any]] = []
    total_before = Decimal("0.00")
    total_after = Decimal("0.00")

    def _make_item(contract_type: str, base: Decimal, rate: float, *, contract_no: str = "", counterparty: str = "", date: str = "", extra: dict[str, Any] | None = None) -> dict[str, Any]:
        tax_before = (base * Decimal(str(rate))).quantize(Decimal("0.01"))
        tax_after = (tax_before * discount).quantize(Decimal("0.01"))
        item = {
            "contract_type": contract_type,
            "contract_no": contract_no,
            "counterparty": counterparty,
            "date": date,
            "amount": round2(base),
            "rate": rate,
            "rate_text": f"{rate * 1000:.2f}‰",
            "tax_before_discount": round2(tax_before),
            "discount_amount": round2(tax_before - tax_after),
            "tax_payable": round2(tax_after),
        }
        if extra:
            item.update(extra)
        return item

    for index, contract in enumerate(contracts or [], start=1):
        contract_type = str(contract.get("contract_type") or "").strip()
        try:
            amount = Decimal(str(round2(contract.get("amount"))))
        except Exception:  # noqa: BLE001
            warnings.append(f"第 {index} 份合同金额格式不正确，已跳过。")
            continue
        if amount < 0:
            warnings.append(f"第 {index} 份合同金额为负数，已跳过。")
            continue
        if contract_type == "营业账簿":
            warnings.append(
                f"第 {index} 份合同类型为「营业账簿」：已跳过；请到「营业账簿台账」按实收资本+资本公积登记，不再混入合同台账。"
            )
            continue
        price_basis = str(contract.get("price_basis") or "未确认").strip()
        if price_basis not in {"不含税", "含税且未单列增值税", "含税且已单列增值税"}:
            warnings.append(
                f"第 {index} 份合同未确认价格口径（含税/不含税），未计算印花税；请到合同台账选择价格口径后重新计算。"
            )
            continue
        vat = Decimal(str(round2(contract.get("vat_amount") or 0)))
        tax_base = amount
        if price_basis == "含税且已单列增值税":
            if vat <= 0 or vat > amount:
                warnings.append(f"第 {index} 份合同价格为含税且已单列增值税，但增值税金额 {round2(vat)} 元无效，已跳过。")
                continue
            tax_base = amount - vat
        rate = rates.get(contract_type)
        if rate is None:
            for known, known_rate in rates.items():
                if known == "营业账簿":
                    continue
                if known and (known in contract_type or contract_type in known):
                    contract_type, rate = known, known_rate
                    break
        if rate is None:
            warnings.append(f"未知合同类型「{contract_type}」，已跳过第 {index} 份合同，请核对。")
            continue
        item = _make_item(
            contract_type, tax_base, rate,
            contract_no=str(contract.get("contract_no") or ""),
            counterparty=str(contract.get("counterparty") or ""),
            date=str(contract.get("date") or ""),
            extra={"price_basis": price_basis, "contract_amount": round2(amount), "vat_amount": round2(vat)},
        )
        contract_items.append(item)
        total_before += Decimal(str(item["tax_before_discount"]))
        total_after += Decimal(str(item["tax_payable"]))

    # 营业账簿独立台账：实收资本 + 资本公积
    book_rate = rates.get("营业账簿", 0.00025)
    for index, book in enumerate(books or [], start=1):
        paid = Decimal(str(round2(book.get("paid_in_capital") or 0)))
        reserve = Decimal(str(round2(book.get("capital_reserve") or 0)))
        if paid < 0 or reserve < 0:
            warnings.append(f"营业账簿第 {index} 条实收资本/资本公积为负数，已跳过。")
            continue
        base = paid + reserve
        if base <= 0:
            warnings.append(f"营业账簿第 {index} 条实收资本+资本公积为 0，已跳过。")
            continue
        item = _make_item(
            "营业账簿", base, book_rate, counterparty="营业账簿", date=str(book.get("year") or ""),
            extra={"source": "stamp_books", "book_year": str(book.get("year") or ""), "paid_in_capital": round2(paid), "capital_reserve": round2(reserve), "price_basis": "实收资本+资本公积"},
        )
        book_items.append(item)
        total_before += Decimal(str(item["tax_before_discount"]))
        total_after += Decimal(str(item["tax_payable"]))

    items = contract_items + book_items
    total_before_f = round2(total_before)
    total_after_f = round2(total_after)
    discount_f = round2(total_before - total_after)
    note = (
        f"共 {len(contract_items)} 份合同、{len(book_items)} 条营业账簿，计税金额合计 {yuan(sum(item['amount'] for item in items))} 元，"
        f"适用税率税额 {yuan(total_before_f)} 元；"
        + (
            f"小规模纳税人「六税两费」减半征收，减免 {yuan(discount_f)} 元，应缴印花税 {yuan(total_after_f)} 元。"
            if discount_f > 0
            else f"应缴印花税 {yuan(total_after_f)} 元。"
        )
    )
    if not items:
        note = "本期无合同或营业账簿记录（或未确认价格口径），无需缴纳印花税；请确认是否漏登记。"

    return {
        "period": period,
        "small_scale": bool(small_scale),
        "items": items,
        "contract_items": contract_items,
        "book_items": book_items,
        "total_amount": round2(sum(item["amount"] for item in items)),
        "total_before_discount": total_before_f,
        "discount_amount": discount_f,
        "total_payable": total_after_f,
        "contract_count": len(contract_items),
        "book_count": len(book_items),
        "discount_ratio": float(discount),
        "rates": {key: f"{value * 1000:.2f}‰" for key, value in rates.items()},
        "note": note,
        "warnings": warnings,
        "policy_version": params["policy_version"],
        "last_verified": params["last_verified"],
        "disclaimer": DISCLAIMER,
    }
