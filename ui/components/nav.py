"""页面导航常量与跳转工具。

侧边栏使用 ``st.radio``（而不是 ``st.navigation``），以便 ``AppTest`` 可靠地
切换页面做冒烟测试。页面内「快捷入口」按钮通过 :func:`goto` 设置待跳转页面，
由入口脚本在下一次 rerun 时消费，避免直接改写已实例化 widget 的 session_state。
"""

from __future__ import annotations

from typing import Iterator

import streamlit as st

PAGE_DASHBOARD = "🏠 首页驾驶舱"
PAGE_ONBOARDING = "🚀 新手引导"
PAGE_CALENDAR = "🗓️ 报税日历"
PAGE_LEDGER = "📒 台账管理"
PAGE_BUSINESS_ANALYSIS = "📊 经营分析"
PAGE_PAYROLL = "👥 员工与工资"
PAGE_CORRECTION = "🧯 离职与纠错"
PAGE_INGEST = "📥 票据与流水"
PAGE_INVOICE = "🧾 发票合规"
PAGE_COLLECTOR = "📬 发票归集"
PAGE_AUTOMATION = "⚡ AI 代办"
PAGE_CALCULATOR = "🧮 算税工作台"
PAGE_FILING = "📋 申报填报"
PAGE_SETTLEMENT = "📊 汇算清缴"
PAGE_CHECK = "🔍 申报核对"
PAGE_GUIDE = "📖 操作指引"
PAGE_RECOVERY = "🆘 资料找回"
PAGE_ARCHIVE_CENTER = "🗂️ 资料中心"
PAGE_DRAFT_CENTER = "📝 申报草稿中心"
PAGE_FIN_STATEMENTS = "📊 财务报表"
PAGE_DEREGISTRATION = "🧾 公司注销"
PAGE_POLICIES = "📚 政策知识库"
PAGE_ASSISTANT = "🤖 AI 助手"
PAGE_SETTINGS = "⚙️ 设置"

#: 侧边栏顺序（标签, 视图模块）
PAGES: list[tuple[str, str]] = [
    (PAGE_DASHBOARD, "ui.views.dashboard"),
    (PAGE_ONBOARDING, "ui.views.onboarding"),
    (PAGE_CALENDAR, "ui.views.tax_calendar"),
    (PAGE_LEDGER, "ui.views.ledger"),
    (PAGE_BUSINESS_ANALYSIS, "ui.views.business_analysis"),
    (PAGE_PAYROLL, "ui.views.payroll"),
    (PAGE_CORRECTION, "ui.views.correction"),
    (PAGE_INGEST, "ui.views.ingest"),
    (PAGE_INVOICE, "ui.views.invoice_check"),
    (PAGE_COLLECTOR, "ui.views.invoice_collector"),
    (PAGE_AUTOMATION, "ui.views.automation"),
    (PAGE_CALCULATOR, "ui.views.calculator"),
    (PAGE_FILING, "ui.views.filing"),
    (PAGE_SETTLEMENT, "ui.views.settlement"),
    (PAGE_CHECK, "ui.views.check"),
    (PAGE_GUIDE, "ui.views.guides"),
    (PAGE_RECOVERY, "ui.views.recovery"),
    (PAGE_ARCHIVE_CENTER, "ui.views.archive_center"),
    (PAGE_DRAFT_CENTER, "ui.views.draft_center"),
    (PAGE_FIN_STATEMENTS, "ui.views.fin_statement"),
    (PAGE_DEREGISTRATION, "ui.views.deregistration"),
    (PAGE_POLICIES, "ui.views.policies"),
    (PAGE_ASSISTANT, "ui.views.assistant"),
    (PAGE_SETTINGS, "ui.views.settings"),
]

#: 侧边栏分组（按重要程度/使用频率）
NAV_GROUPS: list[tuple[str, list[str]]] = [
    ("开始", [PAGE_DASHBOARD, PAGE_CALENDAR, PAGE_ONBOARDING]),
    ("日常记账", [PAGE_LEDGER, PAGE_BUSINESS_ANALYSIS, PAGE_INGEST, PAGE_COLLECTOR, PAGE_INVOICE]),
    ("每月 / 每季必做", [PAGE_DRAFT_CENTER, PAGE_AUTOMATION, PAGE_PAYROLL, PAGE_FILING, PAGE_CHECK]),
    ("季度 / 年度", [PAGE_CALCULATOR, PAGE_FIN_STATEMENTS, PAGE_SETTLEMENT, PAGE_DEREGISTRATION]),
    ("异常处理", [PAGE_CORRECTION]),
    ("学习与帮助", [PAGE_GUIDE, PAGE_RECOVERY, PAGE_ARCHIVE_CENTER, PAGE_POLICIES, PAGE_ASSISTANT]),
    ("系统", [PAGE_SETTINGS]),
]

PAGE_LABELS: list[str] = [label for label, _ in PAGES]
PAGE_MODULES: dict[str, str] = dict(PAGES)

#: session_state 中的导航键
NAV_KEY = "nav"
GOTO_KEY = "_goto"


def goto(page: str) -> None:
    """请求跳转到指定页面并立即 rerun。"""
    if page in PAGE_MODULES:
        st.session_state[GOTO_KEY] = page
    st.rerun()


def resolve_goto() -> None:
    """在渲染 radio 之前消费待跳转页面（必须在 radio 实例化前调用）。"""
    pending = st.session_state.pop(GOTO_KEY, None)
    if pending in PAGE_MODULES:
        st.session_state[NAV_KEY] = pending


def iter_pages() -> Iterator[tuple[str, str]]:
    return iter(PAGES)
