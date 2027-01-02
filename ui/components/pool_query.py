"""票据池 / 银行流水池的纯查询与统计（v1.71.0）。

不依赖 Streamlit，便于单元测试；页面只负责收集筛选条件、展示结果与统计。

约定：
* 空字符串 / ``None`` / ``"全部"`` 表示该条件不筛选；
* 日期区间含首尾两天；金额区间含边界；非法数字按未填写处理；
* 发票金额是票面金额（含税/不含税/税额），红字负数按负数计入，不取绝对值。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable, Mapping

from engine.money import round2

ALL = "全部"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _date_text(value: Any) -> str:
    """转为 ``YYYY-MM-DD``；空值返回空串。"""
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text[:10] if len(text) >= 10 else text


def _amount(value: Any) -> float:
    try:
        if value in (None, ""):
            return 0.0
        return round2(float(value))
    except (TypeError, ValueError):
        return 0.0


def _opt_amount(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return round2(float(value))
    except (TypeError, ValueError):
        return None


def _active(value: Any) -> str:
    text = _text(value)
    return "" if text in ("", ALL, "all", "All") else text


def _keyword_tokens(keyword: Any) -> list[str]:
    """空格分隔的多关键词按「且」匹配；中文整句不拆分。"""
    return [token.lower() for token in _text(keyword).split() if token]


def _keyword_hit(row: Mapping[str, Any], fields: Iterable[str], tokens: list[str]) -> bool:
    if not tokens:
        return True
    haystack = " ".join(_text(row.get(field)) for field in fields).lower()
    return all(token in haystack for token in tokens)


def filter_invoices(
    rows: Iterable[Mapping[str, Any]],
    *,
    keyword: str = "",
    seller: str = "",
    buyer: str = "",
    direction: str = "",
    invoice_type: str = "",
    status: str = "",
    date_from: Any = None,
    date_to: Any = None,
    amount_min: Any = None,
    amount_max: Any = None,
) -> list[dict[str, Any]]:
    """按条件筛选发票池记录。"""
    tokens = _keyword_tokens(keyword)
    seller_f = _active(seller)
    buyer_f = _active(buyer)
    direction_f = _active(direction)
    type_f = _active(invoice_type)
    status_f = _active(status)
    start = _date_text(date_from)
    end = _date_text(date_to)
    if start and end and start > end:
        start, end = end, start
    low = _opt_amount(amount_min)
    high = _opt_amount(amount_max)
    if low is not None and high is not None and low > high:
        low, high = high, low
    fields = (
        "invoice_no", "invoice_code", "seller", "buyer", "item_name", "note",
        "source_file", "direction", "invoice_type", "status",
        "amount_exclusive", "tax_amount", "total_inclusive",
    )
    result: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        if not _keyword_hit(data, fields, tokens):
            continue
        if seller_f and _text(data.get("seller")) != seller_f:
            continue
        if buyer_f and _text(data.get("buyer")) != buyer_f:
            continue
        if direction_f and _text(data.get("direction")) != direction_f:
            continue
        if type_f and _text(data.get("invoice_type")) != type_f:
            continue
        if status_f and _text(data.get("status")) != status_f:
            continue
        row_date = _date_text(data.get("invoice_date"))
        if start and (not row_date or row_date < start):
            continue
        if end and (not row_date or row_date > end):
            continue
        total = _amount(data.get("total_inclusive"))
        if low is not None and total < low:
            continue
        if high is not None and total > high:
            continue
        result.append(data)
    return result


def _invoice_bucket(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    items = list(rows)
    return {
        "count": len(items),
        "total_inclusive": round2(sum(_amount(row.get("total_inclusive")) for row in items)),
        "amount_exclusive": round2(sum(_amount(row.get("amount_exclusive")) for row in items)),
        "tax_amount": round2(sum(_amount(row.get("tax_amount")) for row in items)),
    }


def summarize_invoices(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """汇总发票张数与金额；同时给出进项/销项拆分。"""
    items = list(rows)
    result = _invoice_bucket(items)
    result["by_direction"] = {
        "进项": _invoice_bucket(row for row in items if _text(row.get("direction")) == "进项"),
        "销项": _invoice_bucket(row for row in items if _text(row.get("direction")) == "销项"),
    }
    return result


def filter_transactions(
    rows: Iterable[Mapping[str, Any]],
    *,
    keyword: str = "",
    counterparty: str = "",
    direction: str = "",
    status: str = "",
    date_from: Any = None,
    date_to: Any = None,
    amount_min: Any = None,
    amount_max: Any = None,
) -> list[dict[str, Any]]:
    """按条件筛选银行流水池记录。"""
    tokens = _keyword_tokens(keyword)
    counterparty_f = _active(counterparty)
    direction_f = _active(direction)
    status_f = _active(status)
    start = _date_text(date_from)
    end = _date_text(date_to)
    if start and end and start > end:
        start, end = end, start
    low = _opt_amount(amount_min)
    high = _opt_amount(amount_max)
    if low is not None and high is not None and low > high:
        low, high = high, low
    fields = (
        "counterparty", "summary", "transaction_no", "account_no", "source_file",
        "note", "amount", "direction", "status",
    )
    result: list[dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        if not _keyword_hit(data, fields, tokens):
            continue
        if counterparty_f and _text(data.get("counterparty")) != counterparty_f:
            continue
        if direction_f and _text(data.get("direction")) != direction_f:
            continue
        if status_f and _text(data.get("status")) != status_f:
            continue
        row_date = _date_text(data.get("transaction_date"))
        if start and (not row_date or row_date < start):
            continue
        if end and (not row_date or row_date > end):
            continue
        amount = _amount(data.get("amount"))
        if low is not None and amount < low:
            continue
        if high is not None and amount > high:
            continue
        result.append(data)
    return result


def summarize_transactions(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """汇总流水笔数、收入、支出与净额（收入 - 支出）。"""
    items = list(rows)
    income_rows = [row for row in items if _text(row.get("direction")) == "收入"]
    expense_rows = [row for row in items if _text(row.get("direction")) == "支出"]
    income = round2(sum(_amount(row.get("amount")) for row in income_rows))
    expense = round2(sum(_amount(row.get("amount")) for row in expense_rows))
    return {
        "count": len(items),
        "income": income,
        "expense": expense,
        "net": round2(income - expense),
        "by_direction": {
            "收入": {"count": len(income_rows), "amount": income},
            "支出": {"count": len(expense_rows), "amount": expense},
        },
    }


def group_invoices_by_party(rows: Iterable[Mapping[str, Any]], field: str = "seller") -> list[dict[str, Any]]:
    """按销方/购方分组汇总（当前筛选结果）；按价税合计降序。

    ``field`` 只能是 ``seller`` / ``buyer``；返回每组张数、合计金额及进项/销项拆分。
    """
    if field not in ("seller", "buyer"):
        raise ValueError("field 只能是 seller 或 buyer")
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        name = _text(row.get(field)) or "（未填写）"
        groups.setdefault(name, []).append(row)
    result: list[dict[str, Any]] = []
    for name, items in groups.items():
        bucket = _invoice_bucket(items)
        by_dir = {
            direction: _invoice_bucket(r for r in items if _text(r.get("direction")) == direction)
            for direction in ("进项", "销项")
        }
        result.append(
            {
                "name": name,
                "count": bucket["count"],
                "total_inclusive": bucket["total_inclusive"],
                "amount_exclusive": bucket["amount_exclusive"],
                "tax_amount": bucket["tax_amount"],
                "input_count": by_dir["进项"]["count"],
                "input_total": by_dir["进项"]["total_inclusive"],
                "output_count": by_dir["销项"]["count"],
                "output_total": by_dir["销项"]["total_inclusive"],
            }
        )
    result.sort(key=lambda item: (-float(item["total_inclusive"]), -int(item["count"]), str(item["name"])))
    return result


def group_transactions_by_counterparty(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """按对方户名分组汇总流水（当前筛选结果）；按收入+支出合计降序。"""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        name = _text(row.get("counterparty")) or "（未填写）"
        groups.setdefault(name, []).append(row)
    result: list[dict[str, Any]] = []
    for name, items in groups.items():
        income_rows = [row for row in items if _text(row.get("direction")) == "收入"]
        expense_rows = [row for row in items if _text(row.get("direction")) == "支出"]
        income = round2(sum(_amount(row.get("amount")) for row in income_rows))
        expense = round2(sum(_amount(row.get("amount")) for row in expense_rows))
        result.append(
            {
                "counterparty": name,
                "count": len(items),
                "income": income,
                "expense": expense,
                "net": round2(income - expense),
                "income_count": len(income_rows),
                "expense_count": len(expense_rows),
            }
        )
    result.sort(
        key=lambda item: (-(float(item["income"]) + float(item["expense"])), -int(item["count"]), str(item["counterparty"]))
    )
    return result


def distinct_values(rows: Iterable[Mapping[str, Any]], field: str) -> list[str]:
    """去重、去空、排序后的可选值。"""
    values = {_text(row.get(field)) for row in rows}
    values.discard("")
    return sorted(values)


def date_bounds(rows: Iterable[Mapping[str, Any]], field: str) -> tuple[str, str]:
    """数据中的最早/最晚日期；无有效日期返回 ``("", "")``。"""
    dates = sorted(_date_text(row.get(field)) for row in rows if _date_text(row.get(field)))
    return (dates[0], dates[-1]) if dates else ("", "")


__all__ = [
    "ALL",
    "filter_invoices",
    "summarize_invoices",
    "filter_transactions",
    "summarize_transactions",
    "group_invoices_by_party",
    "group_transactions_by_counterparty",
    "distinct_values",
    "date_bounds",
]
