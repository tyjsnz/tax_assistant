"""发票 ↔ 银行流水自动匹配与确认入账（确定性评分，便于测试与复核）。

评分规则（总分 100）
-------------------
* **金额 45 分**：差异 ≤0.01 元 →45；≤0.5% →35；≤1% →30；≤3% →18；≤5% →8；>5% 不可匹配；
* **日期 30 分**：同日 →30；≤3 天 →25；≤7 天 →18；≤15 天（窗口）→10；超窗口不可匹配；
* **名称 25 分**：发票对方（销项取购买方、进项取销售方）与流水对方户名归一化后
  ``difflib.SequenceMatcher`` 相似度 × 25。

只匹配同方向（销项 ↔ 收入、进项 ↔ 支出），按分数降序贪心分配，一张发票/一笔流水只匹配一次；
已有「建议 / 已确认 / 已忽略」记录的组合跳过，避免重复建议。

确认入账
--------
``confirm_match`` 调用台账模块写入收入/费用台账，并用 ``ledger.journal`` 生成凭证（可选是否记账），
随后更新匹配与票据/流水状态并写审计日志；仅「建议」状态可确认，重复确认抛 ``ValueError``。
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable

from engine.money import round2
from ledger import expense_ledger, income_ledger, journal, open_items
from ledger.audit import log_user_action
from ledger.locks import ensure_open
from ledger.store import table

from ingest._common import name_similarity, now_text, parse_date

INVOICE_TABLE = "invoices"
TRANSACTION_TABLE = "bank_transactions"
MATCH_TABLE = "matches"
MATCH_TYPE = "发票-流水"

#: 金额评分档位：(差异比例上限, 分值)
_AMOUNT_TIERS: tuple[tuple[float, int], ...] = (
    (0.005, 35),
    (0.01, 30),
    (0.03, 18),
    (0.05, 8),
)


# =============================================================================
# 评分
# =============================================================================
def score_pair(
    invoice: dict[str, Any],
    transaction: dict[str, Any],
    *,
    date_window_days: int = 30,
) -> dict[str, Any]:
    """给一对「发票-流水」打分，返回 ``eligible/score/amount_diff/date_diff/name_similarity/reasons``。"""
    result: dict[str, Any] = {
        "eligible": False,
        "score": 0.0,
        "amount_diff": 0.0,
        "date_diff": 0,
        "name_similarity": 0.0,
        "reasons": [],
    }
    reasons: list[str] = result["reasons"]
    invoice_direction = str(invoice.get("direction") or "")
    transaction_direction = str(transaction.get("direction") or "")
    invoice_total = round2(invoice.get("total_inclusive"))
    is_red = invoice_total < 0
    expected_transaction_direction = {"销项": "收入", "进项": "支出"}.get(invoice_direction)
    if expected_transaction_direction is None:
        reasons.append(f"发票方向「{invoice_direction or '未知'}」无法识别，不可匹配")
        return result
    if is_red:
        # 红字发票是冲销/退款：销项红字通常对应银行支出，进项红字通常对应银行收入。
        expected_transaction_direction = "支出" if expected_transaction_direction == "收入" else "收入"
    if transaction_direction != expected_transaction_direction:
        reasons.append(
            f"方向不符：发票为{invoice_direction}{'（红字）' if is_red else ''}，流水为{transaction_direction or '未知'}"
            f"（应匹配{expected_transaction_direction}）"
        )
        return result
    reasons.append(f"方向一致：{invoice_direction}{'（红字）' if is_red else ''} ↔ {expected_transaction_direction}")

    transaction_amount = round2(transaction.get("amount"))
    amount_diff = round2(abs(abs(invoice_total) - abs(transaction_amount)))
    denominator = max(abs(invoice_total), abs(transaction_amount), 0.01)
    ratio = amount_diff / denominator
    result["amount_diff"] = amount_diff
    if amount_diff <= 0.01:
        amount_score = 45
        reasons.append("金额一致（差异 ≤0.01 元）")
    elif ratio <= 0.05:
        amount_score = next(score for limit, score in _AMOUNT_TIERS if ratio <= limit)
        reasons.append(f"金额差异 {ratio * 100:.2f}%（{amount_diff:.2f} 元），降低得分")
    else:
        reasons.append(f"金额差异 {ratio * 100:.2f}%（{amount_diff:.2f} 元）超过 5%，不可匹配")
        return result

    invoice_date = parse_date(invoice.get("invoice_date"))
    transaction_date = parse_date(transaction.get("transaction_date"))
    if not invoice_date or not transaction_date:
        reasons.append("开票日期或交易日期缺失，无法按日期窗口匹配")
        return result
    date_diff = abs((date.fromisoformat(invoice_date) - date.fromisoformat(transaction_date)).days)
    result["date_diff"] = date_diff
    if date_diff > int(date_window_days):
        reasons.append(f"日期相差 {date_diff} 天，超过匹配窗口 {date_window_days} 天，不可匹配")
        return result
    if date_diff == 0:
        date_score = 30
        reasons.append("交易日期与开票日期相同")
    elif date_diff <= 3:
        date_score = 25
        reasons.append(f"日期相差 {date_diff} 天")
    elif date_diff <= 7:
        date_score = 18
        reasons.append(f"日期相差 {date_diff} 天")
    else:
        date_score = 10
        reasons.append(f"日期相差 {date_diff} 天（在 {int(date_window_days)} 天窗口内）")

    counterparty = str(invoice.get("buyer") or "") if invoice_direction == "销项" else str(invoice.get("seller") or "")
    similarity = name_similarity(counterparty, transaction.get("counterparty"))
    result["name_similarity"] = similarity
    name_score = round(similarity * 25, 1)
    reasons.append(f"对方名称相似度 {similarity * 100:.1f}%（{name_score:.1f} 分）")

    total_score = round(amount_score + date_score + name_score, 1)
    result.update({"eligible": True, "score": total_score})
    return result


# =============================================================================
# 生成 / 查询建议
# =============================================================================
def _match_note(score_result: dict[str, Any]) -> str:
    """把评分理由压缩成匹配记录备注。"""
    return "；".join(score_result.get("reasons") or [])[:180]


def suggest_matches(*, date_window_days: int = 30, min_score: float = 60.0) -> dict[str, Any]:
    """计算并保存确定性匹配建议（贪心一对一），返回 ``created/count/candidates/summary``。"""
    invoice_table = table(INVOICE_TABLE)
    transaction_table = table(TRANSACTION_TABLE)
    match_table = table(MATCH_TABLE)
    invoices = [row for row in invoice_table.read() if str(row.get("status")) == "待匹配"]
    transactions = [row for row in transaction_table.read() if str(row.get("status")) == "待匹配"]
    existing_pairs = {
        (str(row.get("invoice_id")), str(row.get("transaction_id")))
        for row in match_table.read()
    }

    candidates: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for invoice in invoices:
        for transaction in transactions:
            if (str(invoice.get("id")), str(transaction.get("id"))) in existing_pairs:
                continue
            score_result = score_pair(invoice, transaction, date_window_days=date_window_days)
            if score_result["eligible"]:
                candidates.append((invoice, transaction, score_result))
    candidate_count = len(candidates)
    candidates.sort(
        key=lambda item: (
            -item[2]["score"],
            item[2]["amount_diff"],
            item[2]["date_diff"],
            str(item[0].get("id")),
            str(item[1].get("id")),
        )
    )
    used_invoices: set[str] = set()
    used_transactions: set[str] = set()
    created: list[dict[str, Any]] = []
    for invoice, transaction, score_result in candidates:
        score = float(score_result["score"])
        if score < min_score:
            break
        invoice_id = str(invoice.get("id"))
        transaction_id = str(transaction.get("id"))
        if invoice_id in used_invoices or transaction_id in used_transactions:
            continue
        used_invoices.add(invoice_id)
        used_transactions.add(transaction_id)
        created.append(
            match_table.append(
                {
                    "invoice_id": invoice_id,
                    "invoice_no": str(invoice.get("invoice_no") or ""),
                    "transaction_id": transaction_id,
                    "transaction_no": str(transaction.get("transaction_no") or ""),
                    "score": int(round(score)),
                    "match_type": MATCH_TYPE,
                    "status": "建议",
                    "amount_diff": score_result["amount_diff"],
                    "date_diff": int(score_result["date_diff"]),
                    "note": _match_note(score_result),
                    "confirmed_at": "",
                }
            )
        )
    return {
        "created": created,
        "count": len(created),
        "candidates": candidate_count,
        "summary": match_summary(),
    }


def list_matches(status: str | None = None) -> list[dict[str, Any]]:
    """列出匹配建议（可按状态过滤），附发票与流水摘要，按分数从高到低排序。"""
    invoice_map = {str(row.get("id")): row for row in table(INVOICE_TABLE).read()}
    transaction_map = {str(row.get("id")): row for row in table(TRANSACTION_TABLE).read()}
    status_text = str(status or "").strip()
    results: list[dict[str, Any]] = []
    for row in table(MATCH_TABLE).read():
        if status_text and str(row.get("status")) != status_text:
            continue
        invoice = invoice_map.get(str(row.get("invoice_id"))) or {}
        transaction = transaction_map.get(str(row.get("transaction_id"))) or {}
        entry = dict(row)
        entry.update(
            {
                "invoice_seller": invoice.get("seller", ""),
                "invoice_buyer": invoice.get("buyer", ""),
                "invoice_date": invoice.get("invoice_date", ""),
                "invoice_type": invoice.get("invoice_type", ""),
                "invoice_direction": invoice.get("direction", ""),
                "invoice_total": invoice.get("total_inclusive", 0.0),
                "transaction_date": transaction.get("transaction_date", ""),
                "transaction_amount": transaction.get("amount", 0.0),
                "transaction_counterparty": transaction.get("counterparty", ""),
                "transaction_summary": transaction.get("summary", ""),
                "invoice": invoice,
                "transaction": transaction,
            }
        )
        results.append(entry)
    results.sort(key=lambda item: (-float(item.get("score") or 0), str(item.get("created_at") or "")))
    return results


# =============================================================================
# 确认入账 / 忽略
# =============================================================================
def _first_text(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _guess_income_category(*texts: Any) -> str:
    """按摘要/项目名称猜测收入业务类别（软件开发/运维服务/技术服务）。"""
    text = " ".join(str(item or "") for item in texts)
    if any(keyword in text for keyword in ("软件", "开发", "系统", "平台", "定制")):
        return "软件开发"
    if any(keyword in text for keyword in ("运维", "维护", "巡检", "技术支持")):
        return "运维服务"
    return "技术服务"


def _guess_expense_category(*texts: Any) -> str:
    """按摘要/项目名称猜测费用类别（办公/差旅/软件订阅/研发材料/其他）。"""
    text = " ".join(str(item or "") for item in texts)
    if any(keyword in text for keyword in ("办公", "耗材", "用品", "设备", "家具", "打印")):
        return "办公"
    if any(keyword in text for keyword in ("差旅", "住宿", "交通", "机票", "酒店", "车费", "出差")):
        return "差旅"
    if any(keyword in text for keyword in ("软件", "云服务", "订阅", "平台使用", "会员")):
        return "软件订阅"
    if any(keyword in text for keyword in ("研发", "材料", "样机", "元件")):
        return "研发材料"
    return "其他"


def _invoice_ledger_amounts(invoice: dict[str, Any], total: float) -> tuple[float | None, float | None]:
    """从发票取不含税金额/税额；与价税合计勾稽一致才使用，否则交给台账按征收率推导。"""
    try:
        exclusive = round2(invoice.get("amount_exclusive"))
        tax = round2(invoice.get("tax_amount"))
    except Exception:  # noqa: BLE001
        return None, None
    if abs(exclusive + tax - total) <= 0.02 and (exclusive != 0 or tax != 0 or total == 0):
        return exclusive, tax
    return None, None


def _invoice_description(invoice: dict[str, Any], transaction: dict[str, Any]) -> str:
    """生成台账摘要：优先流水摘要，其次发票项目名称，最后发票类型+号码。"""
    item_name = str(invoice.get("item_name") or "").strip()
    raw_json = invoice.get("raw_json")
    if not item_name and isinstance(raw_json, dict):
        for key in ("ItemName", "项目名称", "货物或应税劳务名称", "item_name"):
            if raw_json.get(key):
                item_name = str(raw_json[key]).strip()
                break
    return _first_text(
        transaction.get("summary"),
        item_name,
        f"{invoice.get('invoice_type') or '发票'} {invoice.get('invoice_no') or ''}".strip(),
        "票据流水匹配入账",
    )


def _posted_journal(entry: dict[str, Any]) -> dict[str, Any] | None:
    """登记凭证并返回登记结果；登记失败时返回 ``None``（台账已生成，不阻塞确认）。"""
    try:
        return journal.post_entry(entry)
    except (ValueError, KeyError):
        return None


def confirm_match(match_id: str, *, post_journal: bool = True) -> dict[str, Any]:
    """确认匹配并一键入账：生成台账记录、凭证，更新状态并写审计日志。

    仅「建议」状态可确认；重复确认抛 ``ValueError``。
    """
    match_table = table(MATCH_TABLE)
    match = match_table.get(match_id)
    if match is None:
        raise KeyError(f"匹配记录不存在：{match_id}")
    status = str(match.get("status") or "")
    if status != "建议":
        raise ValueError(f"匹配记录当前状态为「{status}」，仅「建议」状态可确认入账，请勿重复确认。")
    invoice = table(INVOICE_TABLE).get(str(match.get("invoice_id")))
    transaction = table(TRANSACTION_TABLE).get(str(match.get("transaction_id")))
    if invoice is None or transaction is None:
        raise ValueError("匹配记录关联的发票或流水已不存在，无法确认入账。")
    if str(invoice.get("status") or "") == "已入账":
        raise ValueError("该发票已是「已入账」状态（可能已直接入账），请忽略这条匹配建议，避免重复入账。")
    if str(transaction.get("status") or "") == "已入账":
        raise ValueError("该银行流水已是「已入账」状态（已匹配到其他发票），请忽略这条匹配建议，避免重复入账。")

    invoice_direction = str(invoice.get("direction") or "")
    invoice_total = round2(invoice.get("total_inclusive"))
    transaction_amount = round2(transaction.get("amount"))
    is_red = invoice_total < 0
    exclusive, vat = _invoice_ledger_amounts(invoice, invoice_total)
    warnings: list[str] = []
    if is_red:
        warnings.append("红字发票金额为负数，将按红字冲销生成反向凭证。")
    if abs(abs(invoice_total) - abs(transaction_amount)) > 0.01:
        warnings.append(
            f"发票价税合计 {invoice_total:.2f} 元与流水金额 {transaction_amount:.2f} 元相差 "
            f"{abs(abs(invoice_total) - abs(transaction_amount)):.2f} 元，已按发票金额入账，请核对。"
        )
    entry_date = _first_text(invoice.get("invoice_date"), transaction.get("transaction_date"))
    ensure_open(entry_date, action="票据匹配入账")
    description = _invoice_description(invoice, transaction)

    if invoice_direction == "销项":
        kind = "income"
        income_type = "专票" if str(invoice.get("invoice_type")) == "专票" else "普票"
        record = income_ledger.add_income(
            entry_date,
            _first_text(invoice.get("buyer")),
            invoice_total,
            invoice_type=income_type,
            category=_guess_income_category(description, transaction.get("summary")),
            description=description,
            invoice_no=_first_text(invoice.get("invoice_no")),
            note="票据流水匹配入账",
            exclusive_amount=exclusive,
            vat_amount=vat,
            allow_negative=is_red,
        )
        entry = journal.build_income_entry(record)
    elif invoice_direction == "进项":
        kind = "expense"
        record = expense_ledger.add_expense(
            entry_date,
            description,
            invoice_total,
            category=_guess_expense_category(description, transaction.get("summary")),
            is_rd_related=False,
            vendor=_first_text(invoice.get("seller")),
            receipt_no=_first_text(invoice.get("invoice_no")),
            note="进项发票入账（小规模不抵扣）",
            allow_negative=is_red,
        )
        entry = journal.build_expense_entry(record)
    else:
        raise ValueError(f"发票方向「{invoice_direction}」无法识别，无法确认入账。")

    posted = _posted_journal(entry) if post_journal else None
    if post_journal and posted is None:
        warnings.append("凭证登记失败（可能凭证号冲突），台账已入账，请在凭证管理中手工补录。")

    confirmed_at = now_text()
    previous_note = str(match.get("note") or "")
    note = f"{previous_note}；确认入账 {confirmed_at}".strip("；") if previous_note else f"确认入账 {confirmed_at}"
    updated_match = match_table.update(match_id, {"status": "已确认", "confirmed_at": confirmed_at, "note": note})
    table(INVOICE_TABLE).update(str(match.get("invoice_id")), {"status": "已入账"})
    table(TRANSACTION_TABLE).update(str(match.get("transaction_id")), {"status": "已入账"})

    entry_no = (posted or {}).get("entry_no", "")
    log_user_action(
        "票据匹配入账",
        f"匹配 {match_id}：发票 {invoice.get('invoice_no') or '—'} ↔ 流水 {transaction.get('transaction_no') or '—'}，"
        f"生成{'收入' if kind == 'income' else '费用'}台账 {record.get('id') or '—'}，"
        f"金额 {invoice_total:.2f} 元，凭证 {entry_no or '（未记账）'}",
    )
    return {
        "ok": True,
        "match": updated_match,
        "ledger": {"kind": kind, "record": record},
        "journal": posted,
        "invoice_status": "已入账",
        "transaction_status": "已入账",
        "warnings": warnings,
    }


def post_invoice_direct(invoice_id: str, *, note: str = "", settlement: str = "unpaid") -> dict[str, Any]:
    """不依赖银行流水，直接把一张未入账发票生成台账与凭证。

    用于「发票查重核对 → 待生成凭证任务」里的直接处理；
    settlement=unpaid：销项记应收账款、进项记应付账款；
    settlement=paid：记银行存款。已入账/已有台账记录的发票会被拒绝，避免重复。
    """
    invoice_table = table(INVOICE_TABLE)
    invoice = invoice_table.get(str(invoice_id))
    if invoice is None:
        raise KeyError(f"发票不存在：{invoice_id}")
    if str(invoice.get("status")) == "已入账":
        raise ValueError("该发票已经是「已入账」状态，请勿重复生成凭证。")
    invoice_no = _first_text(invoice.get("invoice_no"))
    if invoice_no:
        if any(str(row.get("invoice_no")) == invoice_no for row in table("income").read()):
            raise ValueError(f"收入台账已有发票号码 {invoice_no}，请勿重复入账。")
        if any(str(row.get("receipt_no")) == invoice_no for row in table("expense").read()):
            raise ValueError(f"费用台账已有凭证号 {invoice_no}，请勿重复入账。")

    entry_date = _first_text(invoice.get("invoice_date"))
    ensure_open(entry_date, action="发票直接入账")
    description = _invoice_description(invoice, {})
    total = round2(invoice.get("total_inclusive"))
    direction = str(invoice.get("direction") or "")
    is_red = total < 0
    exclusive, vat = _invoice_ledger_amounts(invoice, total)
    warnings: list[str] = []
    if is_red:
        warnings.append("红字发票金额为负数：按红字冲销生成反向凭证，台账记录负数；不生成应收/应付未结项。")
    if direction == "销项":
        record = income_ledger.add_income(
            entry_date,
            _first_text(invoice.get("buyer")),
            total,
            invoice_type="专票" if str(invoice.get("invoice_type")) == "专票" else "普票",
            category=_guess_income_category(description),
            description=description,
            invoice_no=invoice_no,
            note="红字发票直接入账" if is_red else "发票查重任务直接入账",
            exclusive_amount=exclusive,
            vat_amount=vat,
            allow_negative=is_red,
        )
        entry = journal.build_income_entry(
            record, debit_account="银行存款" if settlement == "paid" else "应收账款"
        )
        kind = "收入"
    elif direction == "进项":
        record = expense_ledger.add_expense(
            entry_date,
            description,
            total,
            category=_guess_expense_category(description),
            is_rd_related=False,
            vendor=_first_text(invoice.get("seller")),
            receipt_no=invoice_no,
            note="红字发票直接入账（小规模不抵扣）" if is_red else "进项发票直接入账（小规模不抵扣）",
            allow_negative=is_red,
        )
        entry = journal.build_expense_entry(record, pay_method="bank" if settlement == "paid" else "credit")
        kind = "费用"
    else:
        raise ValueError(f"发票方向「{direction or '未知'}」无法识别，不能直接入账。")

    posted = _posted_journal(entry)
    if settlement != "paid" and total > 0:
        open_items.create(
            "应收" if direction == "销项" else "应付",
            date=entry_date,
            counterparty=_first_text(invoice.get("buyer") if direction == "销项" else invoice.get("seller")),
            amount=total,
            invoice_no=invoice_no,
            invoice_id=str(invoice_id),
            ledger_id=str(record.get("id") or ""),
            note="发票直接入账-未收款" if direction == "销项" else "发票直接入账-未付款",
        )
    elif settlement != "paid" and is_red:
        warnings.append("红字发票未收款不生成应收/应付；如已退款请选「已收款/已付款」，否则请与原蓝字发票/往来核对。")
    updated = invoice_table.update(str(invoice_id), {
        "status": "已入账",
        "note": (str(invoice.get("note") or "") + "；" + (note or "查重任务直接入账")).strip("；"),
    })
    # 直接入账后，之前为该发票生成的待确认匹配建议应失效，避免重复确认。
    for match in table(MATCH_TABLE).read():
        if str(match.get("invoice_id") or "") == str(invoice_id) and str(match.get("status") or "") == "建议":
            match_table = table(MATCH_TABLE)
            match_table.update(str(match.get("id")), {
                "status": "已忽略",
                "note": (str(match.get("note") or "") + "；发票已直接入账，此建议自动失效").strip("；"),
            })
    log_user_action(
        "发票直接入账",
        f"发票 {invoice_no or '—'}，{kind}台账 {record.get('id') or '—'}，金额 {total:.2f} 元，"
        f"收款状态 {'已收/已付' if settlement == 'paid' else '未收/未付'}，"
        f"凭证 {(posted or {}).get('entry_no') or '（未记账）'}",
    )
    return {
        "ok": True, "invoice": updated, "ledger": {"kind": kind, "record": record},
        "journal": posted, "settlement": settlement, "warnings": warnings,
    }


def post_invoice_direct_batch(
    invoice_ids: Iterable[str],
    *,
    settlement: str = "unpaid",
    note: str = "",
) -> dict[str, Any]:
    """批量把未入账发票直接生成台账与凭证（逐张独立，单张失败不阻塞其余）。

    settlement: paid=已收款/已付款（记银行存款）；unpaid=未收款/未付款（记应收/应付）。
    """
    if settlement not in ("paid", "unpaid"):
        raise ValueError("入账方式不合法，应为 paid 或 unpaid")
    unique_ids = list(dict.fromkeys(str(item) for item in invoice_ids if str(item or "").strip()))
    posted: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    warnings: list[str] = []
    for invoice_id in unique_ids:
        invoice = table(INVOICE_TABLE).get(invoice_id) or {}
        label = _first_text(invoice.get("invoice_no")) or invoice_id
        try:
            result = post_invoice_direct(invoice_id, note=note, settlement=settlement)
        except Exception as exc:  # noqa: BLE001 - 单张失败继续处理其余
            failures.append({"invoice_id": invoice_id, "invoice_no": label, "error": str(exc)})
            continue
        for warning in result.get("warnings") or []:
            text = str(warning)
            if text not in warnings:
                warnings.append(text)
        posted.append({"invoice_id": invoice_id, "invoice_no": label, **result})
    def _record_amount(result: dict[str, Any]) -> float:
        record = (result.get("ledger") or {}).get("record") or {}
        value = record.get("inclusive_amount")
        if value is None or value == "":
            value = record.get("amount")
        return float(value or 0.0)

    total_amount = round2(sum(_record_amount(item) for item in posted))
    log_user_action(
        "批量发票直接入账",
        f"选中 {len(unique_ids)} 张，成功 {len(posted)} 张、失败 {len(failures)} 张，"
        f"入账方式 {'已收款/已付款' if settlement == 'paid' else '未收款/未付款'}，"
        f"台账净额 {total_amount:.2f} 元",
    )
    return {
        "ok": not failures,
        "settlement": settlement,
        "requested": len(unique_ids),
        "posted": posted,
        "posted_count": len(posted),
        "failed_count": len(failures),
        "failures": failures,
        "warnings": warnings,
        "total_amount": total_amount,
    }


def _invoice_has_ledger(invoice: dict[str, Any]) -> bool:
    """发票是否已在收入/费用台账中生成记录（以发票号码对应）。"""
    invoice_no = _first_text(invoice.get("invoice_no"))
    if not invoice_no:
        return False
    if any(str(row.get("invoice_no") or "") == invoice_no for row in table("income").read()):
        return True
    if any(str(row.get("receipt_no") or "") == invoice_no for row in table("expense").read()):
        return True
    return False


def _transaction_has_ledger(transaction: dict[str, Any]) -> bool:
    """银行流水是否通过已确认匹配真正生成了台账（必须有已确认匹配 + 发票台账）。"""
    transaction_id = str(transaction.get("id") or "")
    if not transaction_id:
        return False
    for match in table(MATCH_TABLE).read():
        if str(match.get("transaction_id") or "") != transaction_id:
            continue
        if str(match.get("status") or "") != "已确认":
            continue
        invoice = table(INVOICE_TABLE).get(str(match.get("invoice_id") or ""))
        if invoice and _invoice_has_ledger(invoice):
            return True
    return False


def find_unbacked_booked() -> list[dict[str, Any]]:
    """找出「池里标记已入账，但台账没有记录」的假入账记录（可修复）。"""
    issues: list[dict[str, Any]] = []
    for invoice in table(INVOICE_TABLE).read():
        if str(invoice.get("status") or "") != "已入账":
            continue
        if _invoice_has_ledger(invoice):
            continue
        issues.append({
            "kind": "invoice",
            "id": str(invoice.get("id") or ""),
            "label": f"发票 {_first_text(invoice.get('invoice_no')) or invoice.get('id')} · "
                     f"¥{round2(invoice.get('total_inclusive')):.2f} · {_first_text(invoice.get('invoice_date'))}",
            "reason": "状态为已入账，但收入/费用台账没有对应发票号码；不会自动生成台账",
        })
    for tx in table(TRANSACTION_TABLE).read():
        if str(tx.get("status") or "") != "已入账":
            continue
        if _transaction_has_ledger(tx):
            continue
        issues.append({
            "kind": "transaction",
            "id": str(tx.get("id") or ""),
            "label": f"流水 {_first_text(tx.get('transaction_date'))} · {_first_text(tx.get('direction'))} · "
                     f"¥{round2(tx.get('amount')):.2f} · {_first_text(tx.get('counterparty'))}",
            "reason": "状态为已入账，但没有已确认匹配及对应台账；不会自动生成台账",
        })
    return issues


def reset_unbacked_booked(ids: Iterable[str] | None = None) -> dict[str, Any]:
    """把“假已入账”记录重置为待匹配，并恢复关联匹配为建议，便于重新匹配入账。"""
    wanted = {str(item) for item in ids} if ids is not None else None
    issues = [item for item in find_unbacked_booked() if wanted is None or item["id"] in wanted]
    reset = 0
    for item in issues:
        table_name = INVOICE_TABLE if item["kind"] == "invoice" else TRANSACTION_TABLE
        current = table(table_name).get(item["id"])
        if current is None:
            continue
        old_note = str(current.get("note") or "")
        note = (old_note + "；原状态已入账但台账无记录，已重置为待匹配").strip("；")
        table(table_name).update(item["id"], {"status": "待匹配", "note": note})
        reset += 1
    if issues:
        ids_set = {item["id"] for item in issues}
        for match in table(MATCH_TABLE).read():
            if str(match.get("status") or "") != "已确认":
                continue
            if str(match.get("invoice_id") or "") in ids_set or str(match.get("transaction_id") or "") in ids_set:
                table(MATCH_TABLE).update(str(match.get("id")), {"status": "建议"})
        log_user_action("修复假入账", f"重置 {reset} 条已入账但无台账记录为待匹配")
    return {"reset": reset, "items": issues}


def explain_unmatched(
    *,
    date_window_days: int = 30,
    min_score: float = 60.0,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """解释待匹配发票/流水为什么没匹配上（取最接近候选的评分理由）。"""
    invoices = [row for row in table(INVOICE_TABLE).read() if str(row.get("status") or "") == "待匹配"]
    transactions = [row for row in table(TRANSACTION_TABLE).read() if str(row.get("status") or "") == "待匹配"]
    rows: list[dict[str, Any]] = []

    def _score_best(inv: dict[str, Any], txs: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        best = None
        best_tx = None
        for tx in txs:
            result = score_pair(inv, tx, date_window_days=date_window_days)
            expected = {"销项": "收入", "进项": "支出"}.get(str(inv.get("direction") or ""))
            same_direction = str(tx.get("direction") or "") == expected
            amount_gap = abs(round2(inv.get("total_inclusive")) - round2(tx.get("amount")))
            key = (0 if same_direction else 1, amount_gap, -float(result.get("name_similarity") or 0))
            if best is None or key < best[0]:
                best = (key, result)
                best_tx = tx
        return (best[1] if best else None), best_tx

    for inv in invoices[:limit]:
        total = round2(inv.get("total_inclusive"))
        direction = _first_text(inv.get("direction"))
        counterparty = _first_text(inv.get("buyer") if direction == "销项" else inv.get("seller"))
        row: dict[str, Any] = {
            "类型": "发票",
            "记录": f"发票 {_first_text(inv.get('invoice_no')) or inv.get('id')} · {_first_text(inv.get('invoice_date'))}",
            "对方": counterparty,
            "金额": total,
            "日期": _first_text(inv.get("invoice_date")),
            "诊断": "",
        }
        if not transactions:
            row["诊断"] = "没有待匹配的银行流水；请先导入或手动录入银行流水。"
        else:
            result, tx = _score_best(inv, transactions)
            if result is None or tx is None:
                row["诊断"] = "无法评分，请检查发票/流水方向与金额。"
            elif result.get("eligible") and float(result.get("score") or 0) >= float(min_score):
                row["诊断"] = (
                    f"最接近候选为「{_first_text(tx.get('counterparty')) or '—'}」¥{round2(tx.get('amount')):.2f} "
                    f"（{_first_text(tx.get('transaction_date'))}），{result.get('score')} 分，已达到最低分；"
                    "可能是已被其他记录占用或已有忽略组合。"
                )
            elif result.get("eligible"):
                row["诊断"] = (
                    f"最高分 {result.get('score')} 分 < 最低分 {float(min_score):.0f} 分；"
                    + "；".join(result.get("reasons") or [])
                )
            else:
                row["诊断"] = "；".join(result.get("reasons") or []) or "不满足匹配条件"
        rows.append(row)

    for tx in transactions[:limit]:
        amount = round2(tx.get("amount"))
        row = {
            "类型": "银行流水",
            "记录": f"流水 {_first_text(tx.get('transaction_date'))} · {_first_text(tx.get('direction'))} · {_first_text(tx.get('counterparty'))}",
            "对方": _first_text(tx.get("counterparty")),
            "金额": amount,
            "日期": _first_text(tx.get("transaction_date")),
            "诊断": "",
        }
        if not invoices:
            row["诊断"] = "没有待匹配的发票；可先上传/手动录入发票，或按无发票流水处理（如有直接入账入口）。"
        else:
            best = None
            best_inv = None
            for inv in invoices:
                result = score_pair(inv, tx, date_window_days=date_window_days)
                gap = abs(round2(inv.get("total_inclusive")) - amount)
                expected = {"销项": "收入", "进项": "支出"}.get(str(inv.get("direction") or ""))
                key = (0 if expected == str(tx.get("direction") or "") else 1, gap, -float(result.get("name_similarity") or 0))
                if best is None or key < best[0]:
                    best = (key, result)
                    best_inv = inv
            result = best[1] if best else None
            if result is None or best_inv is None:
                row["诊断"] = "无法评分，请检查发票/流水方向与金额。"
            elif result.get("eligible") and float(result.get("score") or 0) >= float(min_score):
                row["诊断"] = (
                    f"最接近发票「{_first_text(best_inv.get('invoice_no')) or '—'}」¥{round2(best_inv.get('total_inclusive')):.2f}"
                    f"（{_first_text(best_inv.get('invoice_date'))}），{result.get('score')} 分，已达到最低分；"
                    "可能是已被其他记录占用或已有忽略组合。"
                )
            elif result.get("eligible"):
                row["诊断"] = (
                    f"最高分 {result.get('score')} 分 < 最低分 {float(min_score):.0f} 分；"
                    + "；".join(result.get("reasons") or [])
                )
            else:
                row["诊断"] = "；".join(result.get("reasons") or []) or "不满足匹配条件"
        rows.append(row)
    return rows


def ignore_match(match_id: str) -> dict[str, Any]:
    """忽略一条匹配建议（不修改发票/流水状态），写审计日志。"""
    match_table = table(MATCH_TABLE)
    match = match_table.get(match_id)
    if match is None:
        raise KeyError(f"匹配记录不存在：{match_id}")
    status = str(match.get("status") or "")
    if status != "建议":
        raise ValueError(f"匹配记录当前状态为「{status}」，仅「建议」状态可忽略。")
    updated = match_table.update(match_id, {"status": "已忽略"})
    log_user_action(
        "忽略票据匹配",
        f"匹配 {match_id}：发票 {match.get('invoice_no') or '—'} ↔ 流水 {match.get('transaction_no') or '—'}",
    )
    return {"ok": True, "match": updated, "warnings": []}


# =============================================================================
# 汇总
# =============================================================================
def match_summary() -> dict[str, Any]:
    """票据/流水/匹配池数量汇总（供驾驶舱与「票据与流水」页面指标卡）。"""
    invoices = table(INVOICE_TABLE).read()
    transactions = table(TRANSACTION_TABLE).read()
    matches = table(MATCH_TABLE).read()
    invoice_map = {str(row.get("id")): row for row in invoices}

    def _count_status(rows: list[dict[str, Any]], status: str) -> int:
        return sum(1 for row in rows if str(row.get("status")) == status)

    confirmed = [row for row in matches if str(row.get("status")) == "已确认"]
    matched_income = 0
    matched_expense = 0
    matched_income_amount = 0.0
    matched_expense_amount = 0.0
    for match in confirmed:
        invoice = invoice_map.get(str(match.get("invoice_id"))) or {}
        amount = round2(invoice.get("total_inclusive"))
        if str(invoice.get("direction")) == "销项":
            matched_income += 1
            matched_income_amount = round2(matched_income_amount + amount)
        else:
            matched_expense += 1
            matched_expense_amount = round2(matched_expense_amount + amount)

    return {
        "invoices_pending": _count_status(invoices, "待匹配"),
        "invoices_matched": sum(
            1 for row in invoices if str(row.get("status")) in ("已匹配", "已入账")
        ),
        "transactions_pending": _count_status(transactions, "待匹配"),
        "transactions_matched": sum(
            1 for row in transactions if str(row.get("status")) in ("已匹配", "已入账")
        ),
        "suggestions": _count_status(matches, "建议"),
        "confirmed": len(confirmed),
        "ignored": _count_status(matches, "已忽略"),
        "matched_income": matched_income,
        "matched_expense": matched_expense,
        "matched_income_amount": matched_income_amount,
        "matched_expense_amount": matched_expense_amount,
        "pool_total": {
            "invoices": len(invoices),
            "transactions": len(transactions),
            "matches": len(matches),
        },
        "disclaimer": "匹配与入账结果仅供参考，请核对原始票据与银行流水后确认。",
    }


__all__ = [
    "score_pair",
    "suggest_matches",
    "list_matches",
    "confirm_match",
    "post_invoice_direct_batch",
    "find_unbacked_booked",
    "reset_unbacked_booked",
    "explain_unmatched",
    "ignore_match",
    "match_summary",
]
