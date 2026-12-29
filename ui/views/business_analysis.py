"""📊 经营分析：项目/客户视角的轻量管理报表（v1.64）。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from management import analysis
from ui.components import cache, downloads, ledger_api as LA, nav, theme, ui


def _money_table(rows: list[dict], columns: dict[str, str]) -> pd.DataFrame:
    return pd.DataFrame([{label: row.get(key) for key, label in columns.items()} for row in rows])


FLASH_KEY = "_analysis_flash"


def _flash(message: str, level: str = "success") -> None:
    st.session_state.setdefault(FLASH_KEY, []).append({"message": message, "level": level})


def _show_flash() -> None:
    for item in st.session_state.pop(FLASH_KEY, []) or []:
        if isinstance(item, dict):
            message, level = str(item.get("message") or ""), str(item.get("level") or "success")
        else:
            message, level = str(item), "success"
        if level == "warning":
            st.warning(message, icon="⚠️")
        elif level == "error":
            st.error(message)
        else:
            st.success(message, icon="✅")


def _render_income_tax_fix(data: dict) -> None:
    """发现收入台账/凭证税额与发票票面不一致时，在页面顶部提供一键修正。"""
    from ledger import invoice_tax_repair

    try:
        mismatches = invoice_tax_repair.income_tax_mismatches(start=data["start"], end=data["end"])
    except Exception:  # noqa: BLE001 - 检查失败不影响经营分析展示
        return
    if not mismatches:
        return
    total_diff = round(sum(float(item.get("diff_amount") or 0) for item in mismatches), 2)
    st.warning(
        f"发现 **{len(mismatches)} 笔**收入台账/凭证的税额与发票票面不一致，涉及差额 **¥{total_diff:,.2f}**。"
        "常见原因：旧版本按默认 1% 拆分，而发票票面是 3%（或其他税率）。"
        "当前版本入账会优先按发票票面的不含税金额/税额；历史数据可在下方核对后一键修正。",
        icon="🛠️",
    )
    with st.container(border=True):
        st.markdown("### 🛠 按发票票面税额一键修正")
        st.caption(
            "修正范围：收入台账的「不含税收入 / 增值税额」+ 对应凭证的「主营业务收入 / 应交税费—应交增值税」两行；"
            "**含税金额、借方应收/银行存款不变**，不会改费用台账、工资、发票池；"
            "修正前自动备份全部台账；修正后写入操作日志。"
        )
        frame = pd.DataFrame([
            {
                "发票号码": item.get("invoice_no"),
                "日期": item.get("date"),
                "客户": item.get("client"),
                "含税金额": item.get("inclusive_amount"),
                "台账收入": item.get("ledger_exclusive"),
                "发票收入": item.get("invoice_exclusive"),
                "台账税额": item.get("ledger_tax"),
                "发票税额": item.get("invoice_tax"),
                "凭证": item.get("entry_no") or "无",
                "类型": item.get("kind"),
            }
            for item in mismatches
        ])
        st.dataframe(
            frame, hide_index=True, width="stretch",
            column_config={key: st.column_config.NumberColumn(format="¥%.2f") for key in ("含税金额", "台账收入", "发票收入", "台账税额", "发票税额")},
        )
        bad_journal = [item for item in mismatches if item.get("entry_no") and not item.get("journal_valid")]
        if bad_journal:
            st.warning("以下凭证无法自动识别收入/税额分录，需要人工核对：" + "、".join(str(item.get("invoice_no")) for item in bad_journal))
        st.caption("若你曾手动改过收入台账但没改凭证，这里也会识别为「仅凭证」并一并修正。")
        confirm = st.checkbox(
            "我确认按发票票面税额修正以上收入台账与对应凭证（修正前会自动备份）",
            key="income_tax_fix_confirm",
            disabled=bool(bad_journal) and len(bad_journal) == len(mismatches),
        )
        can_fix = confirm and any(item.get("journal_valid", True) for item in mismatches)
        if st.button(
            f"🛠 一键按发票票面税额修正（{len(mismatches)} 笔）",
            key="income_tax_fix_btn",
            type="primary",
            disabled=not can_fix,
            help="只修正收入台账收入/税额及对应凭证两行；含税金额和应收/银行不变；修正前自动备份。",
        ):
            result = invoice_tax_repair.repair_income_tax_mismatches([item["income_id"] for item in mismatches])
            cache.clear()
            if result.get("failed"):
                _flash(
                    f"已修正 {result.get('count', 0)} 笔，失败 {len(result.get('failed') or [])} 笔；"
                    + "；".join(f"{f.get('invoice_no')}：{f.get('error')}" for f in (result.get("failed") or [])[:5])
                    + "。修正前备份已生成，请查看失败原因后重试。",
                    "warning",
                )
            else:
                _flash(
                    f"已按发票票面税额修正 {result.get('count', 0)} 笔收入台账与凭证，差额合计 ¥{result.get('total_diff', 0):,.2f}；"
                    f"已自动备份 {len(result.get('backups') or [])} 个台账文件，并写入操作日志。"
                )
            st.rerun()


def _untagged_options(data: dict) -> tuple[list[str], dict[str, tuple[str, dict]]]:
    options: list[str] = []
    mapping: dict[str, tuple[str, dict]] = {}
    for kind, key, label in (("income", "income", "收入"), ("expense", "expense", "费用")):
        for index, row in enumerate((data.get("untagged_rows") or {}).get(key) or [], start=1):
            desc = str(row.get("description") or "（无描述）")[:28]
            option = f"{label} · {row.get('date') or '—'} · {row.get('party') or '—'} · {desc} · ¥{float(row.get('amount') or 0):,.2f}（{index}）"
            options.append(option)
            mapping[option] = (kind, row)
    return options, mapping


def _render_untagged_helper(data: dict) -> None:
    """未打标签时的操作指引 + 可直接在这里补标签。"""
    st.warning(
        f"本期有 {data['untagged']['income']} 笔收入、{data['untagged']['expense']} 笔费用未打项目标签。"
        "未打标签的收入会归入「未分类」；未打标签的费用会作为「公共费用」，不参与项目分摊（房租、社保、办公等公共费用留空是正常的）。",
        icon="🏷️",
    )
    with st.container(border=True):
        st.markdown("### 🏷️ 项目标签怎么补？")
        st.markdown(
            "**项目标签是什么？** 它不是会计科目，也不是税种；只是你希望「按项目看赚不赚钱」时，"
            "给收入/费用贴的一个名称。例如：`云图科技-税务数据平台`、`滇南数据-数据治理`。\n"
            "**规则：** 同一个项目的收入、直接费用要填**完全相同的项目名**；公共费用（房租、社保、办公等）可以留空，不参与项目分摊。"
        )
        options, mapping = _untagged_options(data)
        st.markdown("#### 方法一：直接在这里补（推荐，不用找表格）")
        if options:
            with st.form("analysis_untag_form"):
                selected = st.selectbox("选择要补标签的一笔记录", options, key="analysis_untag_record")
                project = st.text_input(
                    "项目名称",
                    key="analysis_untag_project",
                    placeholder="如：云图科技-税务数据平台；同一项目的收入/费用请填相同名称",
                )
                submitted = st.form_submit_button("保存项目标签", type="primary", width="content")
            if submitted:
                if not project.strip():
                    st.error("请填写项目名称，例如：云图科技-税务数据平台。")
                else:
                    kind, row = mapping[selected]
                    try:
                        if kind == "income":
                            LA.update_income(str(row["id"]), {"project": project.strip()})
                        else:
                            LA.update_expense(str(row["id"]), {"project": project.strip()})
                    except Exception as exc:  # noqa: BLE001
                        st.error(f"保存项目标签失败：{exc}")
                    else:
                        cache.clear()
                        _flash(f"已保存项目标签「{project.strip()}」，经营分析会自动刷新。")
                        st.rerun()
        else:
            st.caption("本期没有需要补标签的记录。")
        st.markdown("#### 方法二：到台账管理表格里补")
        st.markdown(
            "1. 点下方按钮进入「📒 台账管理」；\n"
            "2. 切到「💰 收入台账」或「🧾 费用台账」；\n"
            "3. 在明细表里找到 **「项目标签」** 列（收入表第 5 列、费用表第 4 列，可能需要向右横向滚动）；\n"
            "4. **双击**空白单元格，输入项目名称（和收入/费用保持一致）；\n"
            "5. 点表格下方的「💾 保存收入表格修改」/「💾 保存费用表格修改」；\n"
            "6. 回到「📊 经营分析」查看项目利润。"
        )
        if st.button("去台账管理补标签（会显示操作提示）", key="analysis_goto_ledger", width="content"):
            st.session_state["ledger_project_guide"] = True
            nav.goto(nav.PAGE_LEDGER)


def render() -> None:
    ui.page_header(
        "经营分析",
        "同一套台账，按项目/客户看收入、费用、利润和现金；管理口径，不用于纳税申报。",
        icon="📊",
    )
    st.caption(
        "给收入/费用打上「项目标签」后，这里才能按项目算利润；未打标签的公共费用不参与项目分摊。"
    )
    _show_flash()
    range_key = st.selectbox(
        "分析期间",
        list(analysis.RANGES),
        index=2,
        key="analysis_range",
        help="默认「本年」（1/1—12/31，全年）；需要时再切换到「本季度」或「本月」。",
    )
    data = analysis.build_analysis(range_key)
    st.markdown(f"#### 📅 当前分析期间：**{range_key}**（{data['start']} 至 {data['end']}）")
    if range_key != "本年":
        st.info(
            f"当前显示的是「{range_key}」数据，**不是全年**；看全年请把上方「分析期间」切到「本年」。",
            icon="📅",
        )
    _render_income_tax_fix(data)
    if data["untagged"]["total"]:
        _render_untagged_helper(data)
    else:
        with st.expander("❓ 项目标签怎么用？（新手必看）", expanded=False):
            st.markdown(
                "项目标签只是按项目看利润用的「分类名称」，不是会计科目。\n"
                "- 给同一项目的收入、直接费用填**完全相同**的项目名（如 `云图科技-税务数据平台`）；\n"
                "- 房租、社保、办公等公共费用可留空，作为「未分摊公共费用」；\n"
                "- 补标签可直接在本页下方「项目利润」或到「📒 台账管理」明细表的「项目标签」列双击填写；\n"
                "- 如果以后想补，台账管理表格下方也有保存按钮；填完回本页即可看到项目利润。"
            )
    ui.metric_row(
        [
            {"label": f"不含税收入（{range_key}）", "value": f"¥{data['revenue']:,.2f}"},
            {"label": f"费用合计（{range_key}）", "value": f"¥{data['expense']:,.2f}"},
            {"label": f"经营利润（{range_key}，估算）", "value": f"¥{data['profit']:,.2f}"},
            {"label": f"现金净流入（{range_key}）", "value": f"¥{data['cash']['net']:,.2f}"},
        ],
        columns=4,
    )
    st.caption(
        f"当前期间：{data['start']} 至 {data['end']}（{range_key}，按完整自然期间汇总）；"
        "默认「本年」；本月/本季度只统计对应期间，不能和全年发票/工资直接对比。"
        "月末工资（如 12-31）在期间内生成并同步后即计入，不必等到当天。"
    )
    st.caption(
        "口径：**收入 = 不含税收入；费用 = 含税金额**（小规模纳税人进项税不能抵扣，按价税合计计入成本）；"
        "工资要先在「员工与工资」生成工资表、确认凭证并**同步费用台账**后才计入。"
        "不要用含税开票收入直接减费用（含税收入里包含应缴增值税，不是利润）。"
    )
    tabs = st.tabs(["项目利润", "客户收入", "现金流", "应收应付"])
    with tabs[0]:
        if data["project_rows"]:
            frame = pd.DataFrame([
                {"项目": row["project"], "收入（不含税）": row["revenue"], "直接费用": row["cost"],
                 "项目利润（未分摊公共费用）": row["profit"], "收入笔数": row["income_count"], "费用笔数": row["expense_count"]}
                for row in data["project_rows"]
            ])
            st.dataframe(frame, hide_index=True, width="stretch", column_config={
                "收入（不含税）": st.column_config.NumberColumn(format="¥%.2f"),
                "直接费用": st.column_config.NumberColumn(format="¥%.2f"),
                "项目利润（未分摊公共费用）": st.column_config.NumberColumn(format="¥%.2f"),
            })
        else:
            st.info("本期还没有带项目标签的收入/费用。")
        st.caption(f"未分摊公共费用：¥{data.get('public_expense', 0):,.2f}；项目利润只扣同项目直接费用，不等于公司净利润。")
        with st.expander("口径说明", expanded=False):
            for note in data["notes"]:
                st.markdown(f"- {note}")
    with tabs[1]:
        if data["customer_rows"]:
            frame = _money_table(data["customer_rows"], {"customer": "客户", "revenue": "收入（不含税）", "count": "笔数"})
            st.dataframe(frame, hide_index=True, width="stretch", column_config={"收入（不含税）": st.column_config.NumberColumn(format="¥%.2f")})
        else:
            st.info("本期没有收入记录。")
    with tabs[2]:
        st.caption("按已导入银行流水汇总；余额为累计流水估算，不等于银行对账单余额。")
        cash = data["cash"]
        ui.metric_row([
            {"label": "流入", "value": f"¥{cash['in']:,.2f}"},
            {"label": "流出", "value": f"¥{cash['out']:,.2f}"},
            {"label": "净流入", "value": f"¥{cash['net']:,.2f}"},
            {"label": "累计余额（估算）", "value": f"¥{cash['balance']:,.2f}"},
        ], columns=4)
        st.caption(f"本期银行流水 {cash['count']} 笔。")
    with tabs[3]:
        cols = st.columns(2)
        cols[0].metric("应收未结", f"¥{data['ar_total']:,.2f}")
        cols[1].metric("应付未结", f"¥{data['ap_total']:,.2f}")
        rows = data["receivables"] + data["payables"]
        if rows:
            frame = pd.DataFrame([
                {"类型": i.get("kind"), "对方": i.get("counterparty"), "日期": i.get("date"),
                 "金额": i.get("amount"), "已结": i.get("settled_amount"),
                 "未结": round(float(i.get("amount") or 0) - float(i.get("settled_amount") or 0), 2),
                 "状态": i.get("status")}
                for i in rows
            ])
            st.dataframe(frame, hide_index=True, width="stretch", column_config={
                "金额": st.column_config.NumberColumn(format="¥%.2f"),
                "已结": st.column_config.NumberColumn(format="¥%.2f"),
                "未结": st.column_config.NumberColumn(format="¥%.2f"),
            })
        else:
            st.info("目前没有未结应收/应付。")
    if st.button("📤 导出经营分析 Excel", key="analysis_export", width="stretch"):
        try:
            path = analysis.export_analysis(range_key)
            st.session_state["_analysis_export"] = str(path)
            st.success(f"已生成：{path}")
        except Exception as exc:  # noqa: BLE001
            st.error(f"导出失败：{exc}")
    raw = st.session_state.get("_analysis_export")
    if raw and Path(raw).exists():
        downloads.download_or_save(
            "取用经营分析",
            file_path=Path(raw),
            file_name=Path(raw).name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="analysis_download",
        )
    st.caption("经营分析为管理口径，和税务申报口径可能不同；不要用它代替申报表。")
    theme.disclaimer()
