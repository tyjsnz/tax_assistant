"""电子税务局「全量发票查询」导出 XLSX：解析、严格票号去重、上传/文件夹扫描（v1.69.1）。"""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook

import ledger
from ledger.store import table
import ingest.collector as collector
import ingest.importer as importer
import ingest.invoice_parser as invoice_parser
from ingest.invoice_excel import is_invoice_export_xlsx, parse_invoice_excel


def _sample_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "信息汇总表"
    ws.append(["序号", "发票代码", "发票号码", "数电发票号码", "销方识别号", "销方名称", "购方识别号", "购买方名称",
               "开票日期", "货物或应税劳务名称", "金额", "税率", "税额", "价税合计", "发票状态", "是否正数发票"])
    items = [
        ("1", "26512000000000000001", "91510100AAAA", "四川技术服务有限公司", "134.65", "1%", "1.35", "136.0", "正常", "是", "*生产生活服务*网络技术服务费"),
        ("2", "26537000000000000002", "91530000BBBB", "云南交通投资有限公司", "35.05", "3%", "1.05", "36.1", "正常", "是", "*经营租赁*通行费"),
        ("3", "26532000000000000003", "91510100AAAA", "四川技术服务有限公司", "-134.65", "1%", "-1.35", "-136.0", "正常", "否", "*生产生活服务*网络技术服务费"),
        ("4", "26532000000000000004", "91510100AAAA", "四川技术服务有限公司", "134.65", "1%", "1.35", "136.0", "已红冲-全额", "是", "*生产生活服务*网络技术服务费"),
    ]
    for seq, no, seller_id, seller, amount, rate, tax, total, status, positive, item in items:
        ws.append([seq, "", "", no, seller_id, seller, "91530111316372134F", "昆明霖尚科技有限公司",
                   "2026-12-28 10:00:00", item, float(amount), rate, float(tax), float(total), status, positive])

    base = wb.create_sheet("发票基础信息")
    base.append(["序号", "发票代码", "发票号码", "数电发票号码", "销方识别号", "销方名称", "购方识别号", "购买方名称",
                 "开票日期", "金额", "税额", "价税合计", "发票来源", "发票票种", "发票状态", "是否正数发票",
                 "发票风险等级", "开票人", "备注"])
    base_rows = [
        ("1", "26512000000000000001", "91510100AAAA", "四川技术服务有限公司", 134.65, 1.35, 136.0, "数电发票（普通发票）", "正常", "是", None),
        ("2", "26537000000000000002", "91530000BBBB", "云南交通投资有限公司", 35.05, 1.05, 36.1, "数电发票（通行费发票）", "正常", "是", None),
        ("3", "26532000000000000003", "91510100AAAA", "四川技术服务有限公司", -134.65, -1.35, -136.0, "数电发票（普通发票）", "正常", "否", "被红冲蓝字数电发票号码：26532000000000000004"),
        ("4", "26532000000000000004", "91510100AAAA", "四川技术服务有限公司", 134.65, 1.35, 136.0, "数电发票（普通发票）", "已红冲-全额", "是", None),
    ]
    for seq, no, seller_id, seller, amount, tax, total, kind, status, positive, remark in base_rows:
        base.append([seq, "", "", no, seller_id, seller, "91530111316372134F", "昆明霖尚科技有限公司",
                     "2026-12-28 10:00:00", amount, tax, total, "电子发票服务平台", kind, status, positive,
                     "正常", "测试开票人", remark])
    base.append(["合计行", None, None, None, None, None, None, None, None, 169.7, 2.4, None, None, None, None, None, None, None, None])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_tax_export_xlsx_fields_and_red_invoices():
    data = _sample_xlsx()
    assert is_invoice_export_xlsx(data) is True
    result = parse_invoice_excel(data, "全量发票查询导出结果.xlsx")
    assert result["ok"] is True
    invoices = {item["invoice_no"]: item for item in result["invoices"]}
    assert set(invoices) == {
        "26512000000000000001", "26537000000000000002",
        "26532000000000000003", "26532000000000000004",
    }
    first = invoices["26512000000000000001"]
    assert first["invoice_date"] == "2026-12-28"
    assert first["seller"] == "四川技术服务有限公司"
    assert first["buyer"] == "昆明霖尚科技有限公司"
    assert first["item_name"] == "*生产生活服务*网络技术服务费"
    assert first["total_inclusive"] == 136.0
    assert first["invoice_type"] == "普票"
    assert first["direction"] == "进项"  # 当前公司不是购销方时，按购买方统一判定为收到发票
    assert "当前公司" in first["note"] or "进项" in first["note"]
    toll = invoices["26537000000000000002"]
    assert toll["invoice_type"] == "普票"
    assert toll["item_name"] == "*经营租赁*通行费"
    red = invoices["26532000000000000003"]
    assert red["total_inclusive"] == -136.0
    assert "红字发票" in red["note"]
    flushed = invoices["26532000000000000004"]
    assert "已红冲-全额" in flushed["note"]
    # 合计行不能当作发票导入
    assert "合计行" not in invoices


def test_xlsx_import_and_strict_duplicate_number():
    data = _sample_xlsx()
    first = importer.import_invoice_files([("全量发票查询导出结果.xlsx", data)], auto_match=False)
    assert first["saved"] == 4
    assert first["skipped"] == 0
    assert table("invoices").count() == 4
    assert table("bank_transactions").count() == 0  # 不能误判为银行流水

    # 同一文件再次导入：全部按票号跳过
    second = importer.import_invoice_files([("全量发票查询导出结果 (1).xlsx", data)], auto_match=False)
    assert second["saved"] == 0
    assert second["skipped"] == 4
    assert table("invoices").count() == 4
    assert all("重复" in str(item.get("reason")) for item in second["skipped_details"])


def test_strict_dedupe_same_invoice_no_even_if_date_amount_differ():
    """同一票号即使日期/金额被改过，也不能再次导入。"""
    base = {"invoice_no": "26512000000000000001", "invoice_date": "2025-01-01",
            "seller": "A", "buyer": "B", "total_inclusive": 100.0, "amount_exclusive": 100.0,
            "tax_amount": 0.0, "direction": "进项", "invoice_type": "普票", "status": "待匹配",
            "source_format": "XML", "raw_json": {}}
    assert len(invoice_parser.save_invoices([base])["saved"]) == 1
    variant = {**base, "invoice_date": "2026-12-31", "total_inclusive": 999.0, "amount_exclusive": 999.0}
    result = invoice_parser.save_invoices([variant])
    assert result["saved"] == []
    assert result["skipped"] and "重复" in result["skipped"][0]["reason"]
    assert table("invoices").count() == 1
    assert table("invoices").read()[0]["total_inclusive"] == 100.0


def test_import_files_auto_classifies_invoice_xlsx_not_bank():
    data = _sample_xlsx()
    result = importer.import_files([("全量发票查询导出结果 (1).xlsx", data)], auto_match=False)
    assert result["invoices"] == 4
    assert result["transactions"] == 0
    assert result["by_format"].get("XLSX") == 1
    assert result["errors"] == []


def test_collector_folder_scans_xlsx_and_skips_existing_ticket_numbers(tmp_path):
    data = _sample_xlsx()
    folder = tmp_path / "invoices"
    folder.mkdir()
    (folder / "全量发票查询导出结果 (1).xlsx").write_bytes(data)
    result = collector.collect_folder(str(folder), auto_match=False)
    assert result["scanned"] == 1
    assert result["imported"] == 4
    assert table("invoices").count() == 4

    # 再次扫描原文件：文件哈希已处理，跳过
    again = collector.collect_folder(str(folder), auto_match=False)
    assert again["imported"] == 0
    assert again["skipped"] >= 1

    # 新文件含同票号 4 张 + 1 张新票：重复的 4 张必须跳过，只新增 1 张
    data2 = _sample_xlsx()
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data2))
    base = wb["发票基础信息"]
    base.append(["5", "", "", "26512000000000000005", "91510100CCCC", "新增服务商", "91530111316372134F",
                 "昆明霖尚科技有限公司", "2026-12-29 10:00:00", 50.0, 0.5, 50.5, "电子发票服务平台",
                 "数电发票（普通发票）", "正常", "是", "正常", "测试", None])
    buf = io.BytesIO()
    wb.save(buf)
    (folder / "全量发票查询导出结果 (2).xlsx").write_bytes(buf.getvalue())
    third = collector.collect_folder(str(folder), auto_match=False)
    # 原文件哈希跳过；新文件里 4 张同票号全部跳过，只新增 1 张
    assert third["imported"] == 1
    assert third["skipped_records"] == 4
    assert table("invoices").count() == 5
