"""轻量经营分析：项目/客户、现金、应收应付与未分类提醒（v1.64）。

不建第二套账：只读取现有收入、费用、银行流水和应收应付，用项目标签做管理视角汇总。
"""

from __future__ import annotations

import calendar
from datetime import date
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

import config
from engine.money import round2
from ledger import expense_ledger, income_ledger, open_items, store
from storage.export_paths import export_file

RANGES = ("本月", "本季度", "本年")
UNTAGGED = "未分类"


def range_bounds(key: str, today: date | None = None) -> tuple[str, str]:
    """返回所选分析期间的完整边界（按自然月/季/年，不只到“今天”）。

    这样在月末前生成并同步的当月工资（通常日期为月末，如 12-31）也会计入
    「本年 / 本季度 / 本月」，不会出现“工资已同步但经营分析看不到”的假差异。
    """
    today = today or date.today()
    if key == "本月":
        start = today.replace(day=1)
        end = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    elif key == "本年":
        start = date(today.year, 1, 1)
        end = date(today.year, 12, 31)
    else:
        month = (today.month - 1) // 3 * 3 + 1
        start = date(today.year, month, 1)
        end_month = month + 2
        end = date(today.year, end_month, calendar.monthrange(today.year, end_month)[1])
    return start.isoformat(), end.isoformat()


def _sum(rows: list[dict[str, Any]], field: str) -> float:
    return round2(sum(float(row.get(field) or 0) for row in rows))


def build_analysis(range_key: str = "本季度", today: date | None = None) -> dict[str, Any]:
    start, end = range_bounds(range_key, today)
    income_rows = income_ledger.list_income(start=start, end=end)
    expense_rows = expense_ledger.list_expenses(start=start, end=end)
    revenue = _sum(income_rows, "exclusive_amount")
    revenue_inclusive = _sum(income_rows, "inclusive_amount")
    expense_total = _sum(expense_rows, "amount")
    profit = round2(revenue - expense_total)

    projects: dict[str, dict[str, Any]] = {}

    def bucket(name: str) -> dict[str, Any]:
        return projects.setdefault(name or UNTAGGED, {"project": name or UNTAGGED, "revenue": 0.0, "cost": 0.0, "income_count": 0, "expense_count": 0})

    for row in income_rows:
        item = bucket(str(row.get("project") or "").strip())
        item["revenue"] = round2(item["revenue"] + float(row.get("exclusive_amount") or 0))
        item["income_count"] += 1
    for row in expense_rows:
        item = bucket(str(row.get("project") or "").strip())
        item["cost"] = round2(item["cost"] + float(row.get("amount") or 0))
        item["expense_count"] += 1
    project_rows = []
    for item in projects.values():
        item["profit"] = round2(item["revenue"] - item["cost"])
        project_rows.append(item)
    project_rows.sort(key=lambda item: (item["profit"], item["revenue"]), reverse=True)

    customers: dict[str, dict[str, Any]] = {}
    for row in income_rows:
        name = str(row.get("client") or "").strip() or UNTAGGED
        item = customers.setdefault(name, {"customer": name, "revenue": 0.0, "count": 0})
        item["revenue"] = round2(item["revenue"] + float(row.get("exclusive_amount") or 0))
        item["count"] += 1
    customer_rows = sorted(customers.values(), key=lambda item: item["revenue"], reverse=True)

    txs = [row for row in store.table("bank_transactions").read() if start <= str(row.get("transaction_date") or "") <= end]
    cash_in = round2(sum(float(row.get("amount") or 0) for row in txs if str(row.get("direction")) == "收入"))
    cash_out = round2(sum(float(row.get("amount") or 0) for row in txs if str(row.get("direction")) == "支出"))
    all_txs = [row for row in store.table("bank_transactions").read() if str(row.get("transaction_date") or "") <= end]
    balance = round2(
        sum(float(row.get("amount") or 0) for row in all_txs if str(row.get("direction")) == "收入")
        - sum(float(row.get("amount") or 0) for row in all_txs if str(row.get("direction")) == "支出")
    )

    ar_items = open_items.list_open_items(kind="应收")
    ap_items = open_items.list_open_items(kind="应付")
    ar_total = round2(sum(float(i.get("amount") or 0) - float(i.get("settled_amount") or 0) for i in ar_items))
    ap_total = round2(sum(float(i.get("amount") or 0) - float(i.get("settled_amount") or 0) for i in ap_items))
    untagged_income_rows = [row for row in income_rows if not str(row.get("project") or "").strip()]
    untagged_expense_rows = [row for row in expense_rows if not str(row.get("project") or "").strip()]
    untagged_income = len(untagged_income_rows)
    untagged_expense = len(untagged_expense_rows)

    return {
        "range": range_key,
        "start": start,
        "end": end,
        "company": config.get_company(),
        "revenue": revenue,
        "revenue_inclusive": revenue_inclusive,
        "expense": expense_total,
        "profit": profit,
        "public_expense": round2(expense_total - sum(float(row.get("cost") or 0) for row in project_rows)),
        "project_rows": project_rows,
        "customer_rows": customer_rows,
        "cash": {
            "in": cash_in,
            "out": cash_out,
            "net": round2(cash_in - cash_out),
            "balance": balance,
            "count": len(txs),
        },
        "receivables": ar_items,
        "payables": ap_items,
        "ar_total": ar_total,
        "ap_total": ap_total,
        "untagged": {"income": untagged_income, "expense": untagged_expense, "total": untagged_income + untagged_expense},
        "untagged_rows": {
            "income": [
                {"id": str(r.get("id") or ""), "date": r.get("date") or "", "description": r.get("description") or "",
                 "party": r.get("client") or "", "amount": float(r.get("exclusive_amount") or 0)}
                for r in untagged_income_rows
            ],
            "expense": [
                {"id": str(r.get("id") or ""), "date": r.get("date") or "", "description": r.get("description") or "",
                 "party": r.get("vendor") or "", "amount": float(r.get("amount") or 0)}
                for r in untagged_expense_rows
            ],
        },
        "notes": [
            "项目利润只扣除打了同一项目标签的费用；未打标签的公共费用不参与项目分摊。",
            "银行余额按已导入流水累计估算，不等于银行对账单余额。",
            "收入按不含税收入；费用按含税金额（小规模纳税人进项税不能抵扣，按价税合计计入成本）；不要用含税开票收入直接减费用。",
            "工资费用需先在「员工与工资」生成工资表、确认工资凭证并同步费用台账（或补同步）后才计入；未同步的月份不会自动出现。",
            "经营分析默认期间是「本年」；也可以切换到「本季度」或「本月」，但季度/月度数据不能和全年发票/工资直接对比。",
            "分析期间按完整自然月/季/年计算：12 月 31 日的工资/凭证在 12 月内生成并同步后，经营分析就会计入，不需要等到 12 月 31 日当天。",
            "系统会自动检查发票票面税额与收入台账/凭证是否一致；发现历史差异时页面顶部会提示，并支持一键按发票票面税额修正（自动备份、同步凭证）。",
            "经营分析为管理口径，不用于纳税申报；申报口径以财务报表/申报表为准。",
        ],
        "disclaimer": config.DISCLAIMER,
    }


def export_analysis(range_key: str = "本季度", path: str | Path | None = None, today: date | None = None) -> Path:
    data = build_analysis(range_key, today)
    target = Path(path) if path else export_file(f"经营分析_{data['start']}_{data['end']}", "xlsx", period=data["end"][:7], category="报表台账")
    wb = Workbook()
    sheet = wb.active
    sheet.title = "经营概览"
    sheet.append([f"{data['company'].get('name') or ''} · 经营分析（{range_key}）"])
    sheet["A1"].font = Font(bold=True, size=14)
    sheet.append([f"期间：{data['start']} 至 {data['end']}；管理口径，不用于纳税申报"])
    sheet.append([])
    sheet.append(["项目", "金额"])
    for label, value in [
        ("不含税收入", data["revenue"]),
        ("含税收入", data["revenue_inclusive"]),
        ("费用合计", data["expense"]),
        ("经营利润（估算）", data["profit"]),
        ("现金流入", data["cash"]["in"]),
        ("现金流出", data["cash"]["out"]),
        ("现金净流入", data["cash"]["net"]),
        ("累计流水余额（估算）", data["cash"]["balance"]),
        ("应收未结", data["ar_total"]),
        ("应付未结", data["ap_total"]),
    ]:
        sheet.append([label, value])
    sheet.column_dimensions["A"].width = 30
    sheet.column_dimensions["B"].width = 20

    def add_sheet(title: str, headers: list[str], rows: list[list[Any]]) -> None:
        s = wb.create_sheet(title)
        s.append([title])
        s["A1"].font = Font(bold=True, size=13)
        s.append(headers)
        for cell in s[3 - 2] if False else s[2]:
            cell.fill = PatternFill("solid", fgColor="DDEBF7")
            cell.font = Font(bold=True)
        for row in rows:
            s.append(row)
        for col in ("A", "B", "C", "D"):
            s.column_dimensions[col].width = 22

    add_sheet("项目利润", ["项目", "收入（不含税）", "直接费用", "项目利润", "收入笔数", "费用笔数"], [
        [r["project"], r["revenue"], r["cost"], r["profit"], r["income_count"], r["expense_count"]] for r in data["project_rows"]
    ])
    add_sheet("客户收入", ["客户", "收入（不含税）", "笔数"], [[r["customer"], r["revenue"], r["count"]] for r in data["customer_rows"]])
    add_sheet("现金流", ["期间", "流入", "流出", "净额", "流水笔数", "累计余额（估算）"], [
        [f"{data['start']} ~ {data['end']}", data["cash"]["in"], data["cash"]["out"], data["cash"]["net"], data["cash"]["count"], data["cash"]["balance"]]
    ])
    add_sheet("应收应付", ["类型", "对方", "日期", "金额", "已结", "未结", "状态"], [
        [i.get("kind"), i.get("counterparty"), i.get("date"), i.get("amount"), i.get("settled_amount"),
         round2(float(i.get("amount") or 0) - float(i.get("settled_amount") or 0)), i.get("status")]
        for i in (data["receivables"] + data["payables"])
    ])
    add_sheet("未分类提醒", ["项目", "数量"], [
        ["收入未打项目标签", data["untagged"]["income"]],
        ["费用未打项目标签", data["untagged"]["expense"]],
    ] + [[note, ""] for note in data["notes"]])
    wb.save(target)
    return target


__all__ = ["RANGES", "range_bounds", "build_analysis", "export_analysis"]
