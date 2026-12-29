"""发票票面税额与收入台账/凭证的一致性检查与一键修正（v1.69.6）。

背景：历史版本可能按默认 1% 拆分收入台账，而发票票面实际是 3%（专票）或其他税率。
当前版本入账会优先使用发票票面的「不含税金额/税额」；本模块用于找出**历史数据**
中收入台账或已生成凭证与发票票面不一致的记录，并可在备份后一键同步修正：
- 收入台账：不含税收入 / 增值税额；
- 对应凭证：主营业务收入 / 应交税费—应交增值税 两行金额；
- 含税金额、借方应收/银行存款不变，不修改其他台账；
- 修正前自动备份全部台账。
"""

from __future__ import annotations

from typing import Any, Iterable

from engine.money import round2
from ledger import income_ledger, journal, locks, store
from ledger.audit import log_user_action

INVOICE_TABLE = "invoices"
JOURNAL_LINES = "journal_lines"
TOLERANCE = 0.005
_INVOICE_TOTAL_TOLERANCE = 0.02


def _account_text(row: dict[str, Any]) -> str:
    return str(row.get("account") or "")


def _targets(invoice: dict[str, Any], income: dict[str, Any]) -> tuple[float, float] | None:
    """返回发票票面的（不含税金额, 税额）；金额勾稽不一致或含税金额不匹配则返回 None。"""
    try:
        exclusive = round2(invoice.get("amount_exclusive"))
        tax = round2(invoice.get("tax_amount"))
        total = round2(invoice.get("total_inclusive"))
        inclusive = round2(income.get("inclusive_amount"))
    except Exception:  # noqa: BLE001
        return None
    if abs((exclusive + tax) - total) > _INVOICE_TOTAL_TOLERANCE:
        return None
    if abs(total - inclusive) > _INVOICE_TOTAL_TOLERANCE:
        return None
    if exclusive == 0 and tax == 0 and total != 0:
        return None
    return exclusive, tax


def _journal_state(
    entry: dict[str, Any] | None,
    invoice_exclusive: float,
    invoice_tax: float,
    is_negative: bool,
) -> dict[str, Any]:
    """检查凭证中的收入/税额行是否与发票票面一致，并预计算修正后的借贷平衡。"""
    if not entry:
        return {"has_entry": False, "mismatch": False, "valid": True, "line_updates": []}
    entry_no = str(entry.get("entry_no") or "")
    rows = [row for row in store.table(JOURNAL_LINES).read() if str(row.get("entry_no") or "") == entry_no]
    revenue_rows = [row for row in rows if "主营业务收入" in _account_text(row)]
    tax_rows = [row for row in rows if "应交税费" in _account_text(row) and "应交增值税" in _account_text(row)]
    target_revenue = abs(invoice_exclusive) if is_negative else invoice_exclusive
    target_tax = abs(invoice_tax) if is_negative else invoice_tax
    if len(revenue_rows) != 1 or (target_tax != 0 and len(tax_rows) != 1):
        return {
            "has_entry": True, "entry_no": entry_no, "mismatch": False, "valid": False,
            "reason": "凭证中找不到唯一的「主营业务收入」/「应交税费—应交增值税」分录，无法自动修正",
            "line_updates": [],
        }
    if target_revenue < 0 or target_tax < 0:
        return {
            "has_entry": True, "entry_no": entry_no, "mismatch": False, "valid": False,
            "reason": "目标税额为负，凭证金额格式不支持", "line_updates": [],
        }
    updates: list[dict[str, Any]] = []
    for row in revenue_rows:
        if abs(float(row.get("amount") or 0) - target_revenue) > TOLERANCE:
            updates.append({"id": row.get("id"), "account": row.get("account"), "from": round2(row.get("amount")), "to": target_revenue})
    for row in tax_rows:
        if abs(float(row.get("amount") or 0) - target_tax) > TOLERANCE:
            updates.append({"id": row.get("id"), "account": row.get("account"), "from": round2(row.get("amount")), "to": target_tax})
    mismatch = bool(updates)
    if not mismatch:
        return {"has_entry": True, "entry_no": entry_no, "mismatch": False, "valid": True, "line_updates": []}
    # 修正后必须仍借贷平衡、且含税总额不变
    target_by_id = {str(update["id"]): update["to"] for update in updates}
    revised = [
        {**row, "amount": target_by_id.get(str(row.get("id")), round2(row.get("amount")))}
        for row in rows
    ]
    debit = round2(sum(float(r.get("amount") or 0) for r in revised if r.get("direction") == "借"))
    credit = round2(sum(float(r.get("amount") or 0) for r in revised if r.get("direction") == "贷"))
    if abs(debit - credit) > TOLERANCE:
        return {
            "has_entry": True, "entry_no": entry_no, "mismatch": True, "valid": False,
            "reason": f"修正后借贷不平衡（借 {debit:.2f} / 贷 {credit:.2f}），需人工核对",
            "line_updates": [],
        }
    journal_diff = 0.0
    for update in updates:
        if "主营业务收入" in str(update.get("account") or ""):
            journal_diff = abs(float(update.get("to") or 0) - float(update.get("from") or 0))
            break
    if not journal_diff:
        for update in updates:
            journal_diff = abs(float(update.get("to") or 0) - float(update.get("from") or 0))
            break
    return {
        "has_entry": True, "entry_no": entry_no, "mismatch": True, "valid": True,
        "line_updates": updates, "debit": debit, "credit": credit,
        "diff_amount": round2(journal_diff),
    }


def income_tax_mismatches(start: Any = None, end: Any = None) -> list[dict[str, Any]]:
    """找出发票票面税额与收入台账/凭证不一致的记录（按日期范围）。"""
    income_rows = income_ledger.list_income(start=start, end=end)
    invoices: dict[str, list[dict[str, Any]]] = {}
    for invoice in store.table(INVOICE_TABLE).read():
        number = str(invoice.get("invoice_no") or "").strip()
        if number:
            invoices.setdefault(number, []).append(invoice)
    entries = {str(e.get("source_ref") or ""): e for e in journal.list_entries() if str(e.get("source_ref") or "")}
    mismatches: list[dict[str, Any]] = []
    for income in income_rows:
        number = str(income.get("invoice_no") or "").strip()
        if not number:
            continue
        matched = None
        for candidate in invoices.get(number, []):
            if _targets(candidate, income) is not None:
                matched = candidate
                break
        if matched is None:
            continue
        invoice_exclusive, invoice_tax = _targets(matched, income)  # type: ignore[misc]
        ledger_exclusive = round2(income.get("exclusive_amount"))
        ledger_tax = round2(income.get("vat_amount"))
        inclusive = round2(income.get("inclusive_amount"))
        is_negative = inclusive < 0
        ledger_bad = (
            abs(ledger_exclusive - invoice_exclusive) > TOLERANCE
            or abs(ledger_tax - invoice_tax) > TOLERANCE
        )
        entry = entries.get(str(income.get("id") or ""))
        state = _journal_state(entry, invoice_exclusive, invoice_tax, is_negative)
        journal_bad = bool(state.get("mismatch"))
        if not ledger_bad and not journal_bad:
            continue
        kind = "台账+凭证" if ledger_bad and journal_bad else ("仅台账" if ledger_bad else "仅凭证")
        mismatches.append({
            "income_id": str(income.get("id") or ""),
            "invoice_no": number,
            "date": str(income.get("date") or ""),
            "client": str(income.get("client") or ""),
            "description": str(income.get("description") or ""),
            "inclusive_amount": inclusive,
            "ledger_exclusive": ledger_exclusive,
            "ledger_tax": ledger_tax,
            "invoice_exclusive": invoice_exclusive,
            "invoice_tax": invoice_tax,
            "diff_exclusive": round2(invoice_exclusive - ledger_exclusive),
            "diff_tax": round2(invoice_tax - ledger_tax),
            "diff_amount": round2(
                abs(invoice_exclusive - ledger_exclusive)
                if ledger_bad
                else float(state.get("diff_amount") or 0)
            ),
            "entry_no": str(state.get("entry_no") or ""),
            "ledger_bad": ledger_bad,
            "journal_bad": journal_bad,
            "journal_valid": bool(state.get("valid")),
            "journal_error": str(state.get("reason") or ""),
            "line_updates": state.get("line_updates") or [],
            "kind": kind,
        })
    mismatches.sort(key=lambda item: (item["date"], item["income_id"]))
    return mismatches


def _append_note(note: Any, extra: str) -> str:
    text = str(note or "").strip()
    if extra in text:
        return text
    return (text + "；" + extra).strip("；")


def repair_income_tax_mismatches(
    income_ids: Iterable[str] | None = None,
    *,
    create_backup: bool = True,
) -> dict[str, Any]:
    """把选中的收入台账与凭证按发票票面税额修正；修正前自动备份。"""
    selected = None if income_ids is None else {str(item) for item in income_ids}
    candidates = [item for item in income_tax_mismatches() if selected is None or item["income_id"] in selected]
    if not candidates:
        return {"ok": True, "repaired": [], "failed": [], "count": 0, "total_diff": 0.0, "backups": []}
    backups: list[str] = []
    if create_backup:
        backups = [str(path) for path in store.backup_all(tag="before_tax_repair")]
    repaired: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for item in candidates:
        income_id = item["income_id"]
        if item.get("entry_no") and not item.get("journal_valid"):
            failed.append({"income_id": income_id, "invoice_no": item["invoice_no"], "error": item.get("journal_error") or "凭证无法自动修正"})
            continue
        try:
            locks.ensure_open(item["date"], action="一键修正发票税额")
        except Exception as exc:  # noqa: BLE001
            failed.append({"income_id": income_id, "invoice_no": item["invoice_no"], "error": str(exc)})
            continue
        try:
            changed_ledger = False
            if item.get("ledger_bad"):
                income_ledger.update_income(
                    income_id,
                    {
                        "exclusive_amount": item["invoice_exclusive"],
                        "vat_amount": item["invoice_tax"],
                        "note": _append_note(
                            (income_ledger.get_income(income_id) or {}).get("note"),
                            f"按发票票面税额一键修正（不含税{item['invoice_exclusive']:.2f}/税额{item['invoice_tax']:.2f}）",
                        ),
                    },
                )
                changed_ledger = True
            changed_journal = False
            line_table = store.table(JOURNAL_LINES)
            for update in item.get("line_updates") or []:
                line_table.update(str(update["id"]), {"amount": update["to"]})
                changed_journal = True
            repaired.append({
                "income_id": income_id,
                "invoice_no": item["invoice_no"],
                "entry_no": item.get("entry_no") or "",
                "changed_ledger": changed_ledger,
                "changed_journal": changed_journal,
                "diff_amount": item["diff_amount"],
            })
        except Exception as exc:  # noqa: BLE001 - 单条失败继续，已生成的备份可恢复
            failed.append({"income_id": income_id, "invoice_no": item["invoice_no"], "error": str(exc)})
    total_diff = round2(sum(float(item.get("diff_amount") or 0) for item in repaired))
    if repaired:
        detail = "；".join(
            f"{item['income_id']}（发票{item['invoice_no']}，凭证{item['entry_no'] or '无'}，差额{item['diff_amount']:.2f}）"
            for item in repaired
        )
        log_user_action(
            "一键修正发票税额",
            f"修正 {len(repaired)} 笔，差额合计 {total_diff:.2f} 元：{detail}；修正前自动备份 {len(backups)} 个台账文件。",
        )
    return {
        "ok": not failed,
        "repaired": repaired,
        "failed": failed,
        "count": len(repaired),
        "total_diff": total_diff,
        "backups": backups,
    }


__all__ = ["income_tax_mismatches", "repair_income_tax_mismatches"]
