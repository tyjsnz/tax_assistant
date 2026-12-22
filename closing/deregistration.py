"""公司注销向导：流程清单、数据体检、进度与资料导出（v1.63）。

说明：本模块只做流程引导和本地数据核对，不能代替电子税务局/市场监管/社保/银行的实际注销。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import config
from archiving import backup, filing_archive
from engine import current_quarter
from filing import progress as filing_progress
from ledger import employees, open_items, payroll, store
from storage.export_paths import export_file

TOTAL_STEPS = 8
STATE_FILE = lambda: Path(config.DATA_DIR) / "deregistration_progress.json"

STEPS: list[dict[str, Any]] = [
    {
        "key": "decision",
        "title": "判断注销方式，完成内部决策",
        "summary": "先确认是否符合简易注销；不符合则走一般注销（清算组、清算备案、债权人公告）。",
        "bullets": [
            "确认公司是否未开业/无债权债务/未发生业务，符合简易注销条件；",
            "不符合简易注销的，召开股东会形成注销决议、成立清算组；",
            "一般注销需办理清算组备案，并在国家企业信用信息公示系统公告债权人；",
            "确认税务、社保、银行、印章、资质等是否有未结事项。",
        ],
        "links": [("国家企业信用信息公示系统", "https://www.gsxt.gov.cn")],
        "page": "settings",
    },
    {
        "key": "tax_clear",
        "title": "税务清算：结清税款、滞纳金、罚款",
        "summary": "向主管税务机关申请清税，结清增值税、企业所得税、个税、印花税等所有税费。",
        "bullets": [
            "核对**所有历史年度/季度**申报与缴款，不仅当前季度；补报未申报期间；",
            "结清税款、滞纳金、罚款；有异议先处理；",
            "完成注销当期/清算期申报；",
            "企业所得税清算所得申报（按税务机关要求）；",
            "取得清税证明/税务注销通知。",
        ],
        "links": [("电子税务局", "https://etax.chinatax.gov.cn"), ("12366", "https://12366.chinatax.gov.cn")],
        "page": "filing",
    },
    {
        "key": "invoice_tax_control",
        "title": "发票、税控设备与个税/社保处理",
        "summary": "缴销发票和税控设备，处理员工个税、社保停保/注销。",
        "bullets": [
            "已开具/取得发票核对入账，作废/红冲按税局要求处理；",
            "缴销空白发票、税控设备/数电票额度注销；",
            "员工个税扣缴到离职/注销月份，处理异议申诉；",
            "社保、公积金办理停保/注销登记；",
            "确认无欠缴社保费。",
        ],
        "links": [("电子税务局", "https://etax.chinatax.gov.cn")],
        "page": "payroll",
    },
    {
        "key": "cit_liquidation",
        "title": "企业所得税清算申报",
        "summary": "一般注销需按清算所得申报企业所得税；简易注销按税局口径处理。",
        "bullets": [
            "确认清算开始日、清算期间；",
            "盘点资产、负债、往来款，处理无法收回/无需支付款项；",
            "计算清算所得并申报；",
            "核对以前年度亏损、预缴税额；",
            "保留清算报告、资产处置凭证。",
        ],
        "links": [("电子税务局", "https://etax.chinatax.gov.cn")],
        "page": "settlement",
    },
    {
        "key": "tax_deregister",
        "title": "办理税务注销，取得清税证明",
        "summary": "在电子税务局提交注销申请，按当地要求取得清税证明。",
        "bullets": [
            "电子税务局 → 注销税务登记/清税申报；",
            "上传清算报告、注销决议等材料；",
            "跟踪税务机关审核；",
            "下载/领取清税证明并归档。",
        ],
        "links": [("电子税务局", "https://etax.chinatax.gov.cn")],
        "page": "filing",
    },
    {
        "key": "market_deregister",
        "title": "市场监管注销登记",
        "summary": "简易注销公告 20 日；一般注销清算组备案、债权人公告 45 日，再提交注销登记。",
        "bullets": [
            "简易注销：公示系统公告 20 日，无异议后提交申请；",
            "一般注销：清算组备案、公告 45 日，提交清算报告等；",
            "缴回营业执照正副本；",
            "领取注销登记通知书。",
        ],
        "links": [("国家企业信用信息公示系统", "https://www.gsxt.gov.cn")],
        "page": "settings",
    },
    {
        "key": "bank_seal",
        "title": "银行账户、印章与资质注销",
        "summary": "注销基本户/一般户，缴销印章，处理资质许可证。",
        "bullets": [
            "结清银行账户余额、注销账户；",
            "缴销公章、财务章、发票章、法人章等；",
            "注销行业许可证/资质；",
            "保留银行销户回单。",
        ],
        "links": [],
        "page": "settings",
    },
    {
        "key": "archive",
        "title": "资料归档与交接",
        "summary": "把账套、申报表、清税证明、注销通知书、银行销户回单归档保存。",
        "bullets": [
            "导出/归档全部申报表、财务报表、工资个税资料；",
            "保存清税证明、注销通知书、清算报告、银行回单；",
            "做数据备份/交接包；",
            "按档案保存期限留存，不要立即删除账套。",
        ],
        "links": [],
        "page": "archive_center",
    },
]


MODE_GUIDES: dict[str, dict[str, Any]] = {
    "简易注销": {
        "label": "简易注销",
        "summary": "适用于未开业、未发生债权债务或已清偿完结、未领用发票且无欠税等符合当地简易注销条件的企业；无需成立清算组、无需债权人公告 45 日，改为公示系统简易注销公告 20 日。",
        "announcement": "国家企业信用信息公示系统简易注销公告 20 日（具体起算/异议处理以当地市场监管口径为准）",
        "documents": ["全体投资人承诺书", "营业执照正副本", "清税证明/税务无异议（按当地要求）", "注销登记申请书"],
        "warnings": [
            "简易注销条件严格：有债权债务、未结税款、未缴销发票、被列入经营异常/严重违法失信名单等，通常不能走简易注销。",
            "公告期内有异议或条件不符，会转为一般注销；已公示的 20 日不能保证一定注销成功。",
            "各地对“未办理涉税事宜/未领用发票/无欠税”等口径不同，以主管税务机关和市场监管要求为准。",
        ],
    },
    "一般注销": {
        "label": "一般注销",
        "summary": "适用于有债权债务、已开展经营、已领用发票或其他不符合简易注销条件的企业；需股东会决议、成立清算组、清算组备案、债权人公告 45 日、清算报告，再办理税务和市场监管注销。",
        "announcement": "清算组备案 + 国家企业信用信息公示系统债权人公告 45 日（以当地市场监管口径为准）",
        "documents": ["股东会注销决议", "清算组备案材料", "清算报告", "债权债务处理/公告材料", "清税证明", "注销登记申请书", "营业执照正副本"],
        "warnings": [
            "一般注销需要清算组依法清算、通知/公告债权人、制作清算报告；不能直接跳过清算。",
            "企业所得税清算所得申报、资产处置、债权债务清理要按税法处理。",
            "顺序/材料各地可能不同；以主管税务机关、市场监管和清算组意见为准。",
        ],
    },
}

#: 简易注销时对流程步骤的覆盖内容（一般注销使用 STEPS 原文）
_SIMPLE_STEP_OVERRIDES: dict[str, dict[str, Any]] = {
    "decision": {
        "summary": "确认是否符合简易注销条件（未开业/无债权债务/未领用发票/无欠税等）；全体投资人签署承诺书，无需成立清算组。",
        "bullets": [
            "确认公司未开业、未发生债权债务或已将债权债务清偿完结；",
            "确认未领用发票、无欠税（滞纳金）及罚款，且不属于经营异常/严重违法失信等限制情形；",
            "全体投资人签署《全体投资人承诺书》；",
            "不符合简易注销条件的，改选「一般注销」，按清算组程序办理。",
        ],
    },
    "tax_clear": {
        "summary": "简易注销通常由税务机关在注销流程中核查清税；仍需结清税款、滞纳金、罚款并处理当期申报。",
        "bullets": [
            "确认所有历史年度/季度申报与缴款无遗漏；",
            "结清税款、滞纳金、罚款；",
            "缴销发票/税控设备（如已领用）；",
            "按税务机关要求取得清税证明/无异议；若税局要求清算申报，按要求处理。",
        ],
    },
    "invoice_tax_control": {
        "bullets": [
            "如已领用发票/税控设备：先缴销空白发票、办理数电票额度注销；",
            "员工个税扣缴到离职/注销月份，处理异议申诉；",
            "社保、公积金停保/注销；",
            "简易注销若存在未缴销发票、欠缴社保等，可能不符合简易条件或需先处理。",
        ],
    },
    "cit_liquidation": {
        "summary": "简易注销通常无需提交清算报告；是否需企业所得税清算申报/最终申报，按主管税务机关要求办理。",
        "bullets": [
            "向主管税务机关确认是否需要办理企业所得税清算申报或最终申报；",
            "如需要：确认清算期间、盘点资产/负债/往来款、处理资产处置；",
            "核对以前年度亏损、预缴税额；",
            "保留税务机关要求的申报表和完税凭证。",
        ],
    },
    "tax_deregister": {
        "summary": "在电子税务局提交注销/清税申请；符合简易注销条件的，按当地“一网通”或简易注销流程取得清税证明/无异议。",
        "bullets": [
            "电子税务局 → 注销税务登记/清税申报；",
            "上传全体投资人承诺书、注销决议等当地要求材料；",
            "跟踪税务机关审核，取得清税证明/无异议；",
            "如税务机关要求转为一般注销或补申报，按通知办理。",
        ],
    },
    "market_deregister": {
        "summary": "在国家企业信用信息公示系统发布简易注销公告 20 日；无异议后提交简易注销登记，无需清算组备案和 45 日债权人公告。",
        "bullets": [
            "公示系统 → 简易注销公告，公告期 20 日；",
            "上传全体投资人承诺书；",
            "公告期内无异议，提交简易注销登记申请；",
            "缴回营业执照正副本，领取注销登记通知书。",
        ],
    },
}


def steps_for(mode: str = "简易注销") -> list[dict[str, Any]]:
    """返回指定注销方式的步骤（简易/一般内容不同，避免两种方式显示一模一样）。"""
    mode = "一般注销" if str(mode) == "一般注销" else "简易注销"
    steps: list[dict[str, Any]] = []
    for base in STEPS:
        step = dict(base)
        step["bullets"] = list(base.get("bullets") or [])
        if mode == "简易注销" and base["key"] in _SIMPLE_STEP_OVERRIDES:
            override = _SIMPLE_STEP_OVERRIDES[base["key"]]
            step["summary"] = override.get("summary", step["summary"])
            step["bullets"] = list(override.get("bullets") or step["bullets"])
        steps.append(step)
    return steps


def current_mode() -> str:
    return "一般注销" if load_progress().get("mode") == "一般注销" else "简易注销"


def mode_guide(mode: str = "简易注销") -> dict[str, Any]:
    mode = "一般注销" if str(mode) == "一般注销" else "简易注销"
    return dict(MODE_GUIDES[mode])


def load_progress() -> dict[str, Any]:
    try:
        path = STATE_FILE()
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        steps = data.get("steps") if isinstance(data, dict) else []
        steps = [bool(x) for x in (steps or [])]
        return {
            "steps": steps + [False] * (TOTAL_STEPS - len(steps)),
            "mode": str((data or {}).get("mode") or "简易注销"),
            "updated_at": str((data or {}).get("updated_at") or ""),
        }
    except Exception:  # noqa: BLE001
        return {"steps": [False] * TOTAL_STEPS, "mode": "简易注销", "updated_at": ""}


def save_progress(steps: list[bool], *, mode: str = "简易注销") -> None:
    try:
        path = STATE_FILE()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({
                "steps": [bool(x) for x in steps[:TOTAL_STEPS]],
                "mode": mode,
                "updated_at": date.today().isoformat(),
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:  # noqa: BLE001
        pass


def health_checks() -> list[dict[str, Any]]:
    """本地数据体检；不代表税务机关结论。"""
    items: list[dict[str, Any]] = []

    def add(key: str, label: str, ok: bool, detail: str, page: str = "") -> None:
        items.append({"key": key, "label": label, "status": "ok" if ok else "warn", "detail": detail, "page": page})

    company = config.get_company()
    add("company", "公司基本信息", bool(company.get("name") and company.get("unified_social_credit_code")),
        "企业名称/统一社会信用代码已填写" if company.get("unified_social_credit_code") else "缺少统一社会信用代码", "settings")

    try:
        data = store.storage_stats()
        pending_invoices = [
            row for row in store.table("invoices").read()
            if str(row.get("status")) not in {"已入账", "已忽略"}
        ]
        add("invoices", "发票是否已处理完", not pending_invoices,
            f"{len(pending_invoices)} 张发票未入账/未忽略" if pending_invoices else "发票均已入账或忽略", "collector")
    except Exception:  # noqa: BLE001
        add("invoices", "发票是否已处理完", False, "发票数据不可读", "collector")

    try:
        active = employees.list_employees(status="在职", include_left=False)
        add("employees", "在职员工处理", not active,
            f"仍有 {len(active)} 名在职员工，需处理个税/社保停保" if active else "无在职员工", "payroll")
    except Exception:  # noqa: BLE001
        add("employees", "在职员工处理", False, "员工数据不可读", "payroll")

    try:
        open_list = open_items.list_open_items()
        add("open_items", "应收/应付是否结清", not open_list,
            f"仍有 {len(open_list)} 笔未结应收/应付" if open_list else "应收应付已结清", "collector")
    except Exception:  # noqa: BLE001
        add("open_items", "应收/应付是否结清", False, "应收应付数据不可读", "collector")

    try:
        # P1-7：注销不是只看当前季度，要检查所有已经登记的历史申报记录是否都已完成。
        filing_rows = store.table("filings").read()
        periods = sorted({str(row.get("period") or "") for row in filing_rows if str(row.get("period") or "")})
        if not periods:
            add("filing", "全部历史期间申报", False,
                "尚未登记任何申报记录：注销前请在电子税务局确认所有历史年度/季度的申报和缴款均已完成。", "filing")
        else:
            incomplete: list[str] = []
            for filing_period in periods:
                state = filing_progress.progress(filing_period)
                pending = [
                    item.get("form_name") or item.get("form_id")
                    for item in state.get("items") or []
                    if item.get("required") and item.get("status") not in ("已申报", "扣缴端申报")
                ]
                if pending:
                    incomplete.append(f"{filing_period}（待处理 {len(pending)} 项）")
            add(
                "filing", "全部历史期间申报", not incomplete,
                "已登记的各期申报均已标记已申报" if not incomplete
                else "仍有期间未完成申报：" + "、".join(incomplete) + "；注销前需补报/核对完所有历史期间。",
                "filing",
            )
    except Exception:  # noqa: BLE001
        add("filing", "全部历史期间申报", False, "无法读取历史申报记录", "filing")

    try:
        archives = filing_archive.list_archives()
        add("archive", "申报资料归档", bool(archives), f"已归档 {len(archives)} 个期间" if archives else "暂无归档，注销前建议归档", "archive_center")
    except Exception:  # noqa: BLE001
        add("archive", "申报资料归档", False, "归档数据不可读", "archive_center")

    try:
        backups = backup.list_backups()
        add("backup", "账套备份", bool(backups), f"已有 {len(backups)} 个备份" if backups else "建议先做一次完整备份", "settings")
    except Exception:  # noqa: BLE001
        add("backup", "账套备份", False, "备份数据不可读", "settings")

    # P1-7：这些事项无法从本地账套确认，必须到外部系统核对；不能给绿色通过。
    external_items = [
        ("tax_arrears", "历史欠税、滞纳金、罚款", "电子税务局清税申报/完税凭证", "filing"),
        ("invoices_cancel", "发票缴销、税控设备/数电票注销", "电子税务局发票缴销", "collector"),
        ("social_arrears", "社保欠费、停保/注销", "社保费客户端/电子税务局", "payroll"),
        ("housing_fund", "住房公积金停缴/注销", "当地公积金中心", "payroll"),
        ("disability_fund", "残疾人就业保障金", "电子税务局/残联", "settlement"),
        ("licenses", "许可证/资质、海关/出口退税、分支机构、股权/不动产处置", "对应主管部门/市场监管/海关", "deregistration"),
    ]
    for key, label, channel, page in external_items:
        items.append({
            "key": key,
            "label": label,
            "status": "warn",
            "detail": f"需外部确认：请到「{channel}」核对并留存回执；本地账套无法确认。",
            "page": page,
            "external": True,
        })
    return items


def build_plan(mode: str | None = None) -> dict[str, Any]:
    progress = load_progress()
    selected_mode = mode or progress.get("mode") or "简易注销"
    selected_mode = "一般注销" if str(selected_mode) == "一般注销" else "简易注销"
    checks = health_checks()
    done = sum(1 for value in progress["steps"] if value)
    warnings = [item for item in checks if item["status"] != "ok"]
    return {
        "steps": steps_for(selected_mode),
        "mode": selected_mode,
        "mode_guide": mode_guide(selected_mode),
        "progress": progress,
        "done": done,
        "total": TOTAL_STEPS,
        "percent": round(done / TOTAL_STEPS * 100, 1),
        "checks": checks,
        "warning_count": len(warnings),
        "disclaimer": "注销条件、材料和流程以当地税务/市场监管/社保/银行要求为准；系统只做引导和本地数据核对。",
    }


def export_checklist(path: str | Path | None = None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    data = build_plan()
    target = Path(path) if path else export_file("公司注销清单", "xlsx", period=f"{date.today().year}", category="交接备份")
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "注销步骤"
    sheet.append(["公司注销流程清单"])
    sheet["A1"].font = Font(bold=True, size=14)
    sheet.append([data["disclaimer"]])
    sheet.append([])
    sheet.append(["序号", "步骤", "完成", "说明"])
    for index, step in enumerate(data["steps"], start=1):
        sheet.append([index, step["title"], "是" if data["progress"]["steps"][index - 1] else "否", step["summary"]])
    sheet.append([])
    sheet.append(["数据体检"])
    for item in data["checks"]:
        sheet.append([item["label"], "通过" if item["status"] == "ok" else "需处理", item["detail"]])
    sheet.column_dimensions["A"].width = 8
    sheet.column_dimensions["B"].width = 36
    sheet.column_dimensions["C"].width = 14
    sheet.column_dimensions["D"].width = 70
    for cell in sheet[5]:
        cell.fill = PatternFill("solid", fgColor="DDEBF7")
        cell.font = Font(bold=True)
    workbook.save(target)
    return target


__all__ = ["STEPS", "TOTAL_STEPS", "load_progress", "save_progress", "health_checks", "build_plan", "export_checklist"]
