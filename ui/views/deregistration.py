"""🧾 公司注销向导：流程、数据体检、进度与资料导出（v1.63）。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from closing import deregistration
from ui.components import downloads, nav, theme, ui

_PAGES = {
    "settings": nav.PAGE_SETTINGS,
    "filing": nav.PAGE_FILING,
    "payroll": nav.PAGE_PAYROLL,
    "settlement": nav.PAGE_SETTLEMENT,
    "collector": nav.PAGE_COLLECTOR,
    "archive_center": nav.PAGE_ARCHIVE_CENTER,
}


def _render_steps(plan: dict) -> None:
    st.caption("简易注销/一般注销条件以当地市场监管、税务口径为准；勾选进度会自动保存。")
    mode = st.radio("注销方式", ["简易注销", "一般注销"], index=0 if plan["progress"].get("mode") != "一般注销" else 1, key="dereg_mode")
    if mode != plan["progress"].get("mode"):
        deregistration.save_progress(plan["progress"]["steps"], mode=mode)
        st.rerun()
    steps = deregistration.steps_for(mode)
    guide = deregistration.mode_guide(mode)
    st.info(guide["summary"], icon="ℹ️")
    with st.container(border=True):
        st.markdown(f"**当前方式：{guide['label']}**")
        st.markdown(f"- 公告：{guide['announcement']}")
        st.markdown("- 主要材料：" + "、".join(guide.get("documents") or []))
        for warning in guide.get("warnings") or []:
            st.warning(warning, icon="⚠️")
    for index, step in enumerate(steps, start=1):
        with st.container(border=True):
            checked = bool(plan["progress"]["steps"][index - 1])
            st.markdown(f"### {'✅' if checked else '⬜'} 第 {index} 步 · {step['title']}")
            st.write(step["summary"])
            with st.expander("具体做什么", expanded=not checked):
                for bullet in step.get("bullets") or []:
                    st.markdown(f"- {bullet}")
                links = step.get("links") or []
                if links:
                    cols = st.columns(len(links))
                    for col, (label, url) in zip(cols, links):
                        with col:
                            st.link_button(label, url, width="stretch")
                page = _PAGES.get(str(step.get("page") or ""))
                if page:
                    if st.button(f"去处理：{page}", key=f"dereg_goto_{step['key']}", width="stretch"):
                        nav.goto(page)
            value = st.checkbox("这一步已完成", value=checked, key=f"dereg_step_{index}")
            if value != checked:
                plan["progress"]["steps"][index - 1] = value
                deregistration.save_progress(plan["progress"]["steps"], mode=mode)


def _render_checks(plan: dict) -> None:
    st.caption("本地数据体检，不代表税务机关清税结论；注销前请以税务/市场监管要求为准。")
    for item in plan["checks"]:
        with st.container(border=True):
            cols = st.columns([1, 5, 3])
            with cols[0]:
                st.markdown("✅" if item["status"] == "ok" else "⚠️")
            with cols[1]:
                st.markdown(f"**{item['label']}**")
                st.caption(str(item.get("detail") or ""))
            with cols[2]:
                page = _PAGES.get(str(item.get("page") or ""))
                if page and item["status"] != "ok":
                    if st.button("去处理", key=f"dereg_fix_{item['key']}", width="stretch"):
                        nav.goto(page)


def _render_export(plan: dict) -> None:
    st.caption("把流程清单和本地数据体检导出，交给会计/代办或留档。")
    if st.button("📤 生成注销清单 Excel", key="dereg_export", width="stretch"):
        try:
            path = deregistration.export_checklist()
            st.session_state["_dereg_export"] = str(path)
            st.success(f"已生成：{path}")
        except Exception as exc:  # noqa: BLE001
            st.error(f"导出失败：{exc}")
    raw = st.session_state.get("_dereg_export")
    if raw and Path(raw).exists():
        downloads.download_or_save(
            "取用注销清单",
            file_path=Path(raw),
            file_name=Path(raw).name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="dereg_download",
        )
    st.info("注销完成后建议先做数据备份/交接包，再考虑删除账套；不要直接删除 data/ 目录。")


def render() -> None:
    ui.page_header(
        "公司注销",
        "按步骤完成税务、社保、工商、银行、印章和资料归档；系统只做引导和本地数据核对，不代替实际注销。",
        icon="🧾",
    )
    st.warning(
        "公司注销涉及税务清税、市场监管、社保、银行、印章等外部流程；各地材料和顺序不同。"
        "本页不能代替电子税务局/市场监管的正式办理，请以主管机关要求为准。",
        icon="⚠️",
    )
    plan = deregistration.build_plan()
    ui.metric_row(
        [
            {"label": "流程进度", "value": f"{plan['done']} / {plan['total']}"},
            {"label": "完成度", "value": f"{plan['percent']}%"},
            {"label": "数据需处理", "value": f"{plan['warning_count']} 项"},
        ],
        columns=3,
    )
    tabs = st.tabs(["📋 注销流程", "🩺 数据体检", "📤 导出/留档"])
    with tabs[0]:
        _render_steps(plan)
    with tabs[1]:
        _render_checks(plan)
    with tabs[2]:
        _render_export(plan)
    st.caption(plan["disclaimer"])
    theme.disclaimer()
