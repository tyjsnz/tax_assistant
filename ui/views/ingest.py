"""📥 票据与流水：电子发票 / 银行流水导入 → 池管理 → 自动匹配 → 确认入账。

页面职责（不实现解析 / 匹配算法，全部调用 ``ingest.*`` 后端）：
1. 上传发票（XML/OFD/PDF/电子税务局全量发票导出 XLSX，多文件）与手动录入，结果入库到发票池；
2. 银行流水：批量上传 CSV/XLSX，或手动录入单笔流水；
3. 示例数据统一在「设置 → 数据管理」加载，本页不放示例入口；
4. 自动匹配建议表（确定性评分），勾选后批量确认入账 / 忽略，并展示台账记录与凭证号；
5. 发票池 / 流水池查看、状态筛选、修改状态与备注、删除；
6. 指标卡 + 免责声明；后端模块缺失时优雅降级，绝不白屏。
"""

from __future__ import annotations

from datetime import date as _date
from typing import Any, Sequence

import pandas as pd
import streamlit as st

import config
from engine.money import round2
from ingest import invoice_reconcile, invoice_tasks, matcher as ingest_matcher
from ingest.invoice_parser import invoice_counterparty, invoice_item_name
from ledger import open_items
from ui.components import cache, formatting as F, ingest_api as IA, nav, pool_query as PQ, theme, ui

#: 结果缓存键（跨 rerun 展示上一次导入 / 确认结果）
STATE_INVOICE_RESULT = "ingest_invoice_result"
STATE_BANK_RESULT = "ingest_bank_result"
STATE_CONFIRM_RESULTS = "ingest_confirm_results"
STATE_IGNORE_RESULT = "ingest_ignore_result"
FLASH_KEY = "_ingest_flash"

STATUS_OPTIONS = ["全部", *IA.INGEST_STATUSES]
POOL_LABELS = {"invoices": "发票池", "transactions": "银行流水池"}


# =============================================================================
# 提示
# =============================================================================
def _flash(message: str, level: str = "success") -> None:
    st.session_state.setdefault(FLASH_KEY, []).append({"message": message, "level": level})


def _show_flash() -> None:
    for item in st.session_state.pop(FLASH_KEY, []) or []:
        level = item.get("level", "success")
        if level == "warning":
            st.warning(item["message"])
        elif level == "error":
            st.error(item["message"])
        else:
            st.success(item["message"])


# =============================================================================
# 数据读取（统一容错）
# =============================================================================
def _safe(func, default, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        ui.failure("票据/流水数据读取失败，请稍后重试。", exc, show_traceback=False)
        return default


def _overview() -> dict:
    return _safe(IA.overview, {})


def _invoices_by_id() -> dict[str, dict]:
    return {str(row.get("id")): row for row in _safe(IA.invoice_rows, [])}


def _transactions_by_id() -> dict[str, dict]:
    return {str(row.get("id")): row for row in _safe(IA.transaction_rows, [])}


def _pick(row: dict, *keys: str, default: Any = "") -> Any:
    """从多个可能字段名中取第一个非空值（后端摘要字段命名不完全一致）。"""
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return default


# =============================================================================
# 指标卡
# =============================================================================
def _render_metrics(overview: dict) -> None:
    ui.metric_row(
        [
            {
                "label": "待匹配发票",
                "value": f"{int(overview.get('invoices_pending') or 0)} 张",
                "icon": ":material/receipt_long:",
                "help": f"发票池共 {int(overview.get('invoices_total') or 0)} 张",
            },
            {
                "label": "待匹配流水",
                "value": f"{int(overview.get('transactions_pending') or 0)} 笔",
                "icon": ":material/account_balance:",
                "help": f"流水池共 {int(overview.get('transactions_total') or 0)} 笔",
            },
            {
                "label": "待确认建议",
                "value": f"{int(overview.get('suggestions') or 0)} 条",
                "icon": ":material/link:",
                "help": f"已确认 {int(overview.get('confirmed') or 0)} 条 · 已忽略 {int(overview.get('ignored') or 0)} 条",
            },
            {
                "label": "已入账金额",
                "value": F.fmt_money(overview.get("booked_total")),
                "icon": ":material/savings:",
                "help": f"收入 {F.fmt_money(overview.get('matched_income'))} · 支出 {F.fmt_money(overview.get('matched_expense'))}",
            },
            {
                "label": "已入账票据",
                "value": f"{int(overview.get('invoices_booked') or 0)} / {int(overview.get('transactions_booked') or 0)}",
                "icon": ":material/checklist:",
                "help": "发票已入账张数 / 流水已入账笔数",
            },
        ]
    )
    last_import = overview.get("last_import_at") or "—"
    st.caption(f"数据全部保存在本地 · 最近导入时间：{last_import}")


# =============================================================================
# 票据池工具（示例数据统一在设置 → 数据管理加载）
# =============================================================================
def _reset_pool() -> None:
    try:
        IA.reset_pool()
    except Exception as exc:  # noqa: BLE001
        ui.failure("清空票据池失败。", exc)
        return
    cache.clear()
    _flash("票据池、流水池与匹配建议已清空。", "warning")
    st.rerun()


def _render_demo_actions() -> None:
    """仅保留清空票据池；不再提供加载示例入口。"""
    with st.container(border=True):
        st.markdown("**快速开始**")
        cols = st.columns([3, 2, 5])
        with cols[0]:
            st.caption(
                "流程：上传发票 / 手动录入 → 有银行流水：自动匹配 → 确认入账；没有流水/未收款：下方「发票直接入账」→ 到「台账管理」核对。"
            )
        with cols[1]:
            if st.button("🗑️ 清空票据池", key="ingest_reset_pool", width="stretch"):
                _reset_pool()
        with cols[2]:
            st.caption(
                "想先看示例？请到「⚙️ 设置 → 💾 数据管理 → 🧪 示例数据」加载；"
                "本页不提供示例数据按钮，避免和你的真实数据混在一起。"
            )


# =============================================================================
# 导入结果展示
# =============================================================================
def _render_import_result(result: dict, *, kind: str) -> None:
    """展示最近一次导入的 saved / skipped / errors 与明细。"""
    if not isinstance(result, dict) or not result:
        return
    saved = result.get("saved")
    saved_count = len(saved) if isinstance(saved, (list, tuple)) else int(saved or 0)
    if not saved_count and isinstance(result.get("invoices"), (int, float)) and kind == "invoice":
        saved_count = int(result.get("invoices") or 0)
    if not saved_count and isinstance(result.get("transactions"), (int, float)) and kind == "bank":
        saved_count = int(result.get("transactions") or 0)
    parsed = result.get("parsed")
    parsed_count = len(parsed) if isinstance(parsed, (list, tuple)) else int(parsed or saved_count or 0)
    skipped = result.get("skipped")
    skipped_count = len(skipped) if isinstance(skipped, (list, tuple)) else int(skipped or 0)
    error_items = result.get("errors") or []
    errors_count = len(error_items) if isinstance(error_items, (list, tuple)) else int(error_items or 0)

    with st.container(border=True):
        st.markdown(f"**最近一次{'发票' if kind == 'invoice' else '流水'}导入结果**")
        ui.metric_row(
            [
                {"label": "解析记录", "value": f"{parsed_count}"},
                {"label": "成功入库", "value": f"{saved_count}"},
                {"label": "重复跳过", "value": f"{skipped_count}"},
                {"label": "文件错误", "value": f"{errors_count}"},
            ],
            columns=4,
        )
        by_format = result.get("by_format") or {}
        if by_format:
            st.caption("按来源格式：" + " · ".join(f"{key} {value}" for key, value in by_format.items()))

        if isinstance(saved, (list, tuple)) and saved:
            rows = []
            for record in saved:
                if not isinstance(record, dict):
                    continue
                rows.append(
                    {
                        "发票号码" if kind == "invoice" else "交易流水号":
                            record.get("invoice_no") if kind == "invoice" else record.get("transaction_no"),
                        "日期": record.get("invoice_date") if kind == "invoice" else record.get("transaction_date"),
                        "方向": record.get("direction"),
                        "类型" if kind == "invoice" else "摘要":
                            record.get("invoice_type") if kind == "invoice" else record.get("summary"),
                        "对方": (invoice_counterparty(record) or record.get("seller") or "") if kind == "invoice" else record.get("counterparty"),
                        "金额": F.fmt_money(
                            record.get("total_inclusive") if kind == "invoice" else record.get("amount")
                        ),
                        "状态": record.get("status"),
                    }
                )
            if rows:
                st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

        if isinstance(skipped, (list, tuple)) and skipped:
            with st.expander(f"跳过的记录（{len(skipped)} 条）", expanded=False):
                for item in skipped[:30]:
                    if isinstance(item, dict):
                        st.caption(f"{item.get('reason') or '重复'}：{item.get('invoice') or item.get('transaction')}")
                    else:
                        st.caption(str(item))

        if error_items:
            with st.expander(f"文件错误 / 提示（{errors_count} 条）", expanded=True):
                for item in error_items[:30] if isinstance(error_items, (list, tuple)) else []:
                    if isinstance(item, dict):
                        st.warning(f"{item.get('file') or '文件'}：{item.get('error') or '解析失败'}")
                    else:
                        st.warning(str(item))


# =============================================================================
# 发票上传 / 手动录入
# =============================================================================
def _import_invoices(uploaded: list[Any]) -> None:
    if not uploaded:
        st.warning("请先选择发票文件。")
        return
    try:
        with st.spinner("正在解析发票文件…"):
            result = IA.import_invoice_files(uploaded, auto_match=False)
    except Exception as exc:  # noqa: BLE001
        ui.failure("发票解析入库失败，请检查文件格式（XML/OFD/PDF/电子税务局导出 XLSX）。", exc)
        return
    st.session_state[STATE_INVOICE_RESULT] = result
    cache.clear()
    saved = result.get("saved")
    saved_count = len(saved) if isinstance(saved, (list, tuple)) else int(saved or 0)
    skipped_count = len(result.get("skipped_details") or []) or int(result.get("skipped") or 0)
    message = f"发票解析完成：入库 {saved_count} 张"
    if skipped_count:
        message += f"；跳过重复/已存在 {skipped_count} 张（按票号严格去重，不会重复导入）"
    message += "；可点击「🔎 自动匹配」生成匹配建议。"
    _flash(message)
    st.rerun()


def _manual_invoice_form() -> None:
    """手动录入发票表单。"""
    with st.form("ingest_manual_invoice_form", clear_on_submit=True):
        st.caption(
            "OCR/PDF 无法识别时可手动录入；小规模纳税人进项发票不抵扣，仅作费用凭证。"
            "不含税金额与税额可留空（0），匹配只使用价税合计与票面信息。"
        )
        cols = st.columns(3)
        with cols[0]:
            invoice_no = st.text_input("发票号码", key="ingest_manual_no", placeholder="如 26530100000012345678")
            invoice_date = st.date_input("开票日期", value=config.today(), key="ingest_manual_date")
            invoice_type = st.selectbox("发票类型", IA.INVOICE_KINDS, index=1, key="ingest_manual_type")
        with cols[1]:
            total_inclusive = st.number_input(
                "价税合计（元）", min_value=0.0, step=100.0, format="%.2f", key="ingest_manual_total"
            )
            amount_exclusive = st.number_input(
                "不含税金额（元，可留 0 自动推算）", min_value=0.0, step=100.0, format="%.2f",
                key="ingest_manual_exclusive",
            )
            tax_amount = st.number_input(
                "税额（元，可留 0 自动推算）", min_value=0.0, step=10.0, format="%.2f", key="ingest_manual_tax"
            )
        with cols[2]:
            direction = st.selectbox("发票方向", IA.INVOICE_DIRECTIONS, index=0, key="ingest_manual_direction")
            seller = st.text_input("销售方", key="ingest_manual_seller")
            buyer = st.text_input("购买方", key="ingest_manual_buyer")
        note = st.text_input("备注", key="ingest_manual_note")
        submitted = st.form_submit_button("保存发票到发票池", type="primary", width="stretch")
    if not submitted:
        return
    if not IA.manual_invoice_ready():
        st.warning("后端 ingest 模块尚未就绪，暂时无法保存手动录入的发票。")
        return
    if total_inclusive <= 0 and amount_exclusive <= 0:
        st.error("请填写价税合计或不含税金额（必须大于 0）。")
        return
    payload = {
        "invoice_no": invoice_no.strip(),
        "invoice_date": invoice_date.isoformat(),
        "invoice_type": invoice_type,
        "direction": direction,
        "seller": seller.strip(),
        "buyer": buyer.strip(),
        "total_inclusive": float(total_inclusive),
        "amount_exclusive": float(amount_exclusive),
        "tax_amount": float(tax_amount),
        "note": note.strip(),
        "source_format": "手动",
    }
    try:
        record = IA.add_manual_invoice(payload)
    except Exception as exc:  # noqa: BLE001
        ui.failure("保存发票失败，请检查填写内容。", exc)
        return
    cache.clear()
    _flash(f"已手动录入发票 {record.get('invoice_no') or record.get('id') or ''}，状态「待匹配」。")
    st.rerun()


def _render_invoice_upload() -> None:
    ui.section(
        "🧾 上传发票",
        "支持数电票 XML / OFD / PDF，也支持电子税务局「全量发票查询」导出的 XLSX，多文件一次导入；"
        "解析后进入发票池，状态为「待匹配」。重复票号严格跳过，不会重复导入。",
    )
    uploaded = st.file_uploader(
        "上传发票文件（可多选：XML / OFD / PDF / 电子税务局导出 XLSX）",
        type=["xml", "ofd", "pdf", "xlsx"],
        accept_multiple_files=True,
        key="ingest_invoice_upload",
        label_visibility="collapsed",
        help=(
            "数电票 XML 识别最准确；PDF 需要本地可提取文本；"
            "电子税务局「全量发票查询 → 导出」的 XLSX 请直接上传（支持发票基础信息/信息汇总表）。"
            "图片型 PDF 建议手动录入。"
        ),
    )
    cols = st.columns([2, 2, 4])
    with cols[0]:
        if st.button(
            "📥 解析并入库",
            key="ingest_invoice_import",
            type="primary",
            width="stretch",
            disabled=not uploaded or not IA.invoice_import_ready(),
        ):
            if uploaded:
                _import_invoices(list(uploaded))
    with cols[1]:
        st.caption(f"已选择 {len(uploaded)} 个文件" if uploaded else "尚未选择文件")
    with cols[2]:
        if not IA.invoice_import_ready():
            st.caption("后端 ingest 模块就绪后可解析入库。")

    result = st.session_state.get(STATE_INVOICE_RESULT)
    if result:
        _render_import_result(result, kind="invoice")

    with st.expander("➕ 手动录入发票", expanded=False):
        _manual_invoice_form()


# =============================================================================
# 银行流水上传
# =============================================================================
def _import_bank(uploaded, mapping: dict[str, str] | None, account_no: str) -> None:
    if uploaded is None:
        st.warning("请先选择银行流水文件。")
        return
    try:
        with st.spinner("正在解析银行流水…"):
            result = IA.import_bank_files(
                [(uploaded.name, uploaded.getvalue())],
                mapping=mapping,
                account_no=account_no.strip(),
                auto_match=False,
            )
    except Exception as exc:  # noqa: BLE001
        ui.failure("银行流水导入失败，请检查文件格式或列映射。", exc)
        return
    st.session_state[STATE_BANK_RESULT] = result
    cache.clear()
    saved = result.get("saved")
    saved_count = len(saved) if isinstance(saved, (list, tuple)) else int(saved or 0)
    if not saved_count and isinstance(result.get("transactions"), (int, float)):
        saved_count = int(result.get("transactions") or 0)
    _flash(f"银行流水导入完成：入库 {saved_count} 笔；可点击「🔎 自动匹配」。")
    st.rerun()


def _manual_transaction_form() -> None:
    """手动录入单笔银行流水，免去为一条记录重导 CSV/XLSX。"""
    with st.form("ingest_manual_bank_form", clear_on_submit=True):
        st.caption(
            "只有当天一笔/几笔流水时，直接在这里录入即可，不用生成 CSV/XLSX。"
            "保存后进入「银行流水池」，状态为「待匹配」，仍可在下方匹配或确认入账。"
        )
        cols = st.columns(3)
        with cols[0]:
            tx_date = st.date_input("交易日期", value=config.today(), key="ingest_manual_bank_date")
            tx_direction = st.selectbox("收支方向", ["收入", "支出"], key="ingest_manual_bank_direction")
            tx_amount = st.number_input(
                "金额（元）", min_value=0.0, step=100.0, format="%.2f", key="ingest_manual_bank_amount"
            )
        with cols[1]:
            counterparty = st.text_input(
                "对方户名", key="ingest_manual_bank_counterparty", placeholder="如：云图科技 / 税务局"
            )
            summary = st.text_input(
                "摘要", key="ingest_manual_bank_summary", placeholder="如：技术服务费 / 办公用品 / 税款"
            )
            tx_no = st.text_input(
                "银行流水号（可选）", key="ingest_manual_bank_no",
                placeholder="有则填，用于防重复；没有可留空",
            )
        with cols[2]:
            account_no = st.text_input(
                "银行账号（可选）", key="ingest_manual_bank_account", placeholder="如 6222 **** 1234"
            )
            balance = st.number_input(
                "账户余额（可选）", min_value=0.0, step=100.0, format="%.2f", key="ingest_manual_bank_balance"
            )
            note = st.text_input("备注", key="ingest_manual_bank_note")
        submitted = st.form_submit_button("保存流水到流水池", type="primary", width="stretch")
    if not submitted:
        return
    if not IA.manual_transaction_ready():
        st.warning("后端银行流水模块尚未就绪，暂时无法保存手动录入的流水。")
        return
    if tx_amount <= 0:
        st.error("金额必须大于 0。")
        return
    payload = {
        "transaction_date": tx_date.isoformat(),
        "direction": tx_direction,
        "amount": float(tx_amount),
        "counterparty": counterparty.strip(),
        "summary": summary.strip(),
        "transaction_no": tx_no.strip(),
        "account_no": account_no.strip(),
        "balance": float(balance),
        "note": note.strip(),
    }
    try:
        record = IA.add_manual_transaction(payload)
    except Exception as exc:  # noqa: BLE001
        ui.failure("保存流水失败，请检查填写内容。", exc)
        return
    cache.clear()
    _flash(
        f"已手动录入银行流水：{record.get('transaction_date')} · {record.get('direction')} "
        f"¥{float(record.get('amount') or 0):,.2f}，状态「待匹配」。"
    )
    st.rerun()


def _render_bank_upload() -> None:
    ui.section(
        "🏦 银行流水：导入或手动录入",
        "少量流水（例如当天只有一笔进账/出账）可在下方手动录入；批量流水再上传 CSV / XLSX。"
        "银行流水是银行账户的收付记录，不等同于收入/费用台账。",
    )
    with st.expander("❓ 银行流水和收入/费用台账有什么区别？", expanded=False):
        st.markdown(
            "- **银行流水**：银行账户里实际发生的收付款，是「钱有没有到账」的记录；\n"
            "- **收入/费用台账**：按业务确认的收入和成本费用，是「税怎么算」的记录；\n"
            "- 一张发票 + 一笔流水匹配确认后，系统会生成收入/费用台账和凭证；\n"
            "- 没有发票或暂未匹配的流水，可以在「银行流水池」勾选确认/直接入账（按页面提示）；\n"
            "- 因此：少量流水可直接手动录入，不用每次重新导入 CSV/XLSX；批量导入仍用上传。"
        )
    uploaded = st.file_uploader(
        "上传银行流水文件（CSV / XLSX）",
        type=["csv", "xlsx", "xls"],
        key="ingest_bank_upload",
        label_visibility="collapsed",
    )
    account_no = st.text_input(
        "银行账号（可选）",
        key="ingest_bank_account",
        placeholder="用于标记流水归属，如 6222 **** 1234",
    )

    mapping: dict[str, str] | None = None
    if uploaded is not None:
        preview = _safe(IA.bank_preview, {"ok": False, "headers": [], "columns": {}, "errors": ["预览失败"]}, uploaded.getvalue(), uploaded.name) or {}
        headers = preview.get("headers") or []
        detected = preview.get("columns") or {}
        for message in preview.get("errors") or []:
            st.warning(message)
        if headers:
            st.caption("识别到表头：" + " ｜ ".join(str(header) for header in headers[:12]))
            detected_frame = pd.DataFrame(
                [
                    {
                        "标准列": IA.BANK_COLUMN_LABELS.get(key, key),
                        "自动识别的原始列": detected.get(key) or "（未识别）",
                    }
                    for key in IA.BANK_COLUMN_LABELS
                ]
            )
            with st.expander("🔧 高级列映射", expanded=not detected.get("date")):
                use_custom = st.toggle(
                    "使用自定义列映射覆盖自动识别",
                    value=False,
                    key="ingest_bank_custom",
                    help="一般无需开启；当自动识别错误或为空时，逐列选择原始表头。",
                )
                if use_custom:
                    selected: dict[str, str] = {}
                    header_options = ["（不映射）", *headers]
                    map_cols = st.columns(3)
                    for index, (key, label) in enumerate(IA.BANK_COLUMN_LABELS.items()):
                        with map_cols[index % 3]:
                            default = detected.get(key) or "（不映射）"
                            default_index = header_options.index(default) if default in header_options else 0
                            chosen = st.selectbox(
                                f"{label}（{key}）",
                                header_options,
                                index=default_index,
                                key=f"ingest_map_{key}",
                            )
                            if chosen != "（不映射）":
                                selected[key] = chosen
                    mapping = selected
                else:
                    st.dataframe(detected_frame, hide_index=True, width="stretch")

    cols = st.columns([2, 2, 5])
    with cols[0]:
        if st.button(
            "📥 导入流水",
            key="ingest_bank_import",
            type="primary",
            width="stretch",
            disabled=uploaded is None or not IA.bank_import_ready(),
        ):
            _import_bank(uploaded, mapping, account_no)
    with cols[1]:
        st.caption("导入后进入流水池「待匹配」。")

    result = st.session_state.get(STATE_BANK_RESULT)
    if result:
        _render_import_result(result, kind="bank")

    with st.expander("➕ 手动录入单笔银行流水（不用 CSV/XLSX）", expanded=False):
        _manual_transaction_form()


# =============================================================================
# 自动匹配
# =============================================================================
def _match_view(match: dict, invoice_map: dict[str, dict], transaction_map: dict[str, dict]) -> dict:
    """把匹配记录整理成建议表一行（兼容后端摘要字段命名差异）。"""
    invoice = invoice_map.get(str(match.get("invoice_id"))) or {}
    transaction = transaction_map.get(str(match.get("transaction_id"))) or {}
    direction = _pick(invoice, "direction") or _pick(match, "invoice_direction", "direction")
    if direction == "销项":
        invoice_counterparty = _pick(invoice, "buyer") or _pick(match, "buyer", "seller")
    else:
        invoice_counterparty = _pick(invoice, "seller") or _pick(match, "seller", "buyer")
    return {
        "匹配编号": str(match.get("id") or ""),
        "匹配分": round(float(match.get("score") or 0), 1),
        "方向": direction or "—",
        "发票号码": _pick(invoice, "invoice_no") or _pick(match, "invoice_no"),
        "发票对方": invoice_counterparty or "—",
        "发票日期": _pick(invoice, "invoice_date") or _pick(match, "invoice_date"),
        "发票类型": _pick(invoice, "invoice_type") or _pick(match, "invoice_type"),
        "发票项目": invoice_item_name(invoice) or "—",
        "发票价税合计": F.to_float(_pick(invoice, "total_inclusive") or _pick(match, "total_inclusive", "invoice_total")),
        "流水日期": _pick(transaction, "transaction_date") or _pick(match, "transaction_date", "date"),
        "流水对方": _pick(transaction, "counterparty") or _pick(match, "counterparty"),
        "流水金额": F.to_float(_pick(transaction, "amount") or _pick(match, "transaction_amount", "amount")),
        "金额差": F.to_float(match.get("amount_diff")),
        "日期差(天)": int(match.get("date_diff") or 0),
        "摘要": _pick(transaction, "summary") or _pick(match, "summary"),
    }


def _run_suggest_matches(date_window: int, min_score: float) -> None:
    try:
        with st.spinner("正在计算匹配建议…"):
            result = IA.suggest_matches(date_window_days=int(date_window), min_score=float(min_score))
    except Exception as exc:  # noqa: BLE001
        ui.failure("自动匹配失败，请确认已导入发票与流水。", exc)
        return
    cache.clear()
    created = result.get("created")
    created_count = len(created) if isinstance(created, (list, tuple)) else int(result.get("count") or 0)
    _flash(f"自动匹配完成：生成 {created_count} 条建议（候选 {int(result.get('candidates') or 0)} 对）。")
    st.rerun()


def _confirm_selected(match_ids: Sequence[str]) -> None:
    outcomes: list[dict] = []
    for match_id in match_ids:
        try:
            outcome = IA.confirm_match(str(match_id))
        except Exception as exc:  # noqa: BLE001
            outcomes.append({"ok": False, "match_id": match_id, "error": str(exc)})
            continue
        outcomes.append({"ok": bool(outcome.get("ok", True)), **outcome, "match_id": match_id})
    st.session_state[STATE_CONFIRM_RESULTS] = outcomes
    cache.clear()
    success = sum(1 for outcome in outcomes if outcome.get("ok"))
    failed = len(outcomes) - success
    if failed:
        _flash(f"确认入账完成：成功 {success} 条，失败 {failed} 条（详见结果表）。", "warning")
    else:
        _flash(f"确认入账完成：{success} 条匹配已生成台账与凭证，请到「台账管理」核对。")
    st.rerun()


def _ignore_selected(match_ids: Sequence[str]) -> None:
    ignored = 0
    errors: list[str] = []
    for match_id in match_ids:
        try:
            IA.ignore_match(str(match_id))
            ignored += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{match_id}: {exc}")
    st.session_state[STATE_IGNORE_RESULT] = {"ignored": ignored, "errors": errors}
    cache.clear()
    if errors:
        _flash(f"已忽略 {ignored} 条，失败 {len(errors)} 条。", "warning")
    else:
        _flash(f"已忽略 {ignored} 条匹配建议（不修改发票/流水状态与台账）。")
    st.rerun()


def _render_confirm_results() -> None:
    results = st.session_state.get(STATE_CONFIRM_RESULTS)
    if not results:
        return
    with st.container(border=True):
        st.markdown("**最近一次确认入账结果**")
        rows = []
        for outcome in results:
            ledger_info = outcome.get("ledger") or {}
            record = ledger_info.get("record") or {}
            journal = outcome.get("journal") or {}
            kind = ledger_info.get("kind") or ""
            rows.append(
                {
                    "结果": "✅ 成功" if outcome.get("ok") else "❌ 失败",
                    "台账类型": "收入" if kind == "income" else ("费用" if kind == "expense" else "—"),
                    "台账编号": record.get("id") or "—",
                    "凭证号": journal.get("entry_no") or "—",
                    "匹配编号": outcome.get("match_id") or "",
                    "提示": "；".join(outcome.get("warnings") or []) or outcome.get("error") or "",
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        success = sum(1 for outcome in results if outcome.get("ok"))
        st.caption(f"成功 {success} 条 · 失败 {len(results) - success} 条 · 台账与凭证可在「台账管理」页查看。")
        cols = st.columns([1, 1, 3])
        with cols[0]:
            if st.button("📒 去台账管理查看", key="ingest_goto_ledger", width="stretch"):
                nav.goto(nav.PAGE_LEDGER)
        with cols[1]:
            if st.button("清除结果", key="ingest_clear_confirm", width="stretch"):
                st.session_state.pop(STATE_CONFIRM_RESULTS, None)
                st.rerun()

    ignore_result = st.session_state.get(STATE_IGNORE_RESULT)
    if ignore_result:
        st.caption(
            f"最近忽略：{int(ignore_result.get('ignored') or 0)} 条"
            + (f"（失败 {len(ignore_result.get('errors') or [])} 条）" if ignore_result.get("errors") else "")
        )


def _render_unbacked_banner() -> None:
    """发现「假入账」：池状态已入账，但台账没有记录。"""
    issues = _safe(IA.find_unbacked_booked, []) or []
    if not issues:
        return
    st.warning(
        f"发现 {len(issues)} 条记录标记为「已入账」，但台账里没有对应的收入/费用记录——"
        "它们并没有真正入账，只是在池里显示为已入账。",
        icon="🚨",
    )
    with st.expander("查看并修复这些异常记录", expanded=True):
        st.dataframe(
            pd.DataFrame([
                {"类型": "发票" if item.get("kind") == "invoice" else "银行流水",
                 "记录": item.get("label"), "原因": item.get("reason")}
                for item in issues
            ]),
            hide_index=True, width="stretch",
        )
        st.markdown(
            "**怎么修复：** 点下面按钮重置为「待匹配」→ 回到「🔗 自动匹配」→ 勾选建议 →「✅ 确认勾选并入账」。\n"
            "**请记住：** 在票据池/流水池里把状态改成「已入账」只会改一个标签，不会写台账、不会生成凭证；"
            "入账必须走「确认入账」或发票归集的「直接生成凭证」。"
        )
        if st.button("↩️ 一键重置这些异常记录为待匹配", key="ingest_reset_unbacked", type="primary", width="content"):
            try:
                result = IA.reset_unbacked_booked()
            except Exception as exc:  # noqa: BLE001
                ui.failure("重置异常记录失败。", exc)
            else:
                cache.clear()
                _flash(f"已重置 {int(result.get('reset') or 0)} 条异常记录为「待匹配」，请重新自动匹配并入账。")
                st.rerun()


def _render_match_diagnostics(date_window: float, min_score: float) -> None:
    """待匹配记录诊断：为什么没匹配上。"""
    pending_invoices = _safe(IA.invoice_rows, [], "待匹配") or []
    pending_tx = _safe(IA.transaction_rows, [], "待匹配") or []
    if not pending_invoices and not pending_tx:
        return
    with st.expander(
        f"🔎 为什么没匹配上？（待匹配：发票 {len(pending_invoices)} 张 / 流水 {len(pending_tx)} 笔）",
        expanded=not bool(_safe(IA.list_matches, [], status="建议") or []),
    ):
        diagnostics = _safe(
            IA.explain_unmatched, [],
            date_window_days=int(date_window), min_score=float(min_score), limit=10,
        ) or []
        if diagnostics:
            st.dataframe(
                pd.DataFrame(diagnostics),
                hide_index=True, width="stretch",
                column_config={"金额": st.column_config.NumberColumn("金额", format="¥%.2f")},
            )
        else:
            st.caption("暂无待匹配记录，或后端诊断不可用。")
        st.caption(
            "常见原因：① 发票日期与到账日期相差超过窗口（默认 30 天，可在上方调大，最大 90 天）；"
            "② 方向不一致（销项↔收入、进项↔支出）；③ 对方名称差异大；④ 金额差超过 5%；⑤ 已有忽略/已确认记录占用。"
            "匹配需要「同方向 + 金额差≤5% + 日期在窗口内 + 总分≥最低分」。"
        )


def _render_matching() -> None:
    ui.section(
        "🔗 自动匹配",
        "按「同方向 + 金额 + 日期 + 对方名称」确定性评分（0-100），贪心一一分配；"
        "确认后自动生成收入/费用台账与记账凭证。",
    )
    st.warning(
        "自动匹配只做本地规则匹配，不做税局发票真伪查验；请到全国增值税发票查验平台/电子税务局核验发票。"
        "银行流水与发票金额不一致（部分收款/部分付款）不会自动匹配；请使用发票直接入账生成应收/应付，再到「应收/应付登记」做收款/付款。",
        icon="⚠️",
    )
    control = st.columns([2, 2, 2, 4])
    with control[0]:
        date_window = st.number_input(
            "日期窗口（天）", min_value=0, max_value=90, value=IA.DEFAULT_DATE_WINDOW, step=1,
            key="ingest_match_days",
        )
    with control[1]:
        min_score = st.number_input(
            "最低匹配分", min_value=0.0, max_value=100.0, value=IA.DEFAULT_MIN_SCORE, step=5.0,
            key="ingest_match_min",
        )
    with control[2]:
        if st.button(
            "🔎 自动匹配",
            key="ingest_run_match",
            type="primary",
            width="stretch",
            disabled=not IA.match_ready(),
        ):
            _run_suggest_matches(date_window, min_score)
    with control[3]:
        st.caption("已存在建议/已确认/已忽略的发票-流水组合不会被重复生成。")
    st.caption("日期窗口默认 30 天：发票日期与到账/付款日期可能相隔数周（如 18 天），跨月或账期长时请调大窗口；最大 90 天。")

    try:
        suggestions = IA.list_matches(status="建议")
    except Exception as exc:  # noqa: BLE001
        ui.failure("读取匹配建议失败。", exc, show_traceback=False)
        suggestions = []

    ui.metric_row(
        [
            {"label": "待确认建议", "value": f"{len(suggestions)} 条"},
            {"label": "已确认", "value": f"{len(_safe(IA.list_matches, [], status='已确认') or [])} 条"},
            {"label": "已忽略", "value": f"{len(_safe(IA.list_matches, [], status='已忽略') or [])} 条"},
        ],
        columns=3,
    )
    _render_match_diagnostics(date_window, min_score)

    if not suggestions:
        st.info(
            "暂无待确认的匹配建议。请先上传发票/银行流水（或手动录入），再点击「🔎 自动匹配」。",
            icon="🔗",
        )
        _render_confirm_results()
        return

    invoice_map = _invoices_by_id()
    transaction_map = _transactions_by_id()
    views = [_match_view(match, invoice_map, transaction_map) for match in suggestions]
    frame = pd.DataFrame(views)
    frame.insert(0, "确认", False)
    column_config: dict[str, Any] = {
        "确认": st.column_config.CheckboxColumn("确认", help="勾选后点击下方「确认勾选并入账」", width="small"),
        "匹配编号": st.column_config.TextColumn("匹配编号", width="small"),
        "匹配分": st.column_config.NumberColumn("匹配分", format="%.1f", width="small"),
        "方向": st.column_config.TextColumn("方向", width="small"),
        "发票价税合计": st.column_config.NumberColumn("发票价税合计", format="¥%.2f"),
        "流水金额": st.column_config.NumberColumn("流水金额", format="¥%.2f"),
        "金额差": st.column_config.NumberColumn("金额差", format="¥%.2f", width="small"),
        "日期差(天)": st.column_config.NumberColumn("日期差(天)", format="%.0f", width="small"),
    }
    disabled = [column for column in frame.columns if column != "确认"]
    edited = st.data_editor(
        frame,
        column_config=column_config,
        disabled=disabled,
        hide_index=True,
        num_rows="fixed",
        key="ingest_suggestion_editor",
        width="stretch",
        height=min(440, 90 + 36 * max(len(frame), 1)),
    )
    selected_ids = [
        str(row.get("匹配编号"))
        for _, row in edited.iterrows()
        if bool(row.get("确认")) and str(row.get("匹配编号") or "")
    ]
    action_cols = st.columns([2, 2, 2, 4])
    with action_cols[0]:
        if st.button(
            "✅ 确认勾选并入账",
            key="ingest_confirm_selected",
            type="primary",
            width="stretch",
            disabled=not selected_ids or not IA.match_ready(),
            help="逐条确认匹配：生成收入/费用台账与凭证，并把发票/流水状态更新为「已入账」",
        ):
            _confirm_selected(selected_ids)
    with action_cols[1]:
        if st.button(
            "🚫 忽略勾选",
            key="ingest_ignore_selected",
            width="stretch",
            disabled=not selected_ids or not IA.match_ready(),
        ):
            _ignore_selected(selected_ids)
    with action_cols[2]:
        st.caption(f"已勾选 {len(selected_ids)} 条")
    with action_cols[3]:
        st.caption("金额差 > 0.01 元时按发票金额入账并给出提示；重复确认会被拒绝（幂等保护）。")

    bulk_cols = st.columns([2, 2, 2, 4])
    with bulk_cols[0]:
        if st.button(
            f"✅ 确认全部建议（{len(suggestions)}）",
            key="ingest_confirm_all",
            width="stretch",
            disabled=not IA.match_ready(),
            help="一次处理当前建议列表中的全部匹配（逐条生成台账与凭证）",
        ):
            _confirm_selected([str(match.get("id")) for match in suggestions if match.get("id")])
    with bulk_cols[1]:
        if st.button(
            f"🚫 忽略全部（{len(suggestions)}）",
            key="ingest_ignore_all",
            width="stretch",
            disabled=not IA.match_ready(),
        ):
            _ignore_selected([str(match.get("id")) for match in suggestions if match.get("id")])
    with bulk_cols[2]:
        st.caption("批量操作不可撤销：确认后会生成台账与凭证（可在台账页删除）。")

    _render_confirm_results()


# =============================================================================
# 票据池 / 流水池
# =============================================================================
INVOICE_POOL_COLUMNS: list[tuple[str, str, str]] = [
    ("invoice_date", "开票日期", "text"),
    ("invoice_type", "类型", "text"),
    ("direction", "方向", "text"),
    ("item_name", "发票项目", "text"),
    ("seller", "销售方", "text"),
    ("buyer", "购买方", "text"),
    ("amount_exclusive", "不含税金额", "money"),
    ("tax_amount", "税额", "money"),
    ("total_inclusive", "价税合计", "money"),
    ("source_file", "来源文件", "text"),
]

TRANSACTION_POOL_COLUMNS: list[tuple[str, str, str]] = [
    ("transaction_date", "交易日期", "text"),
    ("direction", "收支方向", "text"),
    ("amount", "金额", "money"),
    ("counterparty", "对方户名", "text"),
    ("summary", "摘要", "text"),
    ("transaction_no", "交易流水号", "text"),
    ("account_no", "账号", "text"),
    ("source_file", "来源文件", "text"),
]


def _pool_frame(rows: Sequence[dict], columns: Sequence[tuple[str, str, str]]) -> pd.DataFrame:
    """池记录 → 可编辑数据框（中文表头，金额为数值列）。"""
    data: dict[str, list[Any]] = {
        "选中": pd.Series([False] * len(rows), dtype="bool"),
        "编号": pd.Series([str(row.get("id") or "") for row in rows], dtype="object"),
    }
    for field, label, kind in columns:
        values = []
        for row in rows:
            value = row.get(field)
            if kind == "money":
                values.append(F.to_float(value))
            else:
                values.append("" if value in (None, "") else str(value))
        dtype = "float64" if kind == "money" else "object"
        data[label] = pd.Series(values, dtype=dtype)
    data["状态"] = pd.Series([str(row.get("status") or "待匹配") for row in rows], dtype="object")
    data["备注"] = pd.Series([str(row.get("note") or "") for row in rows], dtype="object")
    return pd.DataFrame(data)


def _pool_column_config(columns: Sequence[tuple[str, str, str]]) -> dict[str, Any]:
    config_map: dict[str, Any] = {
        "选中": st.column_config.CheckboxColumn("选中", help="勾选后点击「删除选中」", width="small"),
        "编号": st.column_config.TextColumn("编号", width="small"),
        "状态": st.column_config.TextColumn(
            "状态", width="small",
            help="状态由系统自动维护：待匹配 → 已匹配 → 确认入账 → 已入账；不能手动改成已入账。",
        ),
        "备注": st.column_config.TextColumn("备注"),
    }
    for _, label, kind in columns:
        if kind == "money":
            config_map[label] = st.column_config.NumberColumn(label, format="¥%.2f")
        else:
            config_map[label] = st.column_config.TextColumn(label)
    return config_map


def _save_pool_edits(kind: str, rows: Sequence[dict], edited: pd.DataFrame) -> None:
    originals = {str(row.get("id")): row for row in rows}
    updated = 0
    errors: list[str] = []
    for _, record in edited.iterrows():
        row_id = str(record.get("编号") or "").strip()
        if not row_id or row_id not in originals:
            continue
        original = originals[row_id]
        patch: dict[str, Any] = {}
        note = "" if pd.isna(record.get("备注")) else str(record.get("备注")).strip()
        if note != str(original.get("note") or ""):
            patch["note"] = note
        if not patch:
            continue
        try:
            IA.update_pool_row(kind, row_id, patch)
            updated += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{row_id}: {exc}")
    for message in errors:
        st.warning(message)
    if updated:
        cache.clear()
        _flash(f"已更新 {updated} 条{POOL_LABELS.get(kind, '')}记录。")
        st.rerun()
    elif not errors:
        st.info("没有检测到状态/备注修改。")


def _selected_ids(edited: pd.DataFrame) -> list[str]:
    return [
        str(record.get("编号") or "")
        for _, record in edited.iterrows()
        if bool(record.get("选中")) and str(record.get("编号") or "")
    ]


def _delete_selected(kind: str, edited: pd.DataFrame) -> None:
    selected = _selected_ids(edited)
    if not selected:
        st.warning("请先在表格中勾选「选中」要删除的记录。")
        return
    result = _safe(IA.delete_pool_rows, {"deleted": 0, "skipped": [], "errors": []}, kind, selected) or {}
    for message in result.get("errors") or []:
        st.error(message)
    deleted = int(result.get("deleted") or 0)
    skipped = result.get("skipped") or []
    if skipped:
        st.warning(
            f"{len(skipped)} 条已入账记录未删除。请先到「台账管理」核对收入/费用与凭证，"
            "处理完后再删除未入账的池记录。"
        )
    if deleted:
        cache.clear()
        _flash(f"已删除 {deleted} 条{POOL_LABELS.get(kind, '')}记录（已入账记录已跳过）。", "warning")
        st.rerun()
    elif not skipped:
        st.error("没有删除任何记录。")


def _ignore_selected(kind: str, edited: pd.DataFrame) -> None:
    selected = _selected_ids(edited)
    if not selected:
        st.warning("请先在表格中勾选要「仅忽略」的记录。")
        return
    result = _safe(IA.ignore_pool_rows, {"updated": 0, "errors": []}, kind, selected) or {}
    for message in result.get("errors") or []:
        st.warning(message)
    updated = int(result.get("updated") or 0)
    if updated:
        cache.clear()
        _flash(f"已忽略 {updated} 条{POOL_LABELS.get(kind, '')}记录（未删除，可改回状态继续处理）。")
        st.rerun()
    else:
        st.info("没有忽略任何记录。")


def _reset_selected(kind: str, edited: pd.DataFrame) -> None:
    selected = _selected_ids(edited)
    if not selected:
        st.warning("请先在表格中勾选要重置的记录。")
        return
    result = _safe(IA.reset_pool_rows, {"updated": 0, "errors": []}, kind, selected) or {}
    for message in result.get("errors") or []:
        st.warning(message)
    updated = int(result.get("updated") or 0)
    if updated:
        cache.clear()
        _flash(f"已重置 {updated} 条{POOL_LABELS.get(kind, '')}记录为「待匹配」，可重新自动匹配或确认入账。")
        st.rerun()
    elif not result.get("errors"):
        st.info("没有可重置的记录。")


#: 筛选控件 key（「重置筛选」用）
INVOICE_FILTER_KEYS: tuple[str, ...] = (
    "ingest_invoices_keyword", "ingest_invoices_seller", "ingest_invoices_buyer",
    "ingest_invoices_direction", "ingest_invoices_type", "ingest_invoices_status",
    "ingest_invoices_date_from", "ingest_invoices_date_to",
    "ingest_invoices_amount_min", "ingest_invoices_amount_max",
)
TRANSACTION_FILTER_KEYS: tuple[str, ...] = (
    "ingest_transactions_keyword", "ingest_transactions_counterparty",
    "ingest_transactions_direction", "ingest_transactions_status",
    "ingest_transactions_date_from", "ingest_transactions_date_to",
    "ingest_transactions_amount_min", "ingest_transactions_amount_max",
)


def _pool_date_default(bounds: tuple[str, str], index: int) -> _date:
    """日期筛选默认值：数据最早/最晚日期；无数据用今天。"""
    value = bounds[index] if bounds and len(bounds) > index else ""
    if value:
        try:
            return _date.fromisoformat(value)
        except ValueError:
            pass
    return _date.today()


def _pool_select(label: str, options: Sequence[str], key: str, *, help: str = "") -> str:
    """带 key 的下拉框；若旧状态已不在选项中（如数据被删/换了公司），回到「全部」。"""
    if st.session_state.get(key) not in options:
        st.session_state[key] = options[0]
    return st.selectbox(label, list(options), key=key, help=help or None)


def _pool_amount_input(label: str, key: str, *, help: str = "0 表示不限；按金额区间筛选") -> float:
    current = st.session_state.get(key, 0.0)
    try:
        value = float(current)
    except (TypeError, ValueError):
        value = 0.0
    return float(
        st.number_input(
            label, min_value=0.0, value=max(0.0, value), step=1000.0, format="%.2f",
            key=key, help=help,
        )
    )


def _reset_pool_filters(keys: Sequence[str]) -> None:
    """按钮回调：清空筛选条件（在重跑前执行，避免修改已实例化 widget 的状态）。"""
    for key in keys:
        st.session_state.pop(key, None)


def _invoice_filter_controls(all_rows: Sequence[dict]) -> tuple[list[dict], dict[str, Any]]:
    """发票池筛选条件 → (筛选后的行, 当前筛选条件)。"""
    sellers = [PQ.ALL, *PQ.distinct_values(all_rows, "seller")]
    buyers = [PQ.ALL, *PQ.distinct_values(all_rows, "buyer")]
    types = [PQ.ALL, *sorted(set(PQ.distinct_values(all_rows, "invoice_type")) | {"专票", "普票"})]
    directions = [PQ.ALL, "进项", "销项"]
    bounds = PQ.date_bounds(all_rows, "invoice_date")

    st.markdown("**🔎 查询条件**")
    row1 = st.columns([3, 2, 2])
    with row1[0]:
        keyword = st.text_input(
            "关键字搜索", key="ingest_invoices_keyword",
            placeholder="发票号码 / 销方 / 购方 / 项目 / 备注 / 金额…",
            help="多个关键字用空格隔开（同时满足）；支持票号、销方、购方、项目、备注、金额等。",
        )
    with row1[1]:
        seller = _pool_select("销方（销售方）", sellers, "ingest_invoices_seller", help="按发票销售方筛选")
    with row1[2]:
        buyer = _pool_select("购方（购买方）", buyers, "ingest_invoices_buyer", help="按发票购买方筛选")

    row2 = st.columns(5)
    with row2[0]:
        direction = _pool_select("发票方向", directions, "ingest_invoices_direction", help="进项 = 收到的发票；销项 = 开出的发票")
    with row2[1]:
        invoice_type = _pool_select("发票类型", types, "ingest_invoices_type")
    with row2[2]:
        status = _pool_select("状态筛选", STATUS_OPTIONS, "ingest_invoices_status")
    with row2[3]:
        date_from = st.date_input(
            "开票日期从", value=st.session_state.get("ingest_invoices_date_from", _pool_date_default(bounds, 0)),
            key="ingest_invoices_date_from",
        )
    with row2[4]:
        date_to = st.date_input(
            "开票日期到", value=st.session_state.get("ingest_invoices_date_to", _pool_date_default(bounds, 1)),
            key="ingest_invoices_date_to",
        )

    row3 = st.columns([1.5, 1.5, 4], vertical_alignment="bottom")
    with row3[0]:
        amount_min = _pool_amount_input("价税合计最低", "ingest_invoices_amount_min")
    with row3[1]:
        amount_max = _pool_amount_input("价税合计最高", "ingest_invoices_amount_max")
    with row3[2]:
        st.button(
            "↺ 重置筛选", key="ingest_invoices_reset_filters", width="content",
            on_click=_reset_pool_filters, args=(INVOICE_FILTER_KEYS,),
        )

    rows = PQ.filter_invoices(
        all_rows,
        keyword=keyword,
        seller=seller,
        buyer=buyer,
        direction=direction,
        invoice_type=invoice_type,
        status=status,
        date_from=date_from,
        date_to=date_to,
        amount_min=amount_min or None,
        amount_max=amount_max or None,
    )
    filters = {
        "关键字": keyword.strip(), "销方": seller, "购方": buyer,
        "方向": direction, "类型": invoice_type, "状态": status,
        "日期从": date_from.isoformat(), "日期到": date_to.isoformat(),
        "金额最低": amount_min or None, "金额最高": amount_max or None,
    }
    return rows, filters


def _transaction_filter_controls(all_rows: Sequence[dict]) -> list[dict]:
    """银行流水池筛选条件 → 筛选后的行。"""
    counterparties = [PQ.ALL, *PQ.distinct_values(all_rows, "counterparty")]
    bounds = PQ.date_bounds(all_rows, "transaction_date")

    st.markdown("**🔎 查询条件**")
    row1 = st.columns([3, 2])
    with row1[0]:
        keyword = st.text_input(
            "关键字搜索", key="ingest_transactions_keyword",
            placeholder="对方户名 / 摘要 / 交易流水号 / 账号 / 备注 / 金额…",
            help="多个关键字用空格隔开（同时满足）；支持对方、摘要、流水号、账号、备注、金额。",
        )
    with row1[1]:
        counterparty = _pool_select("对方户名", counterparties, "ingest_transactions_counterparty", help="按银行流水的对方户名筛选")

    row2 = st.columns(4)
    with row2[0]:
        direction = _pool_select("收支方向", [PQ.ALL, "收入", "支出"], "ingest_transactions_direction")
    with row2[1]:
        status = _pool_select("状态筛选", STATUS_OPTIONS, "ingest_transactions_status")
    with row2[2]:
        date_from = st.date_input(
            "交易日期从", value=st.session_state.get("ingest_transactions_date_from", _pool_date_default(bounds, 0)),
            key="ingest_transactions_date_from",
        )
    with row2[3]:
        date_to = st.date_input(
            "交易日期到", value=st.session_state.get("ingest_transactions_date_to", _pool_date_default(bounds, 1)),
            key="ingest_transactions_date_to",
        )

    row3 = st.columns([1.5, 1.5, 4], vertical_alignment="bottom")
    with row3[0]:
        amount_min = _pool_amount_input("金额最低", "ingest_transactions_amount_min")
    with row3[1]:
        amount_max = _pool_amount_input("金额最高", "ingest_transactions_amount_max")
    with row3[2]:
        st.button(
            "↺ 重置筛选", key="ingest_transactions_reset_filters", width="content",
            on_click=_reset_pool_filters, args=(TRANSACTION_FILTER_KEYS,),
        )

    return PQ.filter_transactions(
        all_rows,
        keyword=keyword,
        counterparty=counterparty,
        direction=direction,
        status=status,
        date_from=date_from,
        date_to=date_to,
        amount_min=amount_min or None,
        amount_max=amount_max or None,
    )


def _render_invoice_summary(all_rows: Sequence[dict], rows: Sequence[dict]) -> None:
    """当前筛选结果的发票张数与金额（合计 + 进项/销项拆分）。"""
    summary = PQ.summarize_invoices(rows)
    by_direction = summary.get("by_direction") or {}
    st.markdown("**📊 当前筛选统计**")
    ui.metric_row(
        [
            {"label": "筛选发票张数", "value": f"{summary['count']} 张", "help": "所有筛选条件同时生效"},
            {"label": "价税合计", "value": F.fmt_money(summary["total_inclusive"]), "help": "票面价税合计；红字/红冲按负数计入"},
            {"label": "不含税金额", "value": F.fmt_money(summary["amount_exclusive"])},
            {"label": "税额", "value": F.fmt_money(summary["tax_amount"])},
        ]
    )
    summary_rows = []
    for direction in ("进项", "销项"):
        bucket = by_direction.get(direction) or {}
        summary_rows.append(
            {
                "方向": direction,
                "张数": int(bucket.get("count") or 0),
                "价税合计": float(bucket.get("total_inclusive") or 0),
                "不含税金额": float(bucket.get("amount_exclusive") or 0),
                "税额": float(bucket.get("tax_amount") or 0),
            }
        )
    summary_rows.append(
        {
            "方向": "合计",
            "张数": int(summary["count"]),
            "价税合计": float(summary["total_inclusive"]),
            "不含税金额": float(summary["amount_exclusive"]),
            "税额": float(summary["tax_amount"]),
        }
    )
    summary_frame = pd.DataFrame(summary_rows)
    st.dataframe(
        summary_frame,
        hide_index=True,
        width="stretch",
        alt="当前筛选发票按进项、销项及合计汇总的张数与金额",
        column_config={
            "方向": st.column_config.TextColumn("方向"),
            "张数": st.column_config.NumberColumn("张数", format="%d"),
            "价税合计": st.column_config.NumberColumn("价税合计", format="¥%.2f"),
            "不含税金额": st.column_config.NumberColumn("不含税金额", format="¥%.2f"),
            "税额": st.column_config.NumberColumn("税额", format="¥%.2f"),
        },
    )
    st.caption(
        f"当前筛选 {summary['count']} 张 / 全库 {len(all_rows)} 张；"
        "进项 = 收到的发票，销项 = 开出的发票；红字/红冲按负数计入。"
    )
    with st.expander("🏷️ 按销方 / 购方汇总（当前筛选）", expanded=False):
        group_label = st.selectbox(
            "汇总维度", ["按销方汇总", "按购方汇总"], key="ingest_invoices_groupby",
            help="在当前筛选结果中，按销售方或购买方分组统计张数与金额",
        )
        field = "seller" if group_label == "按销方汇总" else "buyer"
        grouped = PQ.group_invoices_by_party(rows, field)
        if not grouped:
            st.caption("当前筛选结果为空，暂无对方汇总。")
        else:
            group_frame = pd.DataFrame(
                [
                    {
                        "对方名称": item["name"],
                        "张数": int(item["count"]),
                        "价税合计": float(item["total_inclusive"]),
                        "不含税金额": float(item["amount_exclusive"]),
                        "税额": float(item["tax_amount"]),
                        "其中进项金额": float(item["input_total"]),
                        "其中销项金额": float(item["output_total"]),
                    }
                    for item in grouped
                ]
            )
            st.dataframe(
                group_frame, hide_index=True, width="stretch",
                alt=f"当前筛选发票{group_label}统计表，按价税合计降序",
                column_config={
                    "对方名称": st.column_config.TextColumn("对方名称"),
                    "张数": st.column_config.NumberColumn("张数", format="%d"),
                    "价税合计": st.column_config.NumberColumn("价税合计", format="¥%.2f"),
                    "不含税金额": st.column_config.NumberColumn("不含税金额", format="¥%.2f"),
                    "税额": st.column_config.NumberColumn("税额", format="¥%.2f"),
                    "其中进项金额": st.column_config.NumberColumn("其中进项金额", format="¥%.2f"),
                    "其中销项金额": st.column_config.NumberColumn("其中销项金额", format="¥%.2f"),
                },
            )
            st.caption(f"共 {len(grouped)} 个对方；按当前筛选结果分组，按价税合计从高到低排序。")


def _render_transaction_summary(all_rows: Sequence[dict], rows: Sequence[dict]) -> None:
    """当前筛选流水的笔数、收入/支出/净额。"""
    summary = PQ.summarize_transactions(rows)
    st.markdown("**📊 当前筛选统计**")
    ui.metric_row(
        [
            {"label": "筛选流水笔数", "value": f"{summary['count']} 笔", "help": "所有筛选条件同时生效"},
            {"label": "收入合计", "value": F.fmt_money(summary["income"]), "help": "收支方向为「收入」的金额合计"},
            {"label": "支出合计", "value": F.fmt_money(summary["expense"]), "help": "收支方向为「支出」的金额合计"},
            {"label": "净额（收入−支出）", "value": F.fmt_money(summary["net"]), "help": "= 收入合计 − 支出合计；不是银行账户余额"},
        ]
    )
    by_direction = summary.get("by_direction") or {}
    summary_frame = pd.DataFrame(
        [
            {"收支方向": "收入", "笔数": int((by_direction.get("收入") or {}).get("count") or 0), "金额": float((by_direction.get("收入") or {}).get("amount") or 0)},
            {"收支方向": "支出", "笔数": int((by_direction.get("支出") or {}).get("count") or 0), "金额": float((by_direction.get("支出") or {}).get("amount") or 0)},
            {"收支方向": "净额（收入−支出）", "笔数": int(summary["count"]), "金额": float(summary["net"])},
        ]
    )
    st.dataframe(
        summary_frame,
        hide_index=True,
        width="stretch",
        alt="当前筛选银行流水按收入、支出及净额汇总的笔数与金额",
        column_config={
            "收支方向": st.column_config.TextColumn("收支方向"),
            "笔数": st.column_config.NumberColumn("笔数", format="%d"),
            "金额": st.column_config.NumberColumn("金额", format="¥%.2f"),
        },
    )
    st.caption(
        f"当前筛选 {summary['count']} 笔 / 全库 {len(all_rows)} 笔；"
        "净额 = 收入合计 − 支出合计，仅反映筛选范围内流水，不是银行账户余额。"
    )
    with st.expander("🏷️ 按对方户名汇总（当前筛选）", expanded=False):
        grouped = PQ.group_transactions_by_counterparty(rows)
        if not grouped:
            st.caption("当前筛选结果为空，暂无对方汇总。")
        else:
            group_frame = pd.DataFrame(
                [
                    {
                        "对方户名": item["counterparty"],
                        "笔数": int(item["count"]),
                        "收入": float(item["income"]),
                        "支出": float(item["expense"]),
                        "净额": float(item["net"]),
                        "收入笔数": int(item["income_count"]),
                        "支出笔数": int(item["expense_count"]),
                    }
                    for item in grouped
                ]
            )
            st.dataframe(
                group_frame, hide_index=True, width="stretch",
                alt="当前筛选银行流水按对方户名汇总的笔数、收入、支出与净额表",
                column_config={
                    "对方户名": st.column_config.TextColumn("对方户名"),
                    "笔数": st.column_config.NumberColumn("笔数", format="%d"),
                    "收入": st.column_config.NumberColumn("收入", format="¥%.2f"),
                    "支出": st.column_config.NumberColumn("支出", format="¥%.2f"),
                    "净额": st.column_config.NumberColumn("净额", format="¥%.2f"),
                    "收入笔数": st.column_config.NumberColumn("收入笔数", format="%d"),
                    "支出笔数": st.column_config.NumberColumn("支出笔数", format="%d"),
                },
            )
            st.caption(f"共 {len(grouped)} 个对方；按当前筛选结果分组，按收入+支出金额从高到低排序。")


def _render_pool(kind: str) -> None:
    """渲染一个池（invoices / transactions）：查询条件 + 金额统计 + 可编辑明细。"""
    label = POOL_LABELS.get(kind, kind)
    all_rows = _safe(IA.invoice_rows, []) if kind == "invoices" else _safe(IA.transaction_rows, [])
    if not all_rows:
        st.info(
            f"{label}暂无记录。可直接上传文件，或使用上方「手动录入发票 / 手动录入单笔银行流水」。",
            icon="🗂️",
        )
        return

    by_status = {
        item: sum(1 for row in all_rows if str(row.get("status")) == item) for item in IA.INGEST_STATUSES
    }
    if kind == "invoices":
        all_summary = PQ.summarize_invoices(all_rows)
        all_by_dir = all_summary.get("by_direction") or {}
        st.caption(
            f"全库共 {len(all_rows)} 张发票 · "
            + " · ".join(f"{item} {count}" for item, count in by_status.items() if count)
            + f"；价税合计 {F.fmt_money(all_summary['total_inclusive'])}（不含税 {F.fmt_money(all_summary['amount_exclusive'])} / 税额 {F.fmt_money(all_summary['tax_amount'])}）"
            + f"；进项 {int((all_by_dir.get('进项') or {}).get('count') or 0)} 张 {F.fmt_money((all_by_dir.get('进项') or {}).get('total_inclusive'))}"
            + f" · 销项 {int((all_by_dir.get('销项') or {}).get('count') or 0)} 张 {F.fmt_money((all_by_dir.get('销项') or {}).get('total_inclusive'))}"
        )
        rows, _filters = _invoice_filter_controls(all_rows)
        _render_invoice_summary(all_rows, rows)
        if not rows:
            st.warning("没有符合当前筛选条件的发票。请调整条件，或点击「↺ 重置筛选」。", icon="🔎")
            return
    else:
        all_summary = PQ.summarize_transactions(all_rows)
        st.caption(
            f"全库共 {len(all_rows)} 笔流水 · "
            + " · ".join(f"{item} {count}" for item, count in by_status.items() if count)
            + f"；收入 {F.fmt_money(all_summary['income'])} · 支出 {F.fmt_money(all_summary['expense'])} · 净额 {F.fmt_money(all_summary['net'])}"
        )
        rows = _transaction_filter_controls(all_rows)
        _render_transaction_summary(all_rows, rows)
        if not rows:
            st.warning("没有符合当前筛选条件的银行流水。请调整条件，或点击「↺ 重置筛选」。", icon="🔎")
            return

    columns = INVOICE_POOL_COLUMNS if kind == "invoices" else TRANSACTION_POOL_COLUMNS
    st.markdown("**📋 明细**（可修改备注；勾选后可删除/忽略/重置未入账记录）")
    frame = _pool_frame(rows, columns)
    edited = st.data_editor(
        frame,
        column_config=_pool_column_config(columns),
        disabled=[column for column in frame.columns if column not in {"选中", "备注"}],
        hide_index=True,
        num_rows="fixed",
        key=f"ingest_{kind}_editor",
        width="stretch",
        height=min(460, 90 + 36 * max(len(frame), 1)),
    )
    selected_ids = _selected_ids(edited)
    selected_rows = [row for row in rows if str(row.get("id")) in selected_ids]
    posted_selected = [row for row in selected_rows if str(row.get("status")) == "已入账"]
    if posted_selected:
        st.warning(
            f"选中的 {len(posted_selected)} 条记录已入账，不能直接删除；"
            "请使用下方「仅忽略」或先到台账/凭证处理。"
        )
    action_cols = st.columns([2, 2, 2, 2, 4])
    with action_cols[0]:
        if st.button("💾 保存备注", key=f"ingest_{kind}_save", type="primary", width="stretch"):
            _save_pool_edits(kind, rows, edited)
    with action_cols[1]:
        confirm_delete = st.checkbox("确认删除", key=f"ingest_{kind}_delete_confirm", help="删除前必须勾选")
        if st.button(
            "🗑️ 删除选中（仅未入账）", key=f"ingest_{kind}_delete",
            width="stretch", disabled=not confirm_delete,
        ):
            _delete_selected(kind, edited)
    with action_cols[2]:
        if st.button("🚫 仅忽略选中", key=f"ingest_{kind}_ignore", width="stretch"):
            _ignore_selected(kind, edited)
    with action_cols[3]:
        if st.button("↩️ 重置选中为待匹配", key=f"ingest_{kind}_reset", width="stretch"):
            _reset_selected(kind, edited)
    with action_cols[4]:
        st.caption("状态由系统自动维护，不能手改成「已入账」；这里只可修改备注。入账请用匹配建议的「确认入账」或发票归集的「直接生成凭证」。")
    with st.expander("⚠️ 已入账记录不能直接删除，怎么处理？", expanded=False):
        st.markdown(
            "**先记住：只在池里把状态改成「已入账」不会生成台账，也不会生成凭证。**\n"
            "1. 真正入账：点「🔎 自动匹配」→ 勾选建议 →「✅ 确认勾选并入账」；或到「📬 发票归集 → 待生成凭证任务」直接生成凭证；\n"
            "2. 如果池里显示已入账但台账没有记录：页面顶部会出现修复提示，点「一键重置为待匹配」后重新匹配/入账；\n"
            "3. 如果已真正入账：先到「📒 台账管理」和凭证管理核对/更正后再处理；\n"
            "4. 不要直接删除已入账的发票/流水，否则来源和账对不上。"
        )
        if st.button("去台账管理", key=f"ingest_{kind}_goto_ledger", width="content"):
            nav.goto(nav.PAGE_LEDGER)


def _post_direct_batch(invoice_ids: Sequence[str], settlement: str) -> None:
    try:
        with st.spinner(f"正在批量入账 {len(invoice_ids)} 张发票…"):
            result = ingest_matcher.post_invoice_direct_batch(invoice_ids, settlement=settlement)
    except Exception as exc:  # noqa: BLE001
        ui.failure("批量入账失败，请检查所选发票。", exc, show_traceback=False)
        return
    cache.clear()
    st.session_state["_ingest_direct_batch_result"] = result
    # 不能在本轮组件已实例化后直接改 widget key；留到下一轮创建组件前重置。
    st.session_state["_ingest_direct_reset_selection"] = True
    message = (
        f"批量入账完成：成功 {result.get('posted_count', 0)} 张"
        + (f"，失败 {result.get('failed_count', 0)} 张（见页面结果明细）" if result.get("failed_count") else "")
        + f"；{'已收款/已付款' if settlement == 'paid' else '未收款/未付款'}，"
        + f"台账净额 {F.fmt_money(result.get('total_amount'))}。"
    )
    _flash(message, "warning" if result.get("failed_count") else "success")
    st.rerun()


def _ignore_direct_tasks(tasks: Sequence[dict[str, Any]]) -> None:
    count = 0
    for task in tasks:
        try:
            invoice_tasks.ignore(str(task.get("identity")), note=str(task.get("verdict")))
            count += 1
        except Exception:  # noqa: BLE001
            continue
    cache.clear()
    st.session_state["_ingest_direct_reset_selection"] = True
    _flash(f"已忽略选中的 {count} 张发票，可在下方「已忽略」里恢复。")
    st.rerun()


def _render_direct_posting() -> None:
    """路径 B：没有银行流水 / 未收款时，发票直接入账（原在发票归集→查重核对）。"""
    section = ui.section(
        "🧾 没有银行流水？发票直接入账",
        "路径 B：发票已开、但还没有收到钱 / 没有对应银行流水时，在这里直接生成收入或费用台账与凭证。"
        "有银行流水请优先用上方「自动匹配 → 确认入账」。",
    )
    if st.session_state.pop("ingest_direct_guide", False):
        st.info(
            "你从「发票归集 → 查重核对」过来。入账统一在本页完成："
            "有银行流水用上方自动匹配；没有流水或未收款，就在下面直接入账。",
            icon="🧭",
        )
    with st.expander("❓ 我该用「自动匹配」还是「直接入账」？", expanded=False):
        st.markdown(
            "- **有银行流水**：用上方「🔗 自动匹配」→ 勾选建议 →「✅ 确认勾选并入账」；\n"
            "- **没有银行流水 / 还没收款**：用本区「直接入账」，入账方式选「未收款/未付款（记应收账款/应付账款）」；\n"
            "- **已经收款但没有导入流水**：也可选「已收款/已付款（记银行存款）」，但建议之后补导流水核对；\n"
            "- **两张同额发票 + 一笔流水**：一笔流水只能匹配一张发票；另一张未收款发票用「直接入账」挂应收；\n"
            "- 发票归集 → 查重核对 只负责查重、重复/冲突和台账核对，不再放入账按钮。"
        )
    try:
        result = invoice_reconcile.reconcile()
    except Exception as exc:  # noqa: BLE001
        ui.failure("读取发票入账任务失败。", exc, show_traceback=False)
        return
    tasks = invoice_reconcile.build_tasks(result)
    ignored = invoice_tasks.ignored_keys()
    active = [task for task in tasks if str(task.get("identity")) not in ignored]
    ignored_tasks = [task for task in tasks if str(task.get("identity")) in ignored]
    direct_tasks = [task for task in active if str(task.get("verdict")) == "未入账"]
    other_tasks = [task for task in active if str(task.get("verdict")) != "未入账"]

    if other_tasks:
        st.warning(
            f"另有 {len(other_tasks)} 张重复/冲突发票不能在直接入账里处理；"
            "请先到「📬 发票归集 → 🔍 查重核对」核对重复/冲突。",
            icon="⚠️",
        )
        if st.button("去「发票归集 → 查重核对」核对重复/冲突", key="ingest_direct_goto_collector", width="content"):
            nav.goto(nav.PAGE_COLLECTOR)

    batch_result = st.session_state.get("_ingest_direct_batch_result")
    if batch_result:
        with st.container(border=True):
            st.markdown("**📋 上次批量入账结果**")
            st.caption(
                f"已处理 {batch_result.get('posted_count', 0)} 张"
                + (f"，失败 {batch_result.get('failed_count', 0)} 张" if batch_result.get("failed_count") else "")
                + f"；入账方式：{'已收款/已付款（银行存款）' if batch_result.get('settlement') == 'paid' else '未收款/未付款（应收/应付）'}"
                + f"；台账净额 {F.fmt_money(batch_result.get('total_amount'))}。"
            )
            for warning in (batch_result.get("warnings") or [])[:6]:
                st.warning(str(warning))
            failures = batch_result.get("failures") or []
            if failures:
                st.warning("以下发票未入账，请逐张检查后重试：")
                st.dataframe(
                    pd.DataFrame([
                        {"发票号码": item.get("invoice_no") or item.get("invoice_id"), "失败原因": item.get("error")}
                        for item in failures[:80]
                    ]),
                    hide_index=True, width="stretch",
                )
                if len(failures) > 80:
                    st.caption(f"仅展示前 80 条失败，共 {len(failures)} 条。")

    if st.session_state.pop("_ingest_direct_reset_selection", False):
        # 必须在 checkbox 实例化之前重置（Streamlit 不允许实例化后修改 widget state）。
        st.session_state["ingest_direct_select_all"] = False
        st.session_state["ingest_direct_batch_confirm"] = False
    if not direct_tasks:
        st.caption("目前没有需要直接入账的未入账发票。如果发票有银行流水，请用上方「🔗 自动匹配」。")
    else:
        select_all = st.checkbox(
            f"全选当前列表（{len(direct_tasks)} 张未入账发票）",
            value=False,
            key="ingest_direct_select_all",
            help="勾选后可一次批量入账；个别不想现在入账的可在表格中取消勾选。",
        )
        task_frame = pd.DataFrame([
            {
                "选中": bool(select_all),
                "发票号码": task.get("invoice_no"),
                "开票日期": task.get("invoice_date"),
                "方向": task.get("direction"),
                "对方单位": task.get("counterparty") or "—",
                "发票项目": task.get("item_name") or "—",
                "价税合计": task.get("total_inclusive"),
                "标记": ("红字" if float(task.get("total_inclusive") or 0) < 0 else ("已红冲蓝票" if "已红冲" in str(task.get("note") or "") else "")),
            }
            for task in direct_tasks
        ])
        edited = st.data_editor(
            task_frame,
            column_config={
                "选中": st.column_config.CheckboxColumn("选中", help="勾选后批量入账", width="small"),
                "价税合计": st.column_config.NumberColumn("价税合计", format="¥%.2f"),
                "标记": st.column_config.TextColumn("标记", width="small"),
            },
            disabled=[column for column in task_frame.columns if column != "选中"],
            hide_index=True,
            num_rows="fixed",
            key="ingest_direct_table",
            width="stretch",
            height=min(520, 80 + 36 * max(len(task_frame), 1)),
        )
        selected_tasks = [task for index, task in enumerate(direct_tasks) if index < len(edited) and bool(edited.iloc[index].get("选中"))]
        selected_ids = [str(task.get("invoice_id")) for task in selected_tasks]
        selected_total = round2(sum(float(task.get("total_inclusive") or 0) for task in selected_tasks))
        st.caption(
            f"已选 **{len(selected_tasks)} / {len(direct_tasks)}** 张，价税合计净额 {F.fmt_money(selected_total)}。"
            "对方单位：销项=购买方，进项=销售方；标记「红字」为负数发票，「已红冲蓝票」请按红冲关系核对。"
        )

        st.markdown("**这批发票收/付款了吗？**")
        settlement_label = st.radio(
            "入账方式",
            ["未收款/未付款（记应收账款/应付账款）", "已收款/已付款（记银行存款）"],
            index=0,
            key="ingest_direct_settlement",
            help="销项未收款记应收账款；进项未付款记应付账款；已经收付款才记银行存款。",
        )
        st.caption(
            "已经实际付款/收款的发票，请选择「已收款/已付款（记银行存款）」；"
            "不确定就选「未收款/未付款」：以后银行流水到了再到下方「应收/应付」登记收款/付款冲销。"
            "选错会导致银行存款和往来款对不上。"
        )
        settlement = "paid" if "已收" in settlement_label else "unpaid"
        confirm_batch = st.checkbox(
            "我确认以上所选发票的收/付款状态，并批量生成凭证入账",
            key="ingest_direct_batch_confirm",
            disabled=not selected_tasks,
        )
        action_cols = st.columns([3, 2, 5])
        with action_cols[0]:
            if st.button(
                f"✅ 批量入账选中（{len(selected_tasks)} 张）",
                key="ingest_direct_batch_post",
                type="primary",
                width="stretch",
                disabled=not selected_tasks or not confirm_batch,
                help="逐张生成收入/费用台账与凭证；单张失败不会阻塞其余，失败明细会显示在结果里。",
            ):
                _post_direct_batch(selected_ids, settlement)
        with action_cols[1]:
            if st.button(
                "🚫 忽略选中",
                key="ingest_direct_batch_ignore",
                width="stretch",
                disabled=not selected_tasks,
                help="把选中的未入账发票暂时忽略，可在下方「已忽略」恢复。",
            ):
                _ignore_direct_tasks(selected_tasks)
        with action_cols[2]:
            st.caption("批量入账不可撤销：会生成台账与凭证；如选错，请到台账/凭证处理。同一张发票不会重复入账。")

    if ignored_tasks:
        with st.expander(f"已忽略的发票任务（{len(ignored_tasks)}）", expanded=False):
            for task in ignored_tasks:
                cols = st.columns([5, 2])
                with cols[0]:
                    st.caption(f"{task.get('invoice_no')} · {task.get('verdict')} · ¥{float(task.get('total_inclusive') or 0):,.2f}")
                with cols[1]:
                    if st.button("恢复", key=f"ingest_direct_restore_{task.get('identity')}", width="stretch"):
                        invoice_tasks.restore(str(task.get("identity")))
                        cache.clear()
                        st.rerun()


def _render_open_items() -> None:
    """应收/应付登记：冲销赊销/赊购。"""
    st.markdown("### 💰 应收/应付（赊销/赊购）")
    st.caption(
        "直接入账时选「未收款/未付款」会生成应收/应付；收到款或付出款后在这里登记，"
        "系统自动生成收款/付款凭证冲销往来。"
    )
    try:
        items = open_items.list_open_items()
    except Exception as exc:  # noqa: BLE001
        st.warning(f"应收应付读取失败：{exc}")
        return
    if not items:
        st.info("当前没有未结清的应收/应付。")
        return
    total = sum(float(item.get("amount") or 0) - float(item.get("settled_amount") or 0) for item in items)
    cols = st.columns(3)
    cols[0].metric("未结项", len(items))
    cols[1].metric("应收未结", sum(float(i.get("amount") or 0) - float(i.get("settled_amount") or 0) for i in items if i.get("kind") == "应收"))
    cols[2].metric("应付未结", sum(float(i.get("amount") or 0) - float(i.get("settled_amount") or 0) for i in items if i.get("kind") == "应付"))
    frame = pd.DataFrame([
        {
            "类型": item.get("kind"), "日期": item.get("date"), "对方": item.get("counterparty"),
            "发票号码": item.get("invoice_no"), "金额": item.get("amount"),
            "已结": item.get("settled_amount"),
            "未结": round(float(item.get("amount") or 0) - float(item.get("settled_amount") or 0), 2),
            "状态": item.get("status"),
        }
        for item in items
    ])
    st.dataframe(frame, hide_index=True, width="stretch", column_config={
        "金额": st.column_config.NumberColumn(format="¥%.2f"),
        "已结": st.column_config.NumberColumn(format="¥%.2f"),
        "未结": st.column_config.NumberColumn(format="¥%.2f"),
    })
    options = {
        f"{item.get('kind')} · {item.get('counterparty')} · {item.get('invoice_no')} · 未结 ¥{float(item.get('amount') or 0) - float(item.get('settled_amount') or 0):,.2f}": item
        for item in items
    }
    selected_label = st.selectbox("选择要登记的应收/应付", list(options), key="open_item_select")
    item = options[selected_label]
    remaining = round(float(item.get("amount") or 0) - float(item.get("settled_amount") or 0), 2)
    cols = st.columns([2, 2, 2, 3])
    with cols[0]:
        amount = st.number_input("本次收款/付款金额", min_value=0.01, max_value=float(remaining), value=float(remaining), step=100.0, format="%.2f", key="open_item_amount")
    with cols[1]:
        method = st.selectbox("方式", ["bank", "cash"], format_func=lambda value: "银行存款" if value == "bank" else "库存现金", key="open_item_method")
    with cols[2]:
        from datetime import date as _date

        pay_date = st.date_input("日期", value=_date.today(), key="open_item_date")
    with cols[3]:
        note = st.text_input("备注", key="open_item_note")
        if st.button("登记收款/付款", key="open_item_settle", type="primary", width="stretch"):
            try:
                result = open_items.settle(str(item.get("id")), amount=amount, date=pay_date.isoformat(), method=method, note=note)
                st.success(f"已登记 ¥{result['amount']:,.2f}，剩余未结 ¥{result['remaining']:,.2f}；凭证 {result['journal'].get('entry_no')}。")
                st.session_state["_open_items_result"] = result
            except Exception as exc:  # noqa: BLE001
                st.error(f"登记失败：{exc}")

def _render_pools() -> None:
    ui.section(
        "🗂️ 票据池 / 流水池",
        "查看已导入的发票与流水，按状态筛选、修改状态/备注或删除误导入记录。",
    )
    invoice_tab, transaction_tab = st.tabs(["🧾 发票池", "🏦 银行流水池"])
    with invoice_tab:
        _render_pool("invoices")
    with transaction_tab:
        _render_pool("transactions")


# =============================================================================
# 页面入口
# =============================================================================
def render() -> None:
    """渲染「📥 票据与流水」页面。"""
    ui.page_header(
        "票据与流水",
        "电子发票 + 银行流水 → 结构化票据池 → 自动匹配 → 一键生成台账与凭证。",
        icon="📥",
        right_text=f"今天：{config.today().isoformat()}",
    )
    _show_flash()

    backend_ok = IA.available()
    if not backend_ok:
        ui.module_missing("票据与流水导入", "ingest", detail=IA.missing_detail())

    overview = _overview()
    _render_metrics(overview)
    _render_unbacked_banner()
    _render_demo_actions()
    _render_invoice_upload()
    _render_bank_upload()
    _render_matching()
    _render_direct_posting()
    _render_open_items()
    _render_pools()
    theme.disclaimer()
