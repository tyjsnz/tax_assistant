"""已申报企业所得税年度申报表归档/导入（v1.69.8）。"""

from __future__ import annotations

import hashlib

from ledger import annual_return
from ledger.store import table

SAMPLE_2025 = "\n".join([
    "中华人民共和国企业所得税年度纳税申报表",
    "税款所属期间： 2025-01-01 至 2025-12-31",
    "A000000 企业所得税年度纳税申报基础信息表",
    "103资产总额（填写平均值，单位：万元） 715.34 104从业人数（填写平均值，单位：人） 10",
    "109小型微利企业 ■是 □否",
    "A106000 企业所得税弥补亏损明细表",
    "9 前二年度 2023 -51,253.15 0.00 0.00 0.00 0.00 一般企业 -51,253.15 -51,253.15 27,831.74 0.00 23,421.41",
    "10 前一年度 2024 -356,153.37 0.00 0.00 0.00 0.00 一般企业 -356,153.37 -356,153.37 0.00 0.00 356,153.37",
    "11 本年度 2025 205,389.24 0.00 0.00 0.00 0.00 一般企业 0.00 0.00205,389.24 0.00 0.00",
    "12 可结转以后年度弥补的亏损额合计 379,574.78",
    "A100000 企业所得税年度纳税申报主表",
    "一、营业收入（填写A101010/101020/103000） 1,200,837.62",
    "2   减：营业成本（填写A102010/102020/103000） 419,287.27",
    "3   减：税金及附加 1,064.00",
    "5   减：管理费用（填写A104000） 578,510.00",
    "16   加：营业外收入（填写A101010/101020/103000） 3,407.99",
    "18 三、利润总额（15+16-17） 205,384.34",
    "20   加：纳税调整增加额（填写A105000） 4.90",
    "24 四、纳税调整后所得（18－19＋20－21－22＋23） 205,389.24",
    "26   减：弥补以前年度亏损（填写A106000） 205,389.24",
    "28 五、应纳税所得额（24－25－26－27） 0.00",
    "税率（25%） 25.00%",
    "30 六、应纳所得税额（28×29） 0.00",
    "36 八、实际应纳所得税额（33+34-35） 0.00",
    "37   减：本年累计预缴所得税额 0.00",
    "38 九、本年应补（退）所得税额（36-37） 0.00",
    "45 十、本年实际应补（退）所得税额（38－42－43－44） 0.00",
    "受理日期： 2026年05月29日",
])


def _fake_parse(data, filename=""):
    return annual_return.parse_annual_return_text(SAMPLE_2025)


def test_parse_2025_a100000_and_a106000_text():
    parsed = annual_return.parse_annual_return_text(SAMPLE_2025)
    assert parsed["ok"] is True
    assert parsed["year"] == "2025"
    s = parsed["summary"]
    assert s["revenue"] == 1200837.62
    assert s["profit_total"] == 205384.34
    assert s["adjustment_add"] == 4.90
    assert s["adjusted_income"] == 205389.24
    assert s["loss_used"] == 205389.24
    assert s["taxable_income"] == 0.0
    assert s["tax_payable"] == 0.0
    assert s["small_low_profit"] is True
    assert s["employees"] == 10
    assert s["total_assets_wan"] == 715.34
    assert s["carryforward_total"] == 379574.78
    assert s["filing_date"] == "2026-05-29"
    carry = {row["year"]: row for row in parsed["losses"] if row["carried_forward"] > 0}
    assert set(carry) == {"2023", "2024"}
    assert carry["2023"]["loss_original"] == 51253.15
    assert carry["2023"]["used_this_year"] == 27831.74
    assert carry["2023"]["carried_forward"] == 23421.41
    assert carry["2024"]["carried_forward"] == 356153.37


def test_import_archives_pdf_and_creates_loss_rows(monkeypatch, tmp_path):
    monkeypatch.setattr(annual_return, "parse_annual_return_pdf", _fake_parse)
    data = b"%PDF-fake-2025-return"
    result = annual_return.import_annual_return_pdf(data, "2025年度企业所得税年度申报表.pdf", backup=False)
    assert result["ok"] is True and result["year"] == "2025"
    assert len(table("annual_return_archives").read()) == 1
    row = annual_return.get_annual_return("2025")
    assert row["file_hash"] == hashlib.sha256(data).hexdigest()
    assert row["summary_json"]["profit_total"] == 205384.34
    assert row["summary_json"]["carryforward_total"] == 379574.78
    saved = annual_return.annual_return_path(row)
    assert saved.exists() and saved.read_bytes() == data
    assert str(saved).startswith(str(tmp_path)) is False  # 默认公司测试数据目录
    losses = {r["year"]: r for r in table("loss_carryforwards").read()}
    assert set(losses) == {"2023", "2024"}
    assert losses["2023"]["loss_amount"] == 51253.15
    assert losses["2023"]["used_amount"] == 27831.74
    assert losses["2023"]["remaining"] == 23421.41
    assert losses["2023"]["expire_year"] == "2028"
    assert losses["2024"]["remaining"] == 356153.37
    assert losses["2024"]["expire_year"] == "2029"

    # 重复上传同一文件：不重复归档、不重复加亏损
    again = annual_return.import_annual_return_pdf(data, "2025年度企业所得税年度申报表.pdf", backup=False)
    assert again["ok"] is True
    assert len(table("annual_return_archives").read()) == 1
    assert len(table("loss_carryforwards").read()) == 2
    assert annual_return.get_annual_return("2025")["id"] == row["id"]


def test_import_2026_return_updates_loss_used_and_forward(monkeypatch):
    monkeypatch.setattr(annual_return, "parse_annual_return_pdf", _fake_parse)
    annual_return.import_annual_return_pdf(b"2025-data", "2025.pdf", backup=False)
    old_ids = {r["year"]: r["id"] for r in table("loss_carryforwards").read()}

    # 2026 年申报表：2023 年亏损已全部弥补，2024 年弥补 54,415.21、结转 301,738.16
    text_2026 = SAMPLE_2025.replace("2025-01-01 至 2025-12-31", "2026-01-01 至 2026-12-31")
    text_2026 = text_2026.replace("11 本年度 2025 205,389.24", "11 本年度 2026 77,836.62")
    text_2026 = text_2026.replace(
        "9 前二年度 2023 -51,253.15 0.00 0.00 0.00 0.00 一般企业 -51,253.15 -51,253.15 27,831.74 0.00 23,421.41",
        "9 前三年度 2023 -51,253.15 0.00 0.00 0.00 0.00 一般企业 -51,253.15 -51,253.15 23,421.41 0.00 0.00",
    )
    text_2026 = text_2026.replace(
        "10 前一年度 2024 -356,153.37 0.00 0.00 0.00 0.00 一般企业 -356,153.37 -356,153.37 0.00 0.00 356,153.37",
        "10 前二年度 2024 -356,153.37 0.00 0.00 0.00 0.00 一般企业 -356,153.37 -356,153.37 54,415.21 0.00 301,738.16",
    )
    text_2026 = text_2026.replace("可结转以后年度弥补的亏损额合计 379,574.78", "可结转以后年度弥补的亏损额合计 301,738.16")
    monkeypatch.setattr(annual_return, "parse_annual_return_pdf", lambda data, filename="": annual_return.parse_annual_return_text(text_2026))
    result = annual_return.import_annual_return_pdf(b"2026-data", "2026.pdf", backup=False)
    assert result["ok"] is True and result["year"] == "2026"
    losses = {r["year"]: r for r in table("loss_carryforwards").read()}
    assert losses["2023"]["used_amount"] == 51253.15
    assert losses["2023"]["remaining"] == 0
    assert losses["2024"]["used_amount"] == 54415.21
    assert losses["2024"]["remaining"] == 301738.16
    assert old_ids["2024"] == losses["2024"]["id"]  # 更新，不新增重复
    assert len(table("annual_return_archives").read()) == 2


def test_bad_pdf_or_scanned_text_reports_error():
    result = annual_return.parse_annual_return_text("")
    assert result["ok"] is False and "未提取到文字" in result["errors"][0]
    result2 = annual_return.parse_annual_return_text("not a tax return")
    assert result2["ok"] is False
    bad = annual_return.import_annual_return_pdf(b"not a pdf", "bad.pdf", backup=False)
    assert bad["ok"] is False
    assert table("annual_return_archives").count() == 0
