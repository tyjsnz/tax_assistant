"""UI 冒烟测试：入口渲染、逐页切换与关键交互不崩溃。

约束（与 docs/CONTRACTS.md 第 6 节一致）：
* 使用 ``streamlit.testing.v1.AppTest`` 在进程内运行真实入口脚本；
* 测试环境无 DeepSeek API Key、台账初始为空，页面不得崩溃；
* 页面级兜底会把异常转成 ``st.error``，因此除断言无异常外，还要断言不出现页面错误提示。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import config

APP_PATH = str(Path(__file__).resolve().parents[1] / "ui" / "streamlit_app.py")

PAGES = [
    "🏠 首页驾驶舱",
    "🚀 新手引导",
    "🗓️ 报税日历",
    "📒 台账管理",
    "📊 经营分析",
    "👥 员工与工资",
    "🧯 离职与纠错",
    "📥 票据与流水",
    "🧾 发票合规",
    "📬 发票归集",
    "⚡ AI 代办",
    "🧮 算税工作台",
    "📋 申报填报",
    "📊 汇算清缴",
    "🔍 申报核对",
    "📖 操作指引",
    "🆘 资料找回",
    "🗂️ 资料中心",
    "📝 申报草稿中心",
    "📊 财务报表",
    "🧾 公司注销",
    "📚 政策知识库",
    "🤖 AI 助手",
    "⚙️ 设置",
]

TIMEOUT = 180


def _new_app() -> AppTest:
    """创建并首次运行应用。"""
    at = AppTest.from_file(APP_PATH, default_timeout=TIMEOUT)
    at.run()
    return at


def _goto(at: AppTest, page: str) -> None:
    """点击侧边栏分组导航中的页面按钮。"""
    at.button(key=f"nav_btn_{page}").click().run()


def _assert_clean(at: AppTest, context: str = "") -> None:
    """断言：无未捕获异常、无页面级错误提示。"""
    exceptions = [f"{item.type}: {item.value}" for item in at.exception]
    errors = [item.value for item in at.error]
    assert not exceptions, f"{context} 出现未捕获异常：{exceptions}"
    assert not errors, f"{context} 出现页面错误提示：{errors}"


def test_app_renders() -> None:
    """入口脚本可以正常渲染，侧边栏包含全部 24 个页面。"""
    at = _new_app()
    _assert_clean(at, "首页")
    labels = [button.label for button in at.button]
    for page in PAGES:
        assert page in labels


def test_switch_all_pages() -> None:
    """逐个切换侧边栏页面，均不出现异常或页面级错误。"""
    at = _new_app()
    for page in PAGES:
        _goto(at, page)
        _assert_clean(at, page)


def test_calculator_shows_disclaimer_and_results() -> None:
    """算税工作台：输入金额后出结果，且结果下方有免责声明。"""
    at = _new_app()
    _goto(at, "🧮 算税工作台")
    _assert_clean(at, "算税工作台")

    at.number_input(key="calc_vat_total").set_value(20600.0).run()
    _assert_clean(at, "算税工作台（输入金额后）")
    metric_values = [metric.value for metric in at.metric]
    assert any("¥" in str(value) for value in metric_values), "应展示带 ¥ 的算税指标"
    html_text = "\n".join(element.value for element in at.html)
    assert "仅供参考" in html_text


def test_ledger_page_has_four_tabs_and_editor() -> None:
    """台账管理：四个 tab 均在，空数据时有友好空态。"""
    at = _new_app()
    _goto(at, "📒 台账管理")
    _assert_clean(at, "台账管理")
    labels = [tab.label for tab in at.tabs]
    assert any("收入" in label for label in labels)
    assert any("费用" in label for label in labels)
    assert any("研发" in label for label in labels)
    assert any("合同" in label for label in labels)
    # 台账页不再出现加载示例按钮；示例数据入口统一在 设置 → 数据管理。
    seed_buttons = [button for button in at.button if "示例数据" in button.label]
    assert not seed_buttons, "台账页不应再提供示例数据按钮，示例统一在设置→数据管理加载"


def _seed_demo_via_settings(at: AppTest | None = None) -> AppTest:
    """通过「设置 → 数据管理」加载示例数据（唯一入口）。"""
    at = at or _new_app()
    _goto(at, "⚙️ 设置")
    _assert_clean(at, "设置（加载示例前）")
    at.button(key="settings_seed").click().run()
    _assert_clean(at, "设置（加载示例后）")
    return at


def _pin_analysis_to_demo_year(monkeypatch) -> None:
    """示例数据固定为 2026 年；跨年运行时把经营分析“今天”固定为 2026-12-31。"""
    from datetime import date as _date

    from management import analysis

    class _FakeDate(_date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 31)

    monkeypatch.setattr(analysis, "date", _FakeDate)

    try:
        from ledger import invoice_tax_repair

        monkeypatch.setattr(invoice_tax_repair, "today", lambda: _date(2026, 12, 31), raising=False)
    except Exception:  # noqa: BLE001
        pass


def test_load_demo_data_from_settings() -> None:
    """示例数据只在设置→数据管理加载，加载后台账与票据池均有数据。"""
    pytest.importorskip("ledger.seed")
    at = _seed_demo_via_settings()
    import ledger

    assert ledger.table("income").count() > 0, "设置中加载示例后应有收入台账"
    assert ledger.table("invoices").count() >= 2, "设置中加载示例后应有示例发票"
    assert ledger.table("bank_transactions").count() >= 3, "设置中加载示例后应有示例流水"
    assert at.button(key="settings_seed").disabled, "已有数据后加载示例按钮应禁用，避免混用"
    _goto(at, "📒 台账管理")
    _assert_clean(at, "加载示例数据后进入台账管理")
    assert at.data_editor, "加载示例数据后台账页应展示可编辑表格"


def test_filing_generate_bundle() -> None:
    """申报填报：生成申报表后逐表展示且无错误（依赖 filing.registry）。"""
    pytest.importorskip("filing.registry")
    at = _new_app()
    _goto(at, "📋 申报填报")
    _assert_clean(at, "申报填报")
    generate = [button for button in at.button if "生成申报表" in button.label]
    assert generate, "申报填报页应有「生成申报表」按钮"
    generate[0].click().run()
    _assert_clean(at, "生成申报表后")
    assert at.expander, "生成后应逐表展示申报表 expander"


def test_assistant_offline_reply() -> None:
    """AI 助手：无 API Key 时给出离线模式提示，发送消息不崩溃。"""
    at = _new_app()
    _goto(at, "🤖 AI 助手")
    _assert_clean(at, "AI 助手")
    infos = "\n".join(item.value for item in at.info)
    assert "离线模式" in infos, "无 API Key 时应提示离线模式"
    assert at.chat_input, "AI 助手页应有对话输入框"
    at.chat_input[0].set_value("这个季度开了 8 万普票，增值税怎么算？").run()
    _assert_clean(at, "AI 助手发送消息后")


def test_settings_masks_api_key() -> None:
    """设置页：展示脱敏状态，且 API Key 通过密码输入框填写。"""
    at = _new_app()
    _goto(at, "⚙️ 设置")
    _assert_clean(at, "设置")
    captions = "\n".join(item.value for item in at.caption)
    assert "未配置" in captions or "已配置" in captions
    api_input = at.text_input(key="settings_api_key_value")
    assert api_input is not None, "设置页应提供 API Key 输入框"
    assert api_input.value == "", "API Key 输入框不应回显明文"
    assert not at.error


def test_ingest_page_renders_empty() -> None:
    """票据与流水：空数据下正常渲染上传区、匹配区、池 tabs 与免责声明。"""
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（空数据）")

    labels = [button.label for button in at.button]
    assert not any("一键加载示例" in label for label in labels), "票据页不应再提供加载示例入口"
    assert any("保存流水到流水池" in label for label in labels), "应提供手动录入单笔银行流水的按钮"
    assert any("自动匹配" in label for label in labels), "应提供「自动匹配」按钮"
    assert any("解析并入库" in label for label in labels), "应提供「解析并入库」按钮"
    assert any("导入流水" in label for label in labels), "应提供「导入流水」按钮"
    assert len(at.file_uploader) >= 2, "应提供发票与银行流水两个上传控件"
    tab_labels = [tab.label for tab in at.tabs]
    assert any("发票池" in label for label in tab_labels)
    assert any("银行流水池" in label for label in tab_labels)
    html_text = "\n".join(element.value for element in at.html)
    assert "仅供参考" in html_text, "票据页底部必须展示免责声明"


def test_ingest_load_demo_pool() -> None:
    """票据与流水：点击「一键加载示例」后票据池/流水池有数据、生成匹配建议，且无异常。"""
    pytest.importorskip("ingest.demo")
    import ledger

    at = _seed_demo_via_settings()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（加载示例后）")

    assert ledger.table("invoices").count() >= 2, "示例发票应已入库"
    assert ledger.table("bank_transactions").count() >= 3, "示例流水应已入库"
    assert ledger.table("matches").count() >= 1, "示例数据应生成匹配建议"
    assert at.data_editor, "加载示例后应展示匹配建议/票据池表格"

    # 再次点击自动匹配不崩溃（已存在的组合会跳过）
    match_buttons = [button for button in at.button if "自动匹配" in button.label]
    assert match_buttons
    match_buttons[0].click().run()
    _assert_clean(at, "票据与流水（自动匹配后）")


def test_ingest_confirm_all_generates_ledger() -> None:
    """票据与流水：加载示例 → 确认全部建议入账 → 台账出现收入/费用记录与凭证。"""
    pytest.importorskip("ingest.demo")
    pytest.importorskip("ingest.matcher")
    import ledger

    at = _seed_demo_via_settings()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（确认前）")

    before = ledger.table("income").count() + ledger.table("expense").count()
    confirm_buttons = [button for button in at.button if "确认全部建议" in button.label]
    assert confirm_buttons, "应提供「确认全部建议」批量入账按钮"
    confirm_buttons[0].click().run()
    _assert_clean(at, "票据与流水（确认入账后）")

    after = ledger.table("income").count() + ledger.table("expense").count()
    assert after > before, "确认匹配合成后台账应出现收入/费用记录"
    booked = [
        row
        for row in ledger.table("invoices").read()
        if str(row.get("status")) == "已入账"
    ]
    assert booked, "确认后发票状态应更新为「已入账」"
    assert ledger.table("journal_entries").count() > 0, "确认后应生成记账凭证"
    captions = "\n".join(caption.value for caption in at.caption)
    assert "台账与凭证" in captions, "确认后应展示生成的台账与凭证号提示"


def test_dashboard_closing_card_renders_empty() -> None:
    """首页驾驶舱：空数据下「期间结账」卡片正常渲染（当前/上月状态、结账/反结账入口）。"""
    at = _new_app()
    _goto(at, "🏠 首页驾驶舱")
    _assert_clean(at, "首页（结账卡片）")

    labels = [button.label for button in at.button]
    assert any("立即结账" in label for label in labels), "首页应有「立即结账」按钮"
    assert any("反结账" in label for label in labels), "首页应有「反结账」按钮"
    metric_labels = [metric.label for metric in at.metric]
    assert any("当前月" in label for label in metric_labels), "结账卡片应展示当前月状态"
    assert any("上月" in label for label in metric_labels), "结账卡片应展示上月状态"
    assert any("最近已结账" in label for label in metric_labels), "结账卡片应展示最近已结账月份"


def test_settings_data_management_renders() -> None:
    """设置页数据管理：备份 / 恢复 / 归档区域渲染正常，无错误提示。"""
    at = _new_app()
    _goto(at, "⚙️ 设置")
    _assert_clean(at, "设置（数据管理）")

    labels = [button.label for button in at.button]
    assert any("创建备份" in label for label in labels), "数据管理应有「创建备份」按钮"
    assert any("预览备份内容" in label for label in labels), "数据管理应有备份预览按钮"
    assert any("清空全部台账" in label for label in labels), "数据管理应有清空台账入口"
    captions = "\n".join(caption.value for caption in at.caption)
    assert "备份" in captions or "归档" in captions
    html_text = "\n".join(element.value for element in at.html)
    assert "仅供参考" in html_text, "设置页应展示免责声明"

    # 后端就绪时：创建备份按钮可点击且不崩溃（临时数据目录）
    create_buttons = [button for button in at.button if button.label == "🗄️ 创建备份"]
    if create_buttons and not create_buttons[0].disabled:
        create_buttons[0].click().run()
        _assert_clean(at, "设置（创建备份后）")


def test_filing_archive_panel_renders_and_click_safe() -> None:
    """申报填报：归档按钮与状态徽标渲染正常；按钮可点击时点击不异常。"""
    at = _new_app()
    _goto(at, "📋 申报填报")
    _assert_clean(at, "申报填报（归档面板）")

    labels = [button.label for button in at.button]
    assert any("归档本期申报包" in label for label in labels), "申报页应有「归档本期申报包」按钮"
    assert any("校验归档" in label for label in labels), "申报页应有「校验归档」按钮"
    metric_labels = [metric.label for metric in at.metric]
    assert any("期间结账状态" in label for label in metric_labels), "申报页应展示期间结账状态"
    assert any("申报包归档" in label for label in metric_labels), "申报页应展示归档状态"

    archive_buttons = [button for button in at.button if "归档本期申报包" in button.label]
    if archive_buttons and not archive_buttons[0].disabled:
        archive_buttons[0].click().run()
        _assert_clean(at, "申报填报（归档后）")


def test_sidebar_company_switcher_renders() -> None:
    """侧边栏存在公司切换器，并展示当前公司地区与城建税税率。"""
    import workspace

    at = _new_app()
    _assert_clean(at, "首页（公司切换器）")
    switcher = at.selectbox(key="company_switch")
    assert switcher is not None, "侧边栏应有「当前公司」切换器"
    assert str(switcher.value) == str(workspace.active_company_id())
    captions = "\n".join(caption.value for caption in at.caption)
    assert "城建税" in captions, "侧边栏应展示城建税税率"
    assert "地区" in captions, "侧边栏应展示公司地区"


def test_settings_company_tab_renders() -> None:
    """设置页「企业信息」tab：当前公司表单、地区预设、公司列表、新建公司、工作区信息均渲染。"""
    at = _new_app()
    _goto(at, "⚙️ 设置")
    _assert_clean(at, "设置（企业信息）")

    assert at.text_input(key="settings_company_name") is not None
    assert at.selectbox(key="settings_company_region") is not None, "应有地区预设选择框"
    labels = [button.label for button in at.button]
    assert any("保存当前公司信息" in label for label in labels)
    assert any("新建公司" in label for label in labels)
    assert any("切换" in label for label in labels)
    assert any("删除" in label for label in labels)
    captions = "\n".join(caption.value for caption in at.caption)
    assert "当前地区" in captions
    assert "城建税" in captions
    assert "工作区" in "\n".join(markdown.value for markdown in at.markdown)


def test_switch_company_via_sidebar() -> None:
    """预置第二家公司后通过侧边栏切换：active_company_id 改变、数据目录隔离、各页正常渲染。"""
    import workspace

    workspace.ensure_default()
    record = workspace.add_company(
        {"name": "第二家测试公司", "short_name": "测试二", "region_id": "yunnan-county-town"},
        activate_new=False,
    )
    second_id = str(record["id"])
    first_id = workspace.active_company_id()
    assert first_id != second_id

    at = _new_app()
    switcher = at.selectbox(key="company_switch")
    assert len(switcher.options) >= 2

    at.selectbox(key="company_switch").set_value(second_id).run()
    _assert_clean(at, "切换公司后")

    assert workspace.active_company_id() == second_id, "切换后 active_company_id 应更新"
    assert str(config.DATA_DIR).endswith(second_id), "DATA_DIR 应切到新公司账套目录"
    captions = "\n".join(caption.value for caption in at.caption)
    assert "县城" in captions or "5%" in captions, "侧边栏地区应随公司切换"

    for page in ("🏠 首页驾驶舱", "📒 台账管理", "🧮 算税工作台", "⚙️ 设置"):
        _goto(at, page)
        _assert_clean(at, f"切换公司后渲染{page}")


def test_settings_create_company_via_form() -> None:
    """设置页新建公司表单：填写名称提交后公司列表增加，且不出现页面错误。"""
    import workspace

    workspace.ensure_default()
    before = len(workspace.list_companies())
    at = _new_app()
    _goto(at, "⚙️ 设置")
    _assert_clean(at, "设置（新建公司前）")

    at.text_input(key="settings_new_company_name").set_value("UI 新建测试公司")
    at.text_input(key="settings_new_company_short").set_value("UI测试")
    at.selectbox(key="settings_new_company_region").set_value("generic-county-town")
    [button for button in at.button if button.label == "新建公司"][0].click().run()
    _assert_clean(at, "设置（新建公司后）")

    companies = workspace.list_companies()
    assert len(companies) == before + 1, "新建公司后公司数量应增加"
    created = next((item for item in companies if item.get("name") == "UI 新建测试公司"), None)
    assert created is not None
    assert created.get("region_id") == "generic-county-town"


def test_payroll_page_renders_empty() -> None:
    """员工与工资：空数据下三个 tab 与关键按钮正常渲染。"""
    at = _new_app()
    _goto(at, "👥 员工与工资")
    _assert_clean(at, "员工与工资（空数据）")

    tab_labels = [tab.label for tab in at.tabs]
    assert any("员工管理" in label for label in tab_labels)
    assert any("月度工资表" in label for label in tab_labels)
    assert any("扣缴申报辅助表" in label for label in tab_labels)

    labels = [button.label for button in at.button]
    assert any("保存员工" in label for label in labels), "应有新增员工表单"
    assert any("生成工资表" in label for label in labels), "应有「生成工资表」按钮"
    assert any("重新计算个税" in label for label in labels), "应有「重新计算个税」按钮"
    assert any("确认并生成凭证" in label for label in labels), "应有「确认并生成凭证」按钮"
    assert any("标记已申报" in label for label in labels), "应有「标记已申报」按钮"
    assert any("生成辅助表" in label for label in labels), "应有「生成辅助表」按钮"
    assert any("生成 Excel" in label for label in labels), "应有「生成 Excel」按钮"
    html_text = "\n".join(element.value for element in at.html)
    assert "仅供参考" in html_text, "页面底部必须展示免责声明"


def test_payroll_employee_create_and_payroll_flow() -> None:
    """员工建档 → 生成工资表 → 重算个税 → 确认凭证 → 标记已申报。"""
    pytest.importorskip("ledger.employees")
    pytest.importorskip("ledger.payroll")
    import ledger
    from ui.components import payroll_api as PA

    at = _new_app()
    _goto(at, "👥 员工与工资")
    _assert_clean(at, "员工与工资（建档前）")

    at.text_input(key="payroll_new_name").set_value("张三")
    at.text_input(key="payroll_new_no").set_value("E001")
    at.text_input(key="payroll_new_department").set_value("技术部")
    at.number_input(key="payroll_new_social").set_value(8000.0)
    at.number_input(key="payroll_new_fund").set_value(8000.0)
    [button for button in at.button if button.label == "保存员工"][0].click().run()
    _assert_clean(at, "员工与工资（建档后）")
    assert ledger.table("employees").count() == 1, "员工建档后应有 1 条员工记录"

    month = PA.current_month_key()
    build_buttons = [button for button in at.button if button.label == "🧮 生成工资表"]
    if build_buttons and not build_buttons[0].disabled:
        build_buttons[0].click().run()
        _assert_clean(at, "员工与工资（生成工资表后）")
    assert ledger.table("payroll").count() >= 1, "生成工资表后应有工资记录"

    # 数据编辑器无法被 AppTest 驱动：用后端接口准备非零工资数据后再走 UI 确认流程
    from ui.components import payroll_api as payroll_helper

    for row in ledger.table("payroll").read():
        payroll_helper.update_payroll_row(
            row["id"],
            {
                "gross_salary": 12000.0,
                "social_insurance": 800.0,
                "housing_fund": 800.0,
                "special_deduction": 0.0,
                "other_deduction": 0.0,
            },
        )
    payroll_helper.recalc_period(month)
    at.run()
    _assert_clean(at, "员工与工资（准备工资数据后）")

    recalc = [button for button in at.button if "重新计算个税" in button.label]
    if recalc and not recalc[0].disabled:
        recalc[0].click().run()
        _assert_clean(at, "员工与工资（重算个税后）")

    confirm = [button for button in at.button if "确认并生成凭证" in button.label]
    if confirm and not confirm[0].disabled:
        confirm[0].click().run()
        _assert_clean(at, "员工与工资（确认工资表后）")
        assert ledger.table("journal_entries").count() >= 1, "确认工资表后应生成凭证"

    declare = [button for button in at.button if "标记已申报" in button.label]
    if declare and not declare[0].disabled:
        declare[0].click().run()
        _assert_clean(at, "员工与工资（标记已申报后）")
        payroll_rows = ledger.table("payroll").read()
        assert payroll_rows and all(str(row.get("status")) == "已申报" for row in payroll_rows)


def test_payroll_zero_declaration() -> None:
    """无工资月份：确认后才可点击「确认本月无工资（零申报）」。"""
    pytest.importorskip("ledger.payroll")
    import ledger

    at = _new_app()
    _goto(at, "👥 员工与工资")
    confirm = [item for item in at.checkbox if item.key == "payroll_zero_confirm"]
    assert confirm, "应有零申报确认勾选"
    confirm[0].set_value(True).run()
    zero_buttons = [button for button in at.button if "确认本月无工资" in button.label]
    assert zero_buttons, "应提供「确认本月无工资（零申报）」按钮"
    if zero_buttons[0].disabled:
        pytest.skip("零申报后端未就绪（按钮禁用）")
    zero_buttons[0].click().run()
    _assert_clean(at, "员工与工资（零申报后）")
    rows = ledger.table("payroll").read()
    assert any(str(row.get("employee_id")) == "ZERO" for row in rows), "零申报应写入 ZERO 记录"


def test_payroll_iit_return_and_export() -> None:
    """扣缴申报辅助表：生成辅助表与导出 Excel 按钮可点击且不异常。"""
    pytest.importorskip("filing.iit_return")
    from ui.components import payroll_api as PA

    at = _new_app()
    _goto(at, "👥 员工与工资")
    build = [button for button in at.button if button.label == "📋 生成辅助表"]
    assert build, "应有「生成辅助表」按钮"
    if build[0].disabled:
        pytest.skip("辅助表后端未就绪（按钮禁用）")
    build[0].click().run()
    _assert_clean(at, "员工与工资（生成辅助表后）")

    export = [button for button in at.button if button.label == "📊 生成 Excel"]
    assert export, "应有「生成 Excel」按钮"
    if not export[0].disabled:
        export[0].click().run()
        _assert_clean(at, "员工与工资（导出 Excel 后）")
        assert at.download_button, "导出后应出现下载按钮"


def _settlement_year() -> str:
    """页面默认汇算年度（与 settlement_api.current_year 一致）。"""
    from ui.components import settlement_api

    return settlement_api.current_year()


def test_settlement_page_renders_empty() -> None:
    """汇算清缴：空数据下五个 tab 与关键按钮正常渲染。"""
    at = _new_app()
    _goto(at, "📊 汇算清缴")
    _assert_clean(at, "汇算清缴（空数据）")

    tab_labels = [tab.label for tab in at.tabs]
    assert any("年度数据" in label for label in tab_labels)
    assert any("纳税调整" in label for label in tab_labels)
    assert any("亏损弥补" in label for label in tab_labels)
    assert any("申报辅助表" in label for label in tab_labels)
    assert any("检查清单" in label for label in tab_labels)

    labels = [button.label for button in at.button]
    assert any("保存年度输入" in label for label in labels), "应有「保存年度输入」按钮"
    assert any("计算汇算结果" in label for label in labels), "应有「计算汇算结果」按钮"
    assert any("添加调整项" in label for label in labels), "应有「添加调整项」按钮"
    assert any("添加亏损记录" in label for label in labels), "应有「添加亏损记录」按钮"
    assert any("生成辅助表" in label for label in labels), "应有「生成辅助表」按钮"
    assert any("生成 Excel" in label for label in labels), "应有「生成 Excel」按钮"
    assert at.selectbox(key="settlement_year") is not None
    html_text = "\n".join(element.value for element in at.html)
    assert "仅供参考" in html_text, "页面底部必须展示免责声明"


def test_settlement_save_inputs_and_compute() -> None:
    """保存年度补充输入 → 计算汇算结果 → 添加手工纳税调整。"""
    pytest.importorskip("ledger.settlement")
    import ledger

    year = _settlement_year()
    at = _new_app()
    _goto(at, "📊 汇算清缴")
    _assert_clean(at, "汇算清缴（输入前）")

    at.number_input(key=f"settlement_ent_{year}").set_value(10000.0)
    at.number_input(key=f"settlement_prepaid_{year}").set_value(5000.0)
    [button for button in at.button if button.label == "💾 保存年度输入"][0].click().run()
    _assert_clean(at, "汇算清缴（保存输入后）")
    assert ledger.table("annual_settlements").count() >= 1, "保存年度输入后应有 annual_settlements 记录"

    compute_buttons = [button for button in at.button if button.label == "🧮 计算汇算结果"]
    assert compute_buttons, "应有「计算汇算结果」按钮"
    if compute_buttons[0].disabled:
        pytest.skip("汇算计算后端未就绪（按钮禁用）")
    compute_buttons[0].click().run()
    _assert_clean(at, "汇算清缴（计算后）")
    metric_labels = [metric.label for metric in at.metric]
    assert any("应纳税所得额" in label for label in metric_labels)
    assert any("应纳所得税额" in label for label in metric_labels)

    # 添加手工纳税调整
    at.number_input(key=f"settlement_adj_amount_{year}").set_value(5000.0)
    add_buttons = [button for button in at.button if button.label == "添加调整项"]
    assert add_buttons
    add_buttons[0].click().run()
    _assert_clean(at, "汇算清缴（添加纳税调整后）")
    assert ledger.table("tax_adjustments").count() >= 1, "添加后应有纳税调整记录"


def test_settlement_annual_return_and_export() -> None:
    """年度申报辅助表：生成辅助表与导出 Excel 按钮可点击且不异常。"""
    pytest.importorskip("filing.cit_annual")
    year = _settlement_year()
    at = _new_app()
    _goto(at, "📊 汇算清缴")
    build = [button for button in at.button if button.label == "📋 生成辅助表"]
    assert build, "应有「生成辅助表」按钮"
    if build[0].disabled:
        pytest.skip("年度申报辅助表后端未就绪（按钮禁用）")
    build[0].click().run()
    _assert_clean(at, "汇算清缴（生成辅助表后）")

    export = [button for button in at.button if button.label == "📊 生成 Excel"]
    assert export, "应有「生成 Excel」按钮"
    if not export[0].disabled:
        export[0].click().run()
        _assert_clean(at, "汇算清缴（导出 Excel 后）")
        assert at.download_button, "导出后应出现下载按钮"


def test_correction_page_renders_empty() -> None:
    """离职与纠错：空数据下三个子标签正常渲染。"""
    at = _new_app()
    _goto(at, "🧯 离职与纠错")
    _assert_clean(at, "离职与纠错（空数据）")

    tab_labels = [tab.label for tab in at.tabs]
    assert any("扫描与更正" in label for label in tab_labels)
    assert any("离职补偿金" in label for label in tab_labels)
    assert any("异议申诉台账" in label for label in tab_labels)
    html_text = "\n".join(element.value for element in at.html)
    assert "仅供参考" in html_text
    warnings = "\n".join(str(item.value) for item in at.warning)
    assert "申诉台账不可用" not in warnings
    infos = "\n".join(str(item.value) for item in at.info)
    assert "暂无申诉记录" in infos


def test_floating_ai_button_on_all_pages() -> None:
    """全局浮动 AI 助手按钮应出现在任意页面。"""
    at = _new_app()
    assert any(getattr(button, "key", "") == "floating_ai_open" for button in at.button)
    _goto(at, "📒 台账管理")
    _assert_clean(at, "台账管理（浮动 AI）")
    assert any(getattr(button, "key", "") == "floating_ai_open" for button in at.button)


def test_guides_page_has_three_workflows_and_pdf_button() -> None:
    """操作指引：三个流程可选、步骤卡片与 PDF 导出入口存在。"""
    at = _new_app()
    _goto(at, "📖 操作指引")
    _assert_clean(at, "操作指引")
    options = list(at.selectbox(key="guide_workflow").options)
    assert len(options) == 8
    body = "\n".join(str(element.value) for element in at.markdown)
    assert "增值税及附加税费申报" in body or "增值税及附加税费申报（小规模纳税人" in body


def test_onboarding_page_renders() -> None:
    """新手引导：5 步进度与第一步公司信息正常渲染。"""
    at = _new_app()
    _goto(at, "🚀 新手引导")
    _assert_clean(at, "新手引导")
    captions = "\n".join(str(element.value) for element in at.caption)
    assert "第 1 / 5 步" in captions and "公司信息" in captions


def test_invoice_check_page_renders() -> None:
    """发票合规判断页：选项、判断按钮正常渲染。"""
    at = _new_app()
    _goto(at, "🧾 发票合规")
    _assert_clean(at, "发票合规")
    assert at.selectbox(key="invoice_type").value
    assert at.button(key="invoice_assess")


def test_automation_page_renders() -> None:
    """AI 代办页：四个代办 tab 与预览按钮正常渲染。"""
    at = _new_app()
    _goto(at, "⚡ AI 代办")
    _assert_clean(at, "AI 代办")
    labels = [tab.label for tab in at.tabs]
    assert any("工资个税" in label for label in labels)
    assert at.button(key="auto_payroll_preview")


def test_invoice_collector_page_renders() -> None:
    """发票归集页：文件夹/邮箱/记录三个 tab 正常渲染。"""
    at = _new_app()
    _goto(at, "📬 发票归集")
    _assert_clean(at, "发票归集")
    labels = [tab.label for tab in at.tabs]
    assert any("本地文件夹" in label for label in labels)
    assert at.text_input(key="collector_folder_path")


def test_calendar_page_renders() -> None:
    """报税日历：每月/每季/每年说明与当月/全年视图正常渲染。"""
    at = _new_app()
    _goto(at, "🗓️ 报税日历")
    _assert_clean(at, "报税日历")
    labels = [tab.label for tab in at.tabs]
    assert any("先看必做" in label for label in labels)
    assert any("当月待办" in label for label in labels)


def test_filing_social_insurance_tab_renders() -> None:
    """申报填报：社保费 tab 与汇总按钮存在。"""
    at = _new_app()
    _goto(at, "📋 申报填报")
    _assert_clean(at, "申报填报（社保）")
    labels = [tab.label for tab in at.tabs]
    assert any("社保费" in label for label in labels)
    assert at.button(key="social_build")


def test_recovery_page_renders() -> None:
    """资料找回：5 步清单与下载按钮正常渲染。"""
    at = _new_app()
    _goto(at, "🆘 资料找回")
    _assert_clean(at, "资料找回")
    assert at.checkbox(key="recovery_step_1")
    assert at.checkbox(key="recovery_step_5")


def test_recovery_tabs_render() -> None:
    """资料找回：找回步骤 / 完整性检查 / 历史申报补录三个标签。"""
    at = _new_app()
    _goto(at, "🆘 资料找回")
    _assert_clean(at, "资料找回（标签）")
    labels = [tab.label for tab in at.tabs]
    assert any("完整性检查" in label for label in labels)
    assert any("历史申报补录" in label for label in labels)
    assert at.button(key="recovery_completeness_run")


def test_invoice_reconcile_tab_renders() -> None:
    """发票归集：查重核对标签渲染正常。"""
    at = _new_app()
    _goto(at, "📬 发票归集")
    _assert_clean(at, "发票归集（查重）")
    labels = [tab.label for tab in at.tabs]
    assert any("查重核对" in label for label in labels)
    assert at.button(key="collector_reconcile_check")


def test_invoice_tasks_moved_to_ingest() -> None:
    """发票归集→查重核对只做查重；入账直接跳到票据与流水。"""
    at = _new_app()
    _goto(at, "📬 发票归集")
    _assert_clean(at, "发票归集（待办）")
    texts = "\n".join(str(item.value) for item in [*at.markdown, *at.info])
    assert "未入账发票去哪里入账" in texts or "发票入账已统一到" in texts
    assert at.button(key="collector_goto_posting")
    assert not any(b.key == "collector_task_post" for b in at.button)


def test_invoice_task_actions_render() -> None:
    """票据与流水：未入账发票可直接入账；有明确收/付款选择。"""
    from ledger import store

    store.table("invoices").append({
        "invoice_no": "UITASK001", "invoice_date": "2026-05-01", "direction": "销项",
        "seller": "测试", "buyer": "客户", "total_inclusive": 100, "invoice_type": "普票", "status": "待匹配",
    })
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（待办动作）")
    body = "\n".join(str(item.value) for item in [*at.markdown, *at.caption, *at.info])
    assert "没有银行流水" in body and "发票直接入账" in body
    assert at.button(key="ingest_direct_batch_post")
    assert at.button(key="ingest_direct_batch_ignore")
    assert at.checkbox(key="ingest_direct_select_all") is not None


def test_iit_import_tab_renders() -> None:
    """员工与工资：导入综合所得申报表标签存在。"""
    at = _new_app()
    _goto(at, "👥 员工与工资")
    _assert_clean(at, "员工与工资（导入）")
    labels = [tab.label for tab in at.tabs]
    assert any("导入综合所得申报表" in label for label in labels)


def test_payroll_fill_from_previous_button_renders() -> None:
    at = _new_app()
    _goto(at, "👥 员工与工资")
    _assert_clean(at, "员工与工资（填充上月）")
    assert at.button(key="payroll_fill_prev")


def test_archive_center_page_renders() -> None:
    """资料中心页面可正常渲染。"""
    at = _new_app()
    _goto(at, "🗂️ 资料中心")
    _assert_clean(at, "资料中心")


def test_draft_center_page_renders() -> None:
    at = _new_app()
    _goto(at, "📝 申报草稿中心")
    _assert_clean(at, "申报草稿中心")
    assert any("工资表 / 个税扣缴" in str(item.value) for item in at.markdown)


def test_fin_statement_page_renders() -> None:
    at = _new_app()
    _goto(at, "📊 财务报表")
    _assert_clean(at, "财务报表")
    assert at.button(key="fin_statement_export")


def test_invoice_calculator_tab_renders() -> None:
    at = _new_app()
    _goto(at, "🧮 算税工作台")
    _assert_clean(at, "开票算税")
    labels = [tab.label for tab in at.tabs]
    assert any("开票算税" in label for label in labels)
    assert at.number_input(key="invoice_new_amount")


def test_ingest_pool_safety_buttons() -> None:
    from ledger import store

    store.table("invoices").append({"invoice_no": "UISAFE001", "invoice_date": "2026-01-01", "direction": "销项", "total_inclusive": 10, "status": "待匹配"})
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据池安全")
    assert at.checkbox(key="ingest_invoices_delete_confirm")
    assert at.button(key="ingest_invoices_ignore")


def test_deregistration_page_renders() -> None:
    at = _new_app()
    _goto(at, "🧾 公司注销")
    _assert_clean(at, "公司注销")
    assert at.button(key="dereg_export")


def test_business_analysis_page_renders() -> None:
    at = _new_app()
    _goto(at, "📊 经营分析")
    _assert_clean(at, "经营分析")
    assert at.button(key="analysis_export")
    captions = "\n".join(str(item.value) for item in at.caption)
    assert "收入 = 不含税收入" in captions and "费用 = 含税金额" in captions
    assert at.selectbox(key="analysis_range").value == "本年", "经营分析默认应显示全年"
    metric_labels = "\n".join(str(item.label) for item in at.metric)
    assert "不含税收入（本年）" in metric_labels and "费用合计（本年）" in metric_labels


def test_iit_annual_tab_renders() -> None:
    at = _new_app()
    _goto(at, "🧮 算税工作台")
    _assert_clean(at, "个税年度汇算")
    labels = [tab.label for tab in at.tabs]
    assert any("个税年度汇算" in label for label in labels)


def test_ingest_matching_risk_prompt() -> None:
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据匹配风险")
    text = "\n".join(str(item.value) for item in at.warning)
    assert "真伪" in text
    assert "部分收款" in text


def test_deregistration_mode_content_changes() -> None:
    at = _new_app()
    _goto(at, "🧾 公司注销")
    _assert_clean(at, "简易注销")
    simple_text = "\n".join(str(item.value) for item in at.markdown) + "\n".join(str(item.value) for item in at.info)
    assert "简易注销公告 20 日" in simple_text or "20 日" in simple_text
    at.radio(key="dereg_mode").set_value("一般注销").run()
    _assert_clean(at, "一般注销")
    general_text = "\n".join(str(item.value) for item in at.markdown) + "\n".join(str(item.value) for item in at.info)
    assert "45 日" in general_text
    assert general_text != simple_text


def test_settlement_negative_profit_does_not_crash() -> None:
    from ledger import expense_ledger

    year = _settlement_year()
    expense_ledger.add_expense(f"{year}-02-01", "大额测试费用", 200000.0, category="其他")
    at = _new_app()
    _goto(at, "📊 汇算清缴")
    _assert_clean(at, "亏损年度汇算")
    field = at.number_input(key=f"settlement_profit_{year}")
    assert float(field.value) < 0


def test_no_sample_data_buttons_outside_settings() -> None:
    at = _new_app()
    for page in ("🏠 首页驾驶舱", "📒 台账管理", "📥 票据与流水"):
        _goto(at, page)
        _assert_clean(at, page)
        sample_buttons = [b.label for b in at.button if "示例" in b.label or "一键加载" in b.label]
        assert not sample_buttons, f"{page} 不应再出现示例数据入口：{sample_buttons}"
        texts = "\n".join(str(x.value) for x in at.caption)
        assert "设置" in texts or "数据管理" in texts, f"{page} 应提示示例数据到设置→数据管理加载"


def test_manual_bank_transaction_entry() -> None:
    import ledger

    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（手动流水前）")
    at.date_input(key="ingest_manual_bank_date").set_value(config.today())
    at.selectbox(key="ingest_manual_bank_direction").set_value("收入")
    at.number_input(key="ingest_manual_bank_amount").set_value(1234.56)
    at.text_input(key="ingest_manual_bank_counterparty").set_value("测试客户")
    at.text_input(key="ingest_manual_bank_summary").set_value("手工录入测试收款")
    at.text_input(key="ingest_manual_bank_no").set_value("MANUAL-0001")
    save_buttons = [b for b in at.button if b.label == "保存流水到流水池"]
    assert save_buttons, "应提供「保存流水到流水池」按钮"
    save_buttons[0].click().run()
    _assert_clean(at, "票据与流水（手动流水后）")
    rows = ledger.table("bank_transactions").read()
    saved = next(row for row in rows if row.get("transaction_no") == "MANUAL-0001")
    assert saved["direction"] == "收入"
    assert float(saved["amount"]) == pytest.approx(1234.56)
    assert saved["counterparty"] == "测试客户"
    assert saved["source_format"] == "手动"
    assert saved["status"] == "待匹配"


def test_business_analysis_untagged_guidance_and_inline_tagging(monkeypatch) -> None:
    import ledger

    _pin_analysis_to_demo_year(monkeypatch)
    at = _seed_demo_via_settings()
    _goto(at, "📊 经营分析")
    _assert_clean(at, "经营分析（未打标签）")
    body = "\n".join(str(x.value) for x in [*at.markdown, *at.warning, *at.caption])
    assert "项目标签怎么补" in body
    assert "方法一" in body
    assert "第 2 列" in body or "双击" in body
    at.text_input(key="analysis_untag_project").set_value("测试项目")
    save_buttons = [b for b in at.button if b.label == "保存项目标签"]
    assert save_buttons, "应提供直接保存项目标签按钮"
    save_buttons[0].click().run()
    _assert_clean(at, "经营分析（保存标签后）")
    assert any(r.get("project") == "测试项目" for r in ledger.table("expense").read()) or any(
        r.get("project") == "测试项目" for r in ledger.table("income").read()
    )
    # 去台账管理补标签应带出操作提示
    at.button(key="analysis_goto_ledger").click().run()
    _assert_clean(at, "台账管理（补标签引导）")
    info_text = "\n".join(str(x.value) for x in at.info)
    assert "第 2 列" in info_text and "项目标签" in info_text


def test_settings_reset_sample_requires_confirmation() -> None:
    pytest.importorskip("ledger.seed")
    at = _seed_demo_via_settings()
    _assert_clean(at, "设置（重置示例前）")
    reset_button = at.button(key="settings_seed_reset")
    assert reset_button.disabled, "重新生成示例数据前必须先勾选确认"
    at.checkbox(key="settings_seed_reset_confirm").set_value(True).run()
    at.button(key="settings_seed_reset").click().run()
    _assert_clean(at, "设置（重置示例后）")
    import ledger
    assert ledger.table("income").count() > 0
    assert ledger.table("invoices").count() >= 2


def test_unbacked_booked_banner_and_repair_flow() -> None:
    """旧版手动改「已入账」但无台账：页面应识别并允许重置，再匹配入账。"""
    from ledger import store

    inv = store.table("invoices").append({
        "invoice_no": "UI-45000-A", "invoice_date": "2026-12-07", "direction": "销项",
        "invoice_type": "普票", "seller": "昆明霖尚科技有限公司", "buyer": "湖南省烟草公司郴州市公司",
        "total_inclusive": 45000.0, "status": "已入账",
    })
    tx = store.table("bank_transactions").append({
        "transaction_date": "2026-12-25", "direction": "收入", "amount": 45000.0,
        "counterparty": "湖南省烟草公司郴州市公司", "summary": "技术服务费",
        "transaction_no": "UI-MANUAL-45000", "status": "已入账",
    })
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（假入账提示）")
    warnings = "\n".join(str(x.value) for x in at.warning)
    assert "并没有真正入账" in warnings or "台账" in warnings
    assert at.button(key="ingest_reset_unbacked") is not None
    at.button(key="ingest_reset_unbacked").click().run()
    _assert_clean(at, "票据与流水（重置假入账后）")
    assert store.table("invoices").get(inv["id"])["status"] == "待匹配"
    assert store.table("bank_transactions").get(tx["id"])["status"] == "待匹配"
    # 默认 30 天窗口，18 天账期应生成建议；确认后收入台账应出现 45000。
    at.button(key="ingest_run_match").click().run()
    _assert_clean(at, "票据与流水（重新匹配后）")
    assert any("确认全部建议" in b.label for b in at.button)
    at.button(key="ingest_confirm_all").click().run()
    _assert_clean(at, "票据与流水（确认入账后）")
    assert store.table("income").count() == 1
    assert float(store.table("income").read()[0]["inclusive_amount"]) == 45000.0


def test_direct_invoice_posting_from_ingest() -> None:
    """票据与流水：没有银行流水的未入账发票可直接生成收入台账和凭证。"""
    from ledger import store

    inv = store.table("invoices").append({
        "invoice_no": "UIDIRECT45000", "invoice_date": "2026-12-07", "direction": "销项",
        "seller": "昆明霖尚科技有限公司", "buyer": "湖南省烟草公司郴州市公司",
        "item_name": "技术服务费", "total_inclusive": 45000.0, "amount_exclusive": 44554.46, "tax_amount": 445.54,
        "invoice_type": "普票", "status": "待匹配",
    })
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（直接入账前）")
    assert at.button(key="ingest_direct_batch_post") is not None
    frame_text = at.data_editor[0].value.to_csv(index=False) if at.data_editor else ""
    assert "湖南省烟草公司郴州市公司" in frame_text and "技术服务费" in frame_text
    at.checkbox(key="ingest_direct_select_all").set_value(True).run()
    _assert_clean(at, "票据与流水（全选后）")
    at.checkbox(key="ingest_direct_batch_confirm").set_value(True).run()
    at.button(key="ingest_direct_batch_post").click().run()
    _assert_clean(at, "票据与流水（批量直接入账后）")
    assert store.table("invoices").get(inv["id"])["status"] == "已入账"
    assert store.table("income").count() == 1
    assert float(store.table("income").read()[0]["inclusive_amount"]) == 45000.0
    assert store.table("journal_entries").count() >= 1


def test_collector_direct_posting_link_to_ingest() -> None:
    at = _new_app()
    _goto(at, "📬 发票归集")
    _assert_clean(at, "发票归集（查重）")
    at.button(key="collector_goto_posting").click().run()
    _assert_clean(at, "票据与流水（从发票归集跳转）")
    body = "\n".join(str(item.value) for item in [*at.markdown, *at.info, *at.caption])
    assert "没有银行流水" in body
    assert "你从「发票归集 → 查重核对」过来" in body


def test_direct_red_invoice_posting_ui() -> None:
    """直接入账：负数红字发票应能生成负收入台账与红字冲销凭证。"""
    from ledger import store

    inv = store.table("invoices").append({
        "invoice_no": "UIRED-759.21", "invoice_date": "2026-11-12", "direction": "销项",
        "seller": "禄劝云睿网络科技开发有限公司", "buyer": "财付通支付科技有限公司",
        "item_name": "*生产生活服务*其他生产生活服务",
        "amount_exclusive": -751.69, "tax_amount": -7.52, "total_inclusive": -759.21,
        "invoice_type": "普票", "status": "待匹配",
    })
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（红字直接入账前）")
    frame_text = at.data_editor[0].value.to_csv(index=False) if at.data_editor else ""
    assert "财付通支付科技有限公司" in frame_text and "759.21" in frame_text
    at.checkbox(key="ingest_direct_select_all").set_value(True).run()
    _assert_clean(at, "票据与流水（红字全选后）")
    at.checkbox(key="ingest_direct_batch_confirm").set_value(True).run()
    at.button(key="ingest_direct_batch_post").click().run()
    _assert_clean(at, "票据与流水（红字批量直接入账后）")
    assert store.table("invoices").get(inv["id"])["status"] == "已入账"
    rows = store.table("income").read()
    assert len(rows) == 1
    assert float(rows[0]["inclusive_amount"]) == -759.21
    assert float(rows[0]["exclusive_amount"]) == -751.69
    assert float(rows[0]["vat_amount"]) == -7.52
    assert store.table("journal_entries").count() >= 1
    assert store.table("open_items").count() == 0
    warnings = "\n".join(str(x.value) for x in at.warning)
    assert "红字" in warnings


def test_ocr_uses_global_deepseek_key_only() -> None:
    """发票 OCR 只使用设置里的全局 DeepSeek Key，不出现单独的 OCR Key 输入。"""
    at = _new_app()
    _goto(at, "📬 发票归集")
    _assert_clean(at, "发票归集（OCR 全局 Key 未配置）")
    info = "\n".join(str(item.value) for item in at.info)
    assert "全局 DeepSeek API Key" in info
    assert "本页没有单独的 OCR Key" in info
    assert at.button(key="collector_ocr_goto_settings") is not None
    assert not any("ocr" in str(getattr(widget, "key", "")).lower() and "key" in str(getattr(widget, "key", "")).lower() for widget in at.text_input)

    import config
    config.set_api_key("sk-test-global-ocr-key")
    at = _new_app()
    _goto(at, "📬 发票归集")
    _assert_clean(at, "发票归集（OCR 全局 Key 已配置）")
    info = "\n".join(str(item.value) for item in at.info)
    assert "已配置" in info and "全局 DeepSeek API Key" in info
    assert "sk-test-global-ocr-key" not in info  # 只显示脱敏
    assert at.button(key="collector_ocr_view_global_key") is not None
    at.button(key="collector_ocr_view_global_key").click().run()
    _assert_clean(at, "设置（从 OCR 查看全局 Key）")
    captions = "\n".join(str(item.value) for item in at.caption)
    assert "全局 DeepSeek API Key" in captions


def test_payroll_confirm_can_sync_expense_ledger() -> None:
    """月度工资表：勾选“同时计入费用台账”后，确认凭证应生成工资/社保/公积金费用记录。"""
    import ledger
    from ledger import employees, payroll
    from ui.components import payroll_api as PA

    month = PA.current_month_key()
    employee = employees.add_employee({
        "name": "同步UI员工", "employee_no": "SYNCUI001", "hire_date": "2026-01-01",
        "social_insurance_base": 8000.0, "housing_fund_base": 8000.0,
        "company_social_rate": 10.0, "company_housing_rate": 5.0,
    })
    payroll.build_payroll(month, employee_ids=[employee["id"]])
    row = next(item for item in payroll.list_payroll(month) if item["employee_id"] == employee["id"])
    payroll.update_payroll_row(row["id"], {"gross_salary": 12000.0, "social_insurance": 800.0, "housing_fund": 800.0})
    payroll.recalc_period(month)

    at = _new_app()
    _goto(at, "👥 员工与工资")
    _assert_clean(at, "员工与工资（费用同步前）")
    assert at.checkbox(key="payroll_sync_expense") is not None
    at.checkbox(key="payroll_sync_expense").set_value(True).run()
    at.button(key="payroll_confirm").click().run()
    _assert_clean(at, "员工与工资（确认并同步费用）")
    rows = ledger.table("expense").read()
    by_cat = {row["category"]: row for row in rows}
    assert by_cat["工资"]["amount"] == pytest.approx(12000.0)
    assert by_cat["社保"]["amount"] == pytest.approx(800.0)
    assert by_cat["公积金"]["amount"] == pytest.approx(400.0)
    assert all("工资表同步:" in row["note"] for row in rows)
    captions = "\n".join(str(item.value) for item in at.caption)
    assert "已同步到费用台账" in "\n".join(str(item.value) for item in at.success) or "费用台账" in captions


def test_payroll_post_confirm_sync_button() -> None:
    """先确认凭证未勾选同步，之后可在「本期工资凭证」下方补加到费用台账。"""
    import ledger
    from ledger import employees, payroll
    from ui.components import payroll_api as PA

    month = PA.current_month_key()
    employee = employees.add_employee({
        "name": "后补同步UI", "employee_no": "SYNCUI002", "hire_date": "2026-01-01",
        "social_insurance_base": 0.0, "housing_fund_base": 0.0,
    })
    payroll.build_payroll(month, employee_ids=[employee["id"]])
    row = next(item for item in payroll.list_payroll(month) if item["employee_id"] == employee["id"])
    payroll.update_payroll_row(row["id"], {"gross_salary": 9000.0, "social_insurance": 0.0, "housing_fund": 0.0})
    payroll.recalc_period(month)
    payroll.confirm_period(month)  # 不勾选，仅生成凭证
    assert ledger.table("expense").count() == 0

    at = _new_app()
    _goto(at, "👥 员工与工资")
    _assert_clean(at, "员工与工资（补同步前）")
    assert at.checkbox(key="payroll_sync_expense_confirm") is not None
    at.checkbox(key="payroll_sync_expense_confirm").set_value(True).run()
    at.button(key="payroll_sync_expense_now").click().run()
    _assert_clean(at, "员工与工资（补同步后）")
    rows = ledger.table("expense").read()
    assert len(rows) == 1
    assert rows[0]["category"] == "工资"
    assert float(rows[0]["amount"]) == pytest.approx(9000.0)
    assert "工资表同步:" in rows[0]["note"]


def test_collector_folder_path_isolated_per_company_ui() -> None:
    """切换公司：发票文件夹输入框应加载各自公司的设置，不把 A 公司路径带到 B 公司。"""
    import workspace
    from ingest import collector
    from ledger import store

    workspace.ensure_default()
    first_id = workspace.active_company_id()
    second = workspace.add_company(
        {"name": "发票归集隔离测试公司", "short_name": "归集B", "region_id": "yunnan-county-town"},
        activate_new=False,
    )
    second_id = str(second["id"])
    folder_a = "/tmp/collector-folder-A"
    folder_b = "/tmp/collector-folder-B"

    at = _new_app()
    _goto(at, "📬 发票归集")
    _assert_clean(at, "发票归集（公司A）")
    at.text_input(key="collector_folder_path").set_value(folder_a).run()
    at.button(key="collector_folder_save").click().run()
    _assert_clean(at, "发票归集（保存公司A路径）")
    assert collector.load_settings()["folder_path"] == folder_a

    at.selectbox(key="company_switch").set_value(second_id).run()
    _assert_clean(at, "切换公司B后的发票归集")
    assert workspace.active_company_id() == second_id
    assert at.text_input(key="collector_folder_path").value == "", "公司B不应带出公司A的文件夹路径"
    at.text_input(key="collector_folder_path").set_value(folder_b).run()
    at.button(key="collector_folder_save").click().run()
    _assert_clean(at, "发票归集（保存公司B路径）")
    assert collector.load_settings()["folder_path"] == folder_b

    at.selectbox(key="company_switch").set_value(first_id).run()
    _assert_clean(at, "切回公司A后的发票归集")
    assert workspace.active_company_id() == first_id
    assert at.text_input(key="collector_folder_path").value == folder_a
    assert collector.load_settings()["folder_path"] == folder_a
    # 公司B的设置没有被公司A覆盖
    workspace.activate(second_id)
    assert collector.load_settings()["folder_path"] == folder_b


def test_direct_batch_select_all_paid_posts_multiple() -> None:
    """全选多张未入账发票 + 已收款/已付款，一次批量入账并生成凭证。"""
    from ledger import store

    inv1 = store.table("invoices").append({
        "invoice_no": "UIBATCH001", "invoice_date": "2026-12-20", "direction": "进项",
        "seller": "批量供应商A", "buyer": "测试公司", "item_name": "办公用品",
        "total_inclusive": 500.0, "invoice_type": "普票", "status": "待匹配",
    })
    inv2 = store.table("invoices").append({
        "invoice_no": "UIBATCH002", "invoice_date": "2026-12-21", "direction": "进项",
        "seller": "批量供应商B", "buyer": "测试公司", "item_name": "差旅住宿",
        "total_inclusive": 300.0, "invoice_type": "普票", "status": "待匹配",
    })
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（批量全选前）")
    at.checkbox(key="ingest_direct_select_all").set_value(True).run()
    _assert_clean(at, "票据与流水（批量全选后）")
    at.radio(key="ingest_direct_settlement").set_value("已收款/已付款（记银行存款）").run()
    at.checkbox(key="ingest_direct_batch_confirm").set_value(True).run()
    at.button(key="ingest_direct_batch_post").click().run()
    _assert_clean(at, "票据与流水（批量已付款入账后）")

    assert store.table("invoices").get(inv1["id"])["status"] == "已入账"
    assert store.table("invoices").get(inv2["id"])["status"] == "已入账"
    assert store.table("expense").count() == 2
    assert store.table("open_items").count() == 0
    assert store.table("journal_entries").count() == 2
    success_text = "\n".join(str(item.value) for item in at.success)
    assert "批量入账完成" in success_text and "成功 2 张" in success_text
    # 批量完成后全选框应重置：新增一张待入账发票再刷新，不能被自动全选
    store.table("invoices").append({
        "invoice_no": "UIBATCH003", "invoice_date": "2026-12-22", "direction": "进项",
        "seller": "批量供应商C", "buyer": "测试公司", "item_name": "办公耗材",
        "total_inclusive": 100.0, "invoice_type": "普票", "status": "待匹配",
    })
    at.run()
    _assert_clean(at, "票据与流水（批量完成后新增待办）")
    assert at.checkbox(key="ingest_direct_select_all").value is False


def test_business_analysis_one_click_invoice_tax_fix_ui(monkeypatch) -> None:
    """经营分析页：发现发票票面税额与台账/凭证不一致时，有提示并可一键修正。"""
    _pin_analysis_to_demo_year(monkeypatch)
    from ledger import income_ledger, invoice_tax_repair, journal
    from ledger.store import table

    no = "UI3PCT-FIX-001"
    table("invoices").append({
        "invoice_no": no, "invoice_date": "2026-12-23", "direction": "销项",
        "seller": "昆明霖尚科技有限公司", "buyer": "UI测试客户", "invoice_type": "专票",
        "amount_exclusive": 16990.29, "tax_amount": 509.71, "total_inclusive": 17500.0,
        "item_name": "*生产生活服务*技术服务费", "status": "已入账",
    })
    rec = income_ledger.add_income(
        "2026-12-23", "UI测试客户", 17500.0, exclusive_amount=17326.73, vat_amount=173.27,
        invoice_no=no, invoice_type="专票", description="专票 " + no,
    )
    posted = journal.post_entry(journal.build_income_entry(rec, debit_account="应收账款"))

    at = _new_app()
    _goto(at, "📊 经营分析")
    _assert_clean(at, "经营分析（税额不一致提示）")
    warnings = "\n".join(str(w.value) for w in at.warning)
    assert "税额与发票票面不一致" in warnings and "336.44" in warnings
    fix_button = at.button(key="income_tax_fix_btn")
    assert fix_button.disabled is True, "未勾选确认前不能一键修正"

    at.checkbox(key="income_tax_fix_confirm").set_value(True).run()
    at.button(key="income_tax_fix_btn").click().run()
    _assert_clean(at, "经营分析（一键修正后）")

    fixed = income_ledger.get_income(rec["id"])
    assert fixed["exclusive_amount"] == 16990.29
    assert fixed["vat_amount"] == 509.71
    entry = journal.get_entry(posted["entry_no"])
    by_account = {line["account"]: line for line in entry["lines"]}
    assert by_account["主营业务收入"]["amount"] == 16990.29
    assert by_account["应交税费—应交增值税"]["amount"] == 509.71
    assert invoice_tax_repair.income_tax_mismatches() == []
    assert not any(w.key == "income_tax_fix_btn" for w in at.button)
    success = "\n".join(str(item.value) for item in at.success)
    assert "已按发票票面税额修正 1 笔" in success


def test_settlement_annual_return_archive_tab_renders() -> None:
    """汇算清缴：新增「报表归档」标签，可上传已申报年度申报表 PDF 归档。"""
    at = _new_app()
    _goto(at, "📊 汇算清缴")
    _assert_clean(at, "汇算清缴（报表归档）")
    labels = [tab.label for tab in at.tabs]
    assert any("报表归档" in label for label in labels)
    uploader = at.file_uploader(key="annual_return_pdf_upload")
    assert uploader is not None
    body = "\n".join(str(item.value) for item in [*at.markdown, *at.caption, *at.info])
    assert "A100000" in body and "亏损" in body
    assert "暂无已归档的年度申报表" in body
    assert "不上传" in body


def test_invoice_calculator_q1_3pct_uses_3_percent() -> None:
    """算税工作台 → 开票与税额计算：2026Q1 的 3% 专票按 3% 估算，不是 1%。"""
    from ledger import store

    store.table("invoices").append({
        "invoice_no": "UI3PCT-Q1-001", "invoice_date": "2026-02-25", "direction": "销项",
        "invoice_type": "专票", "seller": "测试公司", "buyer": "客户",
        "total_inclusive": 451060.0, "amount_exclusive": 437922.33, "tax_amount": 13137.67,
        "status": "已入账",
    })
    at = _new_app()
    _goto(at, "🧮 算税工作台")
    _assert_clean(at, "算税工作台（3%专票）")
    tabs = at.tabs
    calc_tab = next(tab for tab in tabs if "开票算税" in tab.label)
    # AppTest 中所有 tab 内容都会渲染；直接把期间设为 2026Q1
    at.selectbox(key="invoice_period").set_value("2026Q1").run()
    _assert_clean(at, "开票算税（Q1）")
    metric_text = "\n".join(f"{m.label}={m.value}" for m in at.metric)
    frame_text = "\n".join(df.value.to_csv(index=False) for df in at.dataframe if hasattr(df.value, "to_csv"))
    body = metric_text + "\n" + frame_text + "\n" + "\n".join(str(item.value) for item in [*at.markdown, *at.caption, *at.info])
    # 年度汇总应显示 13,137.67，而不是 4,465.94
    assert "13,137.67" in body or "13137.67" in body
    assert "4,465.94" not in body and "4465.94" not in body


def _seed_pool_filter_rows() -> None:
    """票据池/流水池查询统计测试数据：2 笔进项、1 笔销项、3 笔流水。"""
    from ledger import store

    rows = [
        {"id": "INV001", "invoice_no": "SALE-001", "invoice_date": "2026-03-15", "direction": "销项",
         "invoice_type": "专票", "seller": "昆明霖尚科技有限公司", "buyer": "客户甲",
         "item_name": "*技术服务*软件开发", "amount_exclusive": 10000.0, "tax_amount": 300.0,
         "total_inclusive": 10300.0, "status": "已入账", "note": "正常销售"},
        {"id": "INV002", "invoice_no": "PUR-001", "invoice_date": "2026-04-02", "direction": "进项",
         "invoice_type": "普票", "seller": "供应商乙有限公司", "buyer": "昆明霖尚科技有限公司",
         "item_name": "*电子设备*笔记本", "amount_exclusive": 5000.0, "tax_amount": 50.0,
         "total_inclusive": 5050.0, "status": "待匹配", "note": ""},
        {"id": "INV003", "invoice_no": "PUR-002", "invoice_date": "2026-05-03", "direction": "进项",
         "invoice_type": "专票", "seller": "供应商丙有限公司", "buyer": "昆明霖尚科技有限公司",
         "item_name": "*生产生活服务*咨询费", "amount_exclusive": 20000.0, "tax_amount": 600.0,
         "total_inclusive": 20600.0, "status": "已入账", "note": ""},
    ]
    for row in rows:
        store.table("invoices").append(row)
    txs = [
        {"id": "BTX001", "transaction_date": "2026-03-20", "direction": "收入", "amount": 10300.0,
         "counterparty": "客户甲", "summary": "软件服务费", "status": "已入账"},
        {"id": "BTX002", "transaction_date": "2026-04-05", "direction": "支出", "amount": 1200.0,
         "counterparty": "供应商乙有限公司", "summary": "购买笔记本", "status": "待匹配"},
        {"id": "BTX003", "transaction_date": "2026-05-06", "direction": "收入", "amount": 500.0,
         "counterparty": "客户乙", "summary": "咨询费尾款", "status": "待匹配"},
    ]
    for row in txs:
        store.table("bank_transactions").append(row)


def _metric_map(at) -> dict[str, str]:
    return {str(metric.label): str(metric.value) for metric in at.metric}


def test_ingest_pool_filter_by_seller_and_keyword_statistics() -> None:
    """发票池可按销方/购方/关键字/方向和金额筛选，并统计进项/销项金额。"""
    _seed_pool_filter_rows()
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（查询统计）")
    assert at.text_input(key="ingest_invoices_keyword")
    assert at.selectbox(key="ingest_invoices_seller")
    assert at.selectbox(key="ingest_invoices_buyer")
    assert at.selectbox(key="ingest_invoices_direction")
    assert at.selectbox(key="ingest_invoices_type")

    # 按销方筛选
    at.selectbox(key="ingest_invoices_seller").set_value("供应商乙有限公司").run()
    _assert_clean(at, "票据与流水（按销方筛选）")
    metrics = _metric_map(at)
    assert metrics["筛选发票张数"] == "1 张"
    assert metrics["价税合计"] == "¥5,050.00"
    assert metrics["不含税金额"] == "¥5,000.00"
    assert metrics["税额"] == "¥50.00"
    summary = [
        df.value for df in at.dataframe
        if hasattr(df.value, "columns") and {"方向", "张数", "价税合计"}.issubset(set(df.value.columns))
    ]
    assert summary, "应展示按进项/销项/合计汇总的发票金额表"
    rows = {str(row["方向"]): row for _, row in summary[0].iterrows()}
    assert int(rows["进项"]["张数"]) == 1 and float(rows["进项"]["价税合计"]) == 5050.0
    assert int(rows["销项"]["张数"]) == 0 and float(rows["销项"]["价税合计"]) == 0.0
    assert int(rows["合计"]["张数"]) == 1 and float(rows["合计"]["价税合计"]) == 5050.0

    # 重置筛选
    at.button(key="ingest_invoices_reset_filters").click().run()
    _assert_clean(at, "票据与流水（重置发票筛选）")
    assert at.selectbox(key="ingest_invoices_seller").value == "全部"
    assert _metric_map(at)["筛选发票张数"] == "3 张"
    assert _metric_map(at)["价税合计"] == "¥35,950.00"

    # 关键字搜索发票号码
    at.text_input(key="ingest_invoices_keyword").set_value("PUR-002").run()
    _assert_clean(at, "票据与流水（关键字找票）")
    assert _metric_map(at)["筛选发票张数"] == "1 张"
    assert _metric_map(at)["价税合计"] == "¥20,600.00"

    # 方向筛选：进项 2 张，合计 25,650
    at.button(key="ingest_invoices_reset_filters").click().run()
    at.selectbox(key="ingest_invoices_direction").set_value("进项").run()
    _assert_clean(at, "票据与流水（进项筛选）")
    assert _metric_map(at)["筛选发票张数"] == "2 张"
    assert _metric_map(at)["价税合计"] == "¥25,650.00"
    assert "进项 2 张" in "\n".join(c.value for c in at.caption if hasattr(c, "value"))

    # 购方筛选
    at.button(key="ingest_invoices_reset_filters").click().run()
    at.selectbox(key="ingest_invoices_buyer").set_value("客户甲").run()
    _assert_clean(at, "票据与流水（购方筛选）")
    assert _metric_map(at)["筛选发票张数"] == "1 张"
    assert _metric_map(at)["价税合计"] == "¥10,300.00"


def test_ingest_pool_filter_transactions_statistics() -> None:
    """银行流水可按收/付、对方、关键字、日期筛选并统计收入/支出/净额。"""
    _seed_pool_filter_rows()
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（流水查询）")
    assert at.selectbox(key="ingest_transactions_direction")
    assert at.selectbox(key="ingest_transactions_counterparty")
    assert at.text_input(key="ingest_transactions_keyword")

    # 按对方筛选（支出 1 笔）
    at.selectbox(key="ingest_transactions_counterparty").set_value("供应商乙有限公司").run()
    _assert_clean(at, "票据与流水（按对方筛选流水）")
    metrics = _metric_map(at)
    assert metrics["筛选流水笔数"] == "1 笔"
    assert metrics["收入合计"] == "¥0.00"
    assert metrics["支出合计"] == "¥1,200.00"
    assert metrics["净额（收入−支出）"] == "¥-1,200.00"
    summary = [
        df.value for df in at.dataframe
        if hasattr(df.value, "columns") and {"收支方向", "笔数", "金额"}.issubset(set(df.value.columns))
    ]
    assert summary, "应展示按收入/支出/净额汇总的流水统计表"
    rows = {str(row["收支方向"]): row for _, row in summary[0].iterrows()}
    assert int(rows["收入"]["笔数"]) == 0 and float(rows["收入"]["金额"]) == 0.0
    assert int(rows["支出"]["笔数"]) == 1 and float(rows["支出"]["金额"]) == 1200.0
    assert float(rows["净额（收入−支出）"]["金额"]) == -1200.0

    # 重置后按方向=收入，2 笔 10,800
    at.button(key="ingest_transactions_reset_filters").click().run()
    _assert_clean(at, "票据与流水（重置流水筛选）")
    assert at.selectbox(key="ingest_transactions_counterparty").value == "全部"
    assert _metric_map(at)["筛选流水笔数"] == "3 笔"
    at.selectbox(key="ingest_transactions_direction").set_value("收入").run()
    _assert_clean(at, "票据与流水（收入流水筛选）")
    metrics = _metric_map(at)
    assert metrics["筛选流水笔数"] == "2 笔"
    assert metrics["收入合计"] == "¥10,800.00"
    assert metrics["支出合计"] == "¥0.00"
    assert metrics["净额（收入−支出）"] == "¥10,800.00"

    # 关键字 + 金额区间
    at.button(key="ingest_transactions_reset_filters").click().run()
    at.text_input(key="ingest_transactions_keyword").set_value("咨询费").run()
    _assert_clean(at, "票据与流水（关键字流水）")
    assert _metric_map(at)["筛选流水笔数"] == "1 笔"
    assert _metric_map(at)["收入合计"] == "¥500.00"


def test_ingest_pool_filter_date_amount_type_and_grouped_summary() -> None:
    """发票池支持日期、金额、类型、状态筛选，并可查看按销方/购方汇总。"""
    from datetime import date

    _seed_pool_filter_rows()
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（日期金额筛选）")

    # 日期区间：4 月只有一笔进项 5,050
    at.date_input(key="ingest_invoices_date_from").set_value(date(2026, 4, 1)).run()
    at.date_input(key="ingest_invoices_date_to").set_value(date(2026, 4, 30)).run()
    _assert_clean(at, "票据与流水（按日期筛选）")
    assert _metric_map(at)["筛选发票张数"] == "1 张"
    assert _metric_map(at)["价税合计"] == "¥5,050.00"

    # 重置后按类型：专票 2 张 30,900
    at.button(key="ingest_invoices_reset_filters").click().run()
    at.selectbox(key="ingest_invoices_type").set_value("专票").run()
    _assert_clean(at, "票据与流水（按类型筛选）")
    assert _metric_map(at)["筛选发票张数"] == "2 张"
    assert _metric_map(at)["价税合计"] == "¥30,900.00"

    # 状态：待匹配 1 张 5,050
    at.button(key="ingest_invoices_reset_filters").click().run()
    at.selectbox(key="ingest_invoices_status").set_value("待匹配").run()
    _assert_clean(at, "票据与流水（按状态筛选）")
    assert _metric_map(at)["筛选发票张数"] == "1 张"
    assert _metric_map(at)["价税合计"] == "¥5,050.00"

    # 金额区间：20,000 ~ 30,000 → 1 张 20,600
    at.button(key="ingest_invoices_reset_filters").click().run()
    at.number_input(key="ingest_invoices_amount_min").set_value(20000.0).run()
    at.number_input(key="ingest_invoices_amount_max").set_value(30000.0).run()
    _assert_clean(at, "票据与流水（按金额筛选）")
    assert _metric_map(at)["筛选发票张数"] == "1 张"
    assert _metric_map(at)["价税合计"] == "¥20,600.00"

    # 按购方汇总（当前筛选只有 客户甲）
    at.button(key="ingest_invoices_reset_filters").click().run()
    at.selectbox(key="ingest_invoices_groupby").set_value("按购方汇总").run()
    _assert_clean(at, "票据与流水（按购方汇总）")
    grouped = [
        df.value for df in at.dataframe
        if hasattr(df.value, "columns") and {"对方名称", "张数", "其中进项金额", "其中销项金额"}.issubset(set(df.value.columns))
    ]
    assert grouped, "应展示按销方/购方汇总表"
    names = set(str(value) for value in grouped[0]["对方名称"].tolist())
    assert {"客户甲", "昆明霖尚科技有限公司"}.issubset(names)
    total = float(grouped[0]["张数"].sum())
    assert total == 3.0


def test_ingest_transactions_filter_by_date_and_amount() -> None:
    """银行流水支持日期与金额区间筛选。"""
    from datetime import date

    _seed_pool_filter_rows()
    at = _new_app()
    _goto(at, "📥 票据与流水")
    _assert_clean(at, "票据与流水（流水日期金额筛选）")

    at.date_input(key="ingest_transactions_date_from").set_value(date(2026, 4, 1)).run()
    at.date_input(key="ingest_transactions_date_to").set_value(date(2026, 4, 30)).run()
    _assert_clean(at, "票据与流水（流水日期筛选）")
    assert _metric_map(at)["筛选流水笔数"] == "1 笔"
    assert _metric_map(at)["支出合计"] == "¥1,200.00"
    assert _metric_map(at)["收入合计"] == "¥0.00"

    at.button(key="ingest_transactions_reset_filters").click().run()
    at.number_input(key="ingest_transactions_amount_min").set_value(500.0).run()
    at.number_input(key="ingest_transactions_amount_max").set_value(600.0).run()
    _assert_clean(at, "票据与流水（流水金额筛选）")
    assert _metric_map(at)["筛选流水笔数"] == "1 笔"
    assert _metric_map(at)["收入合计"] == "¥500.00"
