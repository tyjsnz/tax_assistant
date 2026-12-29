"""电子税务局「全量发票查询」导出 XLSX 解析（v1.69.1）。

支持两类工作表结构：
* 发票基础信息：一张发票一行（金额/税额/价税合计/购方/销方/票种/状态/是否正数）；
* 信息汇总表：一张发票可能多行（明细行），用于补充「发票项目」名称；没有基础信息表时按发票号码汇总。

严格去重：最终入库统一走 ``save_invoices``，按发票号码严格比对；同一票号不重复导入。
"""

from __future__ import annotations

import io
import re
from datetime import date, datetime
from typing import Any

from openpyxl import load_workbook

from engine.money import round2
from ingest._common import clean_text, detect_invoice_direction, parse_date, parse_number

FORMAT = "XLSX"
BASE_SHEET = "发票基础信息"
ITEM_SHEET = "信息汇总表"


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    return str(value).strip()


def _date_text(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    text = clean_text(value)
    if not text:
        return ""
    parsed = parse_date(text)
    return parsed or text[:10]


def _amount(value: Any) -> float:
    parsed = parse_number(value)
    return round2(parsed or 0.0)


def _headers(row: tuple[Any, ...]) -> list[str]:
    return [clean_text(cell) for cell in row]


def _find_header(rows: list[tuple[Any, ...]], required: tuple[str, ...]) -> tuple[int, list[str]] | None:
    for index, row in enumerate(rows[:12]):
        headers = _headers(row)
        if all(any(req == header for header in headers) for req in required):
            return index, headers
    return None


def _load_rows(data: bytes) -> tuple[dict[str, list[tuple[Any, ...]]], list[str]]:
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets: dict[str, list[tuple[Any, ...]]] = {}
    for ws in wb.worksheets:
        sheets[str(ws.title)] = list(ws.iter_rows(values_only=True))
    wb.close()
    return sheets, list(sheets)


def is_invoice_export_xlsx(data: bytes) -> bool:
    """判断 xlsx 是否为电子税务局「全量发票查询」导出（用于和银行流水 xlsx 分流）。"""
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001
        return False
    try:
        names = list(wb.sheetnames)
        if any(name in names for name in (BASE_SHEET, ITEM_SHEET)):
            return True
        for name in names[:2]:
            ws = wb[name]
            for row in ws.iter_rows(min_row=1, max_row=5, values_only=True):
                headers = set(_headers(row))
                if ("数电发票号码" in headers or "发票号码" in headers) and (
                    "价税合计" in headers or "金额" in headers or "销方名称" in headers
                ):
                    return True
        return False
    finally:
        wb.close()


def _item_name_map(rows: list[tuple[Any, ...]]) -> dict[str, str]:
    """从「信息汇总表」按发票号码汇总项目名称（去重，保留顺序）。"""
    found = _find_header(rows, ("数电发票号码", "货物或应税劳务名称")) or _find_header(
        rows, ("发票号码", "货物或应税劳务名称")
    )
    if not found:
        return {}
    header_index, headers = found
    idx_no = headers.index("数电发票号码") if "数电发票号码" in headers else headers.index("发票号码")
    idx_item = headers.index("货物或应税劳务名称")
    names: dict[str, list[str]] = {}
    for row in rows[header_index + 1 :]:
        if idx_no >= len(row) or idx_item >= len(row):
            continue
        invoice_no = _text(row[idx_no])
        item = _text(row[idx_item])
        if not invoice_no or not item or invoice_no.startswith("合计") or _text(row[0]).startswith("合计"):
            continue
        bucket = names.setdefault(invoice_no, [])
        if item not in bucket:
            bucket.append(item)
    return {number: "；".join(items)[:200] for number, items in names.items()}


def _row_note(raw: dict[str, Any], direction_note: str = "") -> str:
    parts: list[str] = []
    status = _text(raw.get("发票状态"))
    if status and status != "正常":
        parts.append(f"发票状态：{status}")
    if _text(raw.get("是否正数发票")) == "否":
        parts.append("红字发票（负数）")
    risk = _text(raw.get("发票风险等级"))
    if risk and risk not in ("正常", "低风险"):
        parts.append(f"发票风险等级：{risk}")
    remark = _text(raw.get("备注"))
    if remark:
        parts.append(f"备注：{remark[:180]}")
    if direction_note:
        parts.append(direction_note)
    return "；".join(parts)[:400]


def _raw_json(row: list[Any], headers: list[str]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for index, header in enumerate(headers):
        if index >= len(row) or not header:
            continue
        value = row[index]
        if isinstance(value, (datetime, date)):
            value = value.strftime("%Y-%m-%d %H:%M:%S")
        data[header] = value
    return data


def _make_invoice(
    raw: dict[str, Any],
    *,
    item_name: str,
    sheet: str,
    filename: str,
) -> dict[str, Any] | None:
    invoice_no = _text(raw.get("数电发票号码")) or _text(raw.get("发票号码"))
    if not invoice_no:
        return None
    invoice_code = _text(raw.get("发票代码"))
    seller = _text(raw.get("销方名称"))
    buyer = _text(raw.get("购买方名称"))
    seller_id = _text(raw.get("销方识别号"))
    buyer_id = _text(raw.get("购方识别号"))
    direction, direction_note = detect_invoice_direction(seller, buyer, seller_id=seller_id, buyer_id=buyer_id)
    amount = _amount(raw.get("金额"))
    tax = _amount(raw.get("税额"))
    total = _amount(raw.get("价税合计"))
    if total == 0 and (amount or tax):
        total = round2(amount + tax)
    raw_type = _text(raw.get("发票票种")) or _text(raw.get("发票类型"))
    # 税务导出的“数电发票（通行费发票）/（铁路电子客票）”属于普通发票类凭证；
    # 直接传给 detect_invoice_kind 会因缺少“普通”字样落为“其他”，这里统一映射。
    if "专用" in raw_type:
        invoice_type = "专用发票"
    elif any(word in raw_type for word in ("普通发票", "通行费", "铁路", "客票")):
        invoice_type = "普通发票"
    else:
        invoice_type = raw_type or "普通发票"
    payload = {
        "invoice_no": invoice_no,
        "invoice_code": invoice_code,
        "invoice_date": _date_text(raw.get("开票日期")),
        "invoice_type": invoice_type,
        "item_name": item_name,
        "issue_method": "",
        "specific_mark": "",
        "seller": seller,
        "seller_id": seller_id,
        "buyer": buyer,
        "buyer_id": buyer_id,
        "amount_exclusive": amount,
        "tax_amount": tax,
        "total_inclusive": total,
        "direction": direction,
        "status": "待匹配",
        "source_format": FORMAT,
        "source_file": filename,
        "note": _row_note(raw, direction_note),
        "full_text": " ".join(
            str(value) for value in [invoice_no, seller, buyer, item_name, raw_type, _text(raw.get("备注"))] if value
        ),
        "raw_json": {**raw, "_sheet": sheet},
    }
    return payload


def _invoices_from_base(rows: list[tuple[Any, ...]], items: dict[str, str], filename: str) -> tuple[list[dict[str, Any]], list[str]]:
    found = _find_header(rows, ("数电发票号码", "价税合计")) or _find_header(rows, ("发票号码", "价税合计"))
    if not found:
        return [], []
    header_index, headers = found
    invoices: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for row in rows[header_index + 1 :]:
        if not row:
            continue
        raw = {headers[i]: row[i] for i in range(min(len(headers), len(row))) if headers[i]}
        seq = _text(raw.get("序号"))
        if seq.startswith("合计") or _text(row[0]).startswith("合计"):
            continue
        invoice_no = _text(raw.get("数电发票号码")) or _text(raw.get("发票号码"))
        if not invoice_no:
            continue
        if invoice_no in seen:
            warnings.append(f"票号 {invoice_no} 在表内重复出现，已只保留第一条")
            continue
        seen.add(invoice_no)
        payload = _make_invoice(raw, item_name=items.get(invoice_no, ""), sheet=BASE_SHEET, filename=filename)
        if payload:
            invoices.append(payload)
    return invoices, warnings


def _invoices_from_items(rows: list[tuple[Any, ...]], filename: str) -> tuple[list[dict[str, Any]], list[str]]:
    """没有「发票基础信息」时，从「信息汇总表」按发票号码汇总。"""
    found = _find_header(rows, ("数电发票号码", "价税合计")) or _find_header(rows, ("发票号码", "价税合计"))
    if not found:
        return [], ["未找到「发票基础信息」或可识别的「信息汇总表」表头。"]
    header_index, headers = found
    grouped: dict[str, dict[str, Any]] = {}
    items: dict[str, list[str]] = {}
    for row in rows[header_index + 1 :]:
        if not row:
            continue
        raw = {headers[i]: row[i] for i in range(min(len(headers), len(row))) if headers[i]}
        if _text(raw.get("序号")).startswith("合计") or _text(row[0]).startswith("合计"):
            continue
        invoice_no = _text(raw.get("数电发票号码")) or _text(raw.get("发票号码"))
        if not invoice_no:
            continue
        bucket = grouped.get(invoice_no)
        if bucket is None:
            bucket = {
                "invoice_no": invoice_no,
                "invoice_code": _text(raw.get("发票代码")),
                "invoice_date": _date_text(raw.get("开票日期")),
                "seller": _text(raw.get("销方名称")),
                "seller_id": _text(raw.get("销方识别号")),
                "buyer": _text(raw.get("购买方名称")),
                "buyer_id": _text(raw.get("购方识别号")),
                "发票票种": _text(raw.get("发票票种")),
                "发票状态": _text(raw.get("发票状态")),
                "是否正数发票": _text(raw.get("是否正数发票")),
                "发票风险等级": _text(raw.get("发票风险等级")),
                "备注": "",
                "amount_exclusive": 0.0,
                "tax_amount": 0.0,
                "total_inclusive": 0.0,
            }
            grouped[invoice_no] = bucket
        bucket["amount_exclusive"] = round2(float(bucket["amount_exclusive"]) + _amount(raw.get("金额")))
        bucket["tax_amount"] = round2(float(bucket["tax_amount"]) + _amount(raw.get("税额")))
        bucket["total_inclusive"] = round2(float(bucket["total_inclusive"]) + _amount(raw.get("价税合计")))
        item = _text(raw.get("货物或应税劳务名称"))
        if item:
            items.setdefault(invoice_no, [])
            if item not in items[invoice_no]:
                items[invoice_no].append(item)
    invoices: list[dict[str, Any]] = []
    for number, bucket in grouped.items():
        raw = dict(bucket)
        raw["数电发票号码"] = number
        raw["金额"] = raw.pop("amount_exclusive")
        raw["税额"] = raw.pop("tax_amount")
        raw["价税合计"] = raw.pop("total_inclusive")
        raw["货物或应税劳务名称"] = "；".join(items.get(number, []))
        invoice = _make_invoice(raw, item_name=raw["货物或应税劳务名称"][:200], sheet=ITEM_SHEET, filename=filename)
        if invoice:
            invoices.append(invoice)
    return invoices, []


def parse_invoice_excel(data: bytes, filename: str = "") -> dict[str, Any]:
    """解析电子税务局全量发票导出 xlsx，返回与 ``parse_invoice_bytes`` 相同结构。"""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("parse_invoice_excel 的 data 必须是 bytes")
    data = bytes(data)
    try:
        sheets, names = _load_rows(data)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False, "format": FORMAT, "invoices": [], "text": "",
            "errors": [f"xlsx 读取失败：{exc}（请确认是电子税务局导出的 .xlsx，且不是加密文件）"],
        }
    if not sheets:
        return {"ok": False, "format": FORMAT, "invoices": [], "text": "", "errors": ["xlsx 中没有工作表。"]}

    items: dict[str, str] = {}
    if ITEM_SHEET in sheets:
        try:
            items = _item_name_map(sheets[ITEM_SHEET])
        except Exception:  # noqa: BLE001
            items = {}

    invoices: list[dict[str, Any]] = []
    warnings: list[str] = []
    if BASE_SHEET in sheets:
        invoices, warnings = _invoices_from_base(sheets[BASE_SHEET], items, filename)
    if not invoices:
        # 兼容只有信息汇总表，或 sheet 名被修改的导出
        for name in names:
            if name == ITEM_SHEET or not any("发票" in str(n) for n in names):
                found, _ = _invoices_from_items(sheets[name], filename)
                if found:
                    invoices = found
                    break
        if not invoices and ITEM_SHEET in sheets:
            invoices, warnings = _invoices_from_items(sheets[ITEM_SHEET], filename)

    if not invoices:
        return {
            "ok": False, "format": FORMAT, "invoices": [], "text": "；".join(names),
            "errors": ["未识别到发票数据：需要「发票基础信息」或「信息汇总表」工作表（电子税务局全量发票查询导出）。"],
        }

    # 统一规范化（方向、票种、备注、待匹配状态）
    from ingest.invoice_parser import normalize_invoice

    normalized: list[dict[str, Any]] = []
    for payload in invoices:
        normalized.append(normalize_invoice(payload, source_format=FORMAT))

    # 方向判定兜底：若当前公司不是本表购销方（例如导入另一家公司的导出表），
    # detect_invoice_direction 会默认销项；改为按表内购销方分布判断：
    # 购买方唯一 → 收到的发票（进项）；销售方唯一 → 开具的发票（销项）。
    unmatched = [item for item in normalized if "无法根据销售方/购买方判断开票方向" in str(item.get("note") or "")]
    if unmatched:
        buyers = {str(item.get("buyer") or "").strip() for item in normalized if str(item.get("buyer") or "").strip()}
        sellers = {str(item.get("seller") or "").strip() for item in normalized if str(item.get("seller") or "").strip()}
        forced = ""
        if len(buyers) == 1 and len(sellers) > 1:
            forced = "进项"
        elif len(sellers) == 1 and len(buyers) > 1:
            forced = "销项"
        elif any(word in str(filename) for word in ("收到", "取得", "进项")):
            forced = "进项"
        elif any(word in str(filename) for word in ("开具", "开出", "销项")):
            forced = "销项"
        if forced:
            for item in unmatched:
                item["direction"] = forced
                old_note = str(item.get("note") or "")
                old_note = old_note.replace("无法根据销售方/购买方判断开票方向，已默认销项，请人工确认。", "")
                old_note = old_note.replace("；；", "；").strip("；")
                note = "按导出表购销方分布判定为" + ("进项（购买方统一）" if forced == "进项" else "销项（销售方统一）") + "，请核对当前公司是否选对"
                item["note"] = (old_note + "；" + note).strip("；")
            text_note = f"已按表内购销方分布判定为{forced}（当前公司可能不是本表购销方，请确认）"
        else:
            text_note = ""
    else:
        text_note = ""

    red_count = sum(1 for item in normalized if float(item.get("total_inclusive") or 0) < 0)
    flushed_count = sum(1 for item in normalized if "已红冲" in str(item.get("note") or ""))
    text = (
        f"电子税务局全量发票导出：识别 {len(normalized)} 张发票"
        + (f"；其中红字/负数 {red_count} 张" if red_count else "")
        + (f"；已红冲蓝票 {flushed_count} 张" if flushed_count else "")
        + (f"；警告：{'；'.join(warnings)}" if warnings else "")
        + (f"；{text_note}" if text_note else "")
    )
    return {"ok": True, "format": FORMAT, "invoices": normalized, "text": text, "errors": []}


__all__ = ["FORMAT", "is_invoice_export_xlsx", "parse_invoice_excel"]
