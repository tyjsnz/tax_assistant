"""已申报企业所得税年度申报表（A100000/A106000）的解析、归档与亏损衔接（v1.69.8）。

* 把电子税务局实际申报成功的 A 类年度申报表 PDF 原样归档到当前公司数据目录；
* 解析主表 A100000 关键数据 + A106000 亏损明细，形成年度申报台账；
* 按 A106000 的「当年可结转以后年度弥补的亏损额」自动新增/更新亏损弥补台账；
* 2026 年度申报完成后同样上传归档，2027 年及以后年度汇算继续使用其亏损数据。

只在本机保存；不上传、不提交 Git；不代替电子税务局申报。
"""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any

import config
from engine.money import round2
from ledger import settlement as settlement_ledger
from ledger.audit import log_user_action
from ledger.store import table

TABLE = "annual_return_archives"
LOSSTABLE = "loss_carryforwards"
SUBDIR = "annual_returns"

_MONEY = re.compile(r"-?[\d,]+\.\d{2}")


def _num(value: str | None) -> float | None:
    if value is None:
        return None
    text = str(value).replace(",", "").strip()
    if not text:
        return None
    try:
        return round2(float(text))
    except ValueError:
        return None


def _amount(label: str, text: str) -> float | None:
    """在申报表文本中找含 label 的行，取该行最后一个金额。"""
    for line in text.splitlines():
        if label in line:
            found = _MONEY.findall(line)
            if found:
                return _num(found[-1])
    return None


def _year_from_text(text: str, losses: list[dict[str, Any]]) -> str:
    match = re.search(r"税款所属期间[：:]\s*(\d{4})-\d{1,2}-\d{1,2}\s*至\s*(\d{4})-\d{1,2}-\d{1,2}", text)
    if match:
        return match.group(2)
    for row in losses:
        if row.get("current_year"):
            return str(row["year"])
    return ""


def _parse_losses(text: str) -> list[dict[str, Any]]:
    """解析 A106000 各年度亏损明细（一般企业 5 年）。"""
    rows: list[dict[str, Any]] = []
    in_loss = False
    for line in text.splitlines():
        if "A106000" in line:
            in_loss = True
            continue
        if not in_loss:
            continue
        match = re.match(r"^\s*(\d{1,2})\s+\S+\s+(20\d{2})\s+(.+)$", line)
        if not match or "一般企业" not in line:
            continue
        year = match.group(2)
        rest = match.group(3)
        before, _, after = rest.partition("一般企业")
        # 当年境内所得额：年度后的第一个金额
        before_nums = _MONEY.findall(before)
        current_income = _num(before_nums[0]) if before_nums else None
        vals = [v for v in _MONEY.findall(after)]
        if len(vals) < 5:
            continue
        loss_original = _num(vals[0]) or 0.0
        carry = _num(vals[4]) or 0.0
        used_domestic = _num(vals[2]) or 0.0
        used_foreign = _num(vals[3]) or 0.0
        rows.append({
            "year": year,
            "current_income": current_income,
            "loss_original": round2(abs(min(loss_original, 0.0))),
            "used_total": round2(max(0.0, abs(min(loss_original, 0.0)) - carry)),
            "used_this_year": round2(used_domestic + used_foreign),
            "carried_forward": round2(max(carry, 0.0)),
            "expire_year": str(int(year) + 5),
            "current_year": False,
        })
    # 最后一行「本年度」的 current_income 是本年所得；以上按行号顺序，行号 11 是本年
    for row in rows:
        # 2025 年申报表：2025 年行「当年亏损额」=0，本年所得在 current_income
        if row["year"] and row["loss_original"] == 0:
            row["current_year"] = False
    return rows


def _parse_basic(text: str) -> dict[str, Any]:
    assets = re.search(r"103资产总额[^\n]*?([\d,]+\.\d{2})", text)
    employees = re.search(r"104从业人数[^\n]*?(\d+)", text)
    small = False
    for line in text.splitlines():
        if "109小型微利企业" in line:
            small = "■是" in line or "☑" in line or "是" in line.split("109小型微利企业")[-1][:12]
            break
    filing = re.search(r"受理日期[：:]\s*(\d{4})年(\d{1,2})月(\d{1,2})日", text)
    return {
        "total_assets_wan": _num(assets.group(1)) if assets else None,
        "employees": int(employees.group(1)) if employees else None,
        "small_low_profit": small,
        "filing_date": f"{filing.group(1)}-{int(filing.group(2)):02d}-{int(filing.group(3)):02d}" if filing else "",
    }


def _parse_summary(text: str) -> dict[str, Any]:
    fields = {
        "revenue": "一、营业收入",
        "cost": "减：营业成本",
        "taxes_surcharges": "减：税金及附加",
        "admin_expense": "减：管理费用",
        "rd_expense": "减：研发费用",
        "nonop_income": "加：营业外收入",
        "nonop_expense": "减：营业外支出",
        "profit_total": "三、利润总额",
        "adjustment_add": "加：纳税调整增加额",
        "adjustment_reduce": "减：纳税调整减少额",
        "exempt_deduction": "免税、减计收入及加计扣除",
        "adjusted_income": "四、纳税调整后所得",
        "loss_used": "减：弥补以前年度亏损",
        "taxable_income": "五、应纳税所得额",
        "tax_payable": "六、应纳所得税额",
        "tax_reduction": "减：减免所得税额",
        "actual_tax": "八、实际应纳所得税额",
        "prepaid_tax": "减：本年累计预缴所得税额",
        "payable": "九、本年应补（退）所得税额",
        "actual_payable": "十、本年实际应补（退）所得税额",
    }
    summary: dict[str, Any] = {key: _amount(label, text) for key, label in fields.items()}
    # 免税、减计收入及加计扣除：长标签可能换行，兜底按短标签
    if summary.get("exempt_deduction") is None:
        summary["exempt_deduction"] = _amount("免税、减计收入", text)
    rate = re.search(r"税率（25%）\s*([\d.]+)%", text)
    summary["tax_rate"] = float(rate.group(1)) if rate else None
    return summary


def parse_annual_return_text(text: str) -> dict[str, Any]:
    """解析年度申报表提取文本；返回 {ok, year, summary, losses, warnings, errors}。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not str(text or "").strip():
        return {"ok": False, "year": "", "summary": {}, "losses": [], "warnings": [], "errors": ["PDF 未提取到文字（可能是扫描件）。请上传电子税务局导出的文字版 PDF。"]}
    text = str(text)
    if "A100000" not in text or "企业所得税年度纳税申报" not in text:
        errors.append("未识别到企业所得税年度纳税申报表 A100000（请确认是电子税务局导出的年度申报表 PDF）。")
    summary = _parse_summary(text)
    if "A106000" in text:
        losses = _parse_losses(text)
        total = _amount("可结转以后年度弥补的亏损额合计", text)
        if total is not None:
            summary["carryforward_total"] = total
    else:
        losses = []
        warnings.append("未识别到 A106000 亏损弥补明细表；只归档主表，不自动更新亏损台账。")
    if "A100000" in text and summary.get("taxable_income") is None and summary.get("profit_total") is None:
        errors.append("已找到 A100000 字样，但未解析到利润总额/应纳税所得额，可能不是完整申报表或格式不受支持。")
    year = _year_from_text(text, losses)
    if not year:
        errors.append("未能识别申报年度（税款所属期间）。")
    summary.update(_parse_basic(text))
    if summary.get("taxable_income") is not None and summary.get("carryforward_total") is not None:
        # 粗略交叉校验：应纳税所得额应 ≤ 调整后所得；此处不做硬性拒绝
        pass
    return {"ok": not errors, "year": year, "summary": summary, "losses": losses, "warnings": warnings, "errors": errors}


def parse_annual_return_pdf(data: bytes, filename: str = "") -> dict[str, Any]:
    """解析已申报年度申报表 PDF（仅支持文字版 PDF）。"""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("parse_annual_return_pdf 的 data 必须是 bytes")
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(bytes(data)))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "year": "", "summary": {}, "losses": [], "warnings": [], "errors": [f"PDF 读取失败：{exc}"]}
    return parse_annual_return_text(text)


def annual_return_dir(year: str = "") -> Path:
    base = Path(config.DATA_DIR) / SUBDIR
    return base / str(year) if str(year or "").strip() else base


def list_annual_returns(year: Any = None) -> list[dict[str, Any]]:
    rows = table(TABLE).read()
    if year not in (None, ""):
        rows = [row for row in rows if str(row.get("year") or "") == str(year)]
    return sorted(rows, key=lambda row: (str(row.get("year") or ""), str(row.get("created_at") or "")), reverse=True)


def get_annual_return(year: Any) -> dict[str, Any] | None:
    rows = list_annual_returns(year)
    return rows[0] if rows else None


def annual_return_path(row: dict[str, Any]) -> Path:
    raw = str(row.get("path") or "")
    path = Path(raw)
    return path if path.is_absolute() else Path(config.DATA_DIR) / path


def read_annual_return_file(row: dict[str, Any]) -> bytes:
    path = annual_return_path(row)
    return path.read_bytes() if path.exists() else b""


def _safe_file_name(filename: str, year: str) -> str:
    name = Path(str(filename or "")).name.strip() or f"企业所得税年度申报表_{year}.pdf"
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def import_annual_return_pdf(
    data: bytes,
    filename: str = "",
    *,
    backup: bool = True,
    apply_losses: bool = True,
) -> dict[str, Any]:
    """解析 + 归档已申报年度申报表 PDF，并按 A106000 更新亏损弥补台账（幂等）。"""
    parsed = parse_annual_return_pdf(data, filename)
    if not parsed.get("ok"):
        return {"ok": False, "errors": parsed.get("errors") or ["解析失败"], "parsed": parsed}
    year = str(parsed["year"])
    digest = hashlib.sha256(bytes(data)).hexdigest()
    backups: list[str] = []
    if backup:
        try:
            from ledger.store import backup_all

            backups = [str(p) for p in backup_all(tag="before_annual_return_import")]
        except Exception:  # noqa: BLE001
            backups = []
    # 归档文件落盘（同年度同哈希幂等；不同版本加哈希后缀避免覆盖）
    target_dir = annual_return_dir(year)
    target_dir.mkdir(parents=True, exist_ok=True)
    name = _safe_file_name(filename, year)
    target = target_dir / name
    if target.exists():
        existing_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        if existing_hash != digest:
            target = target_dir / f"{target.stem}_{digest[:8]}{target.suffix}"
    target.write_bytes(bytes(data))
    try:
        target.chmod(0o600)
    except OSError:
        pass
    rel_path = str(target.relative_to(Path(config.DATA_DIR)))
    previous = get_annual_return(year)
    losses_added: list[dict[str, Any]] = []
    losses_updated: list[dict[str, Any]] = []
    losses_skipped: list[dict[str, Any]] = []
    warnings: list[str] = list(parsed.get("warnings") or [])
    summary = dict(parsed.get("summary") or {})
    losses = list(parsed.get("losses") or [])
    note = f"已申报年度申报表归档；文件 SHA-256 {digest[:16]}…；{('申报日期 ' + str(summary.get('filing_date') or '未识别'))}"

    archive_table = table(TABLE)
    payload = {
        "year": year,
        "form_type": "A100000 / A106000",
        "file_name": target.name,
        "path": rel_path,
        "file_hash": digest,
        "size_bytes": len(bytes(data)),
        "summary_json": summary,
        "losses_json": losses,
        "filing_date": str(summary.get("filing_date") or ""),
        "note": note,
    }
    if previous:
        archive_row = archive_table.update(str(previous["id"]), payload)
        archive_action = "updated"
    else:
        archive_row = archive_table.append(payload)
        archive_action = "created"

    if apply_losses and losses:
        existing_by_year = {str(row.get("year") or ""): row for row in table(LOSSTABLE).read()}
        for item in losses:
            loss_year = str(item.get("year") or "")
            original = round2(item.get("loss_original"))
            carried = round2(item.get("carried_forward"))
            if not loss_year or original <= 0:
                continue
            used = round2(max(0.0, original - carried))
            note_loss = f"根据{year}年度企业所得税年度申报表A106000：{loss_year}年度亏损{original:.2f}，已弥补{used:.2f}，剩余{carried:.2f}；到期{int(loss_year) + 5}年"
            existing = existing_by_year.get(loss_year)
            if existing:
                if abs(float(existing.get("loss_amount") or 0) - original) <= 0.01:
                    if abs(float(existing.get("used_amount") or 0) - used) > 0.01 or str(existing.get("note") or "") != note_loss:
                        updated = settlement_ledger.update_loss(str(existing["id"]), {"used_amount": used, "note": note_loss})
                        losses_updated.append({"year": loss_year, "loss_amount": original, "used_amount": used, "remaining": carried, "id": updated.get("id")})
                    else:
                        losses_skipped.append({"year": loss_year, "loss_amount": original, "used_amount": used, "remaining": carried, "reason": "已存在且一致"})
                else:
                    losses_skipped.append({"year": loss_year, "loss_amount": original, "used_amount": used, "remaining": carried, "reason": "台账已有同年度亏损但金额不同，未自动覆盖"})
                    warnings.append(f"{loss_year} 年亏损台账金额与申报表不一致，未自动覆盖，请人工核对。")
            elif carried > 0:
                added = settlement_ledger.add_loss(loss_year, original, used_amount=used, note=note_loss)
                losses_added.append({"year": loss_year, "loss_amount": original, "used_amount": used, "remaining": carried, "id": added.get("id")})
            else:
                losses_skipped.append({"year": loss_year, "loss_amount": original, "used_amount": used, "remaining": carried, "reason": "已无结转余额，不新增"})
    log_user_action(
        "导入年度申报表归档",
        f"{year} 年度（{archive_action}）；文件 {target.name}；SHA-256 {digest[:16]}…；"
        f"亏损新增 {len(losses_added)} 条、更新 {len(losses_updated)} 条、跳过 {len(losses_skipped)} 条。",
    )
    return {
        "ok": True,
        "year": year,
        "archive": archive_row,
        "archive_action": archive_action,
        "parsed": parsed,
        "losses_added": losses_added,
        "losses_updated": losses_updated,
        "losses_skipped": losses_skipped,
        "warnings": warnings,
        "backups": backups,
    }


__all__ = [
    "parse_annual_return_text",
    "parse_annual_return_pdf",
    "import_annual_return_pdf",
    "list_annual_returns",
    "get_annual_return",
    "annual_return_path",
    "read_annual_return_file",
    "annual_return_dir",
]
