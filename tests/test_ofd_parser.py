"""OFD 解析：税务 OFD 的 CustomData / CustomTag 语义标签（v1.68.5）。"""

from __future__ import annotations

import io
import zipfile

from ingest import invoice_parser

OFD_NS = "http://www.ofdspec.org/2016"


def _tax_ofd_bytes(*, invoice_no="26532000000538870411", date="2026年04月07日", amount="144.28", tax="***") -> bytes:
    """构造与真实税务 OFD 相同结构的合成文件（字段在 CustomData + CustomTag 中）。"""
    ofd_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<ofd:OFD xmlns:ofd="{OFD_NS}" DocType="OFD" Version="1.0"><ofd:DocBody><ofd:DocInfo>
<ofd:DocID>test-doc</ofd:DocID><ofd:Author>China Tax</ofd:Author><ofd:Creator>Suwell</ofd:Creator>
<ofd:CustomDatas>
<ofd:CustomData Name="发票号码">{invoice_no}</ofd:CustomData>
<ofd:CustomData Name="销售方纳税人识别号">91530128059467473X</ofd:CustomData>
<ofd:CustomData Name="合计金额">{amount}</ofd:CustomData>
<ofd:CustomData Name="购买方纳税人识别号">91440300792584584M</ofd:CustomData>
<ofd:CustomData Name="合计税额">{tax}</ofd:CustomData>
<ofd:CustomData Name="开票日期">{date}</ofd:CustomData>
</ofd:CustomDatas></ofd:DocInfo><ofd:DocRoot>Doc_0/Document.xml</ofd:DocRoot></ofd:DocBody></ofd:OFD>'''
    try:
        inclusive = f"{float(amount) + float(tax):.2f}"
    except ValueError:
        inclusive = amount
    page_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<ofd:Page xmlns:ofd="{OFD_NS}"><ofd:Content><ofd:Layer ID="1">
<ofd:TextObject ID="6922"><ofd:TextCode>{invoice_no}</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6923"><ofd:TextCode>{date}</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6924"><ofd:TextCode>财付通支付科技有限公司</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6926"><ofd:TextCode>91440300792584584M</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6927"><ofd:TextCode>某科技有限公司</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6928"><ofd:TextCode>91530128059467473X</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6929"><ofd:TextCode>¥</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6930"><ofd:TextCode>{amount}</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6931"><ofd:TextCode>{tax}</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6934"><ofd:TextCode>¥</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6935"><ofd:TextCode>{inclusive}</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6938"><ofd:TextCode>*现代服务**现代服务*外</ofd:TextCode></ofd:TextObject>
<ofd:TextObject ID="6939"><ofd:TextCode>包服务费</ofd:TextCode></ofd:TextObject>
</ofd:Layer></ofd:Content></ofd:Page>'''
    custom_tag = f'''<?xml version="1.0" encoding="UTF-8"?>
<ofd:root xmlns:ofd="{OFD_NS}" version="1.0">
<ofd:InvoiceNo><ofd:ObjectRef PageRef="61">6922</ofd:ObjectRef></ofd:InvoiceNo>
<ofd:IssueDate><ofd:ObjectRef PageRef="61">6923</ofd:ObjectRef></ofd:IssueDate>
<ofd:Buyer><ofd:BuyerName><ofd:ObjectRef PageRef="61">6924</ofd:ObjectRef></ofd:BuyerName><ofd:BuyerTaxID><ofd:ObjectRef PageRef="61">6926</ofd:ObjectRef></ofd:BuyerTaxID></ofd:Buyer>
<ofd:Seller><ofd:SellerName><ofd:ObjectRef PageRef="61">6927</ofd:ObjectRef></ofd:SellerName><ofd:SellerTaxID><ofd:ObjectRef PageRef="61">6928</ofd:ObjectRef></ofd:SellerTaxID></ofd:Seller>
<ofd:TaxExclusiveTotalAmount><ofd:ObjectRef PageRef="61">6929</ofd:ObjectRef><ofd:ObjectRef PageRef="61">6930</ofd:ObjectRef></ofd:TaxExclusiveTotalAmount>
<ofd:TaxTotalAmount><ofd:ObjectRef PageRef="61">6931</ofd:ObjectRef></ofd:TaxTotalAmount>
<ofd:TaxInclusiveTotalAmount><ofd:ObjectRef PageRef="61">6934</ofd:ObjectRef><ofd:ObjectRef PageRef="61">6935</ofd:ObjectRef></ofd:TaxInclusiveTotalAmount>
<ofd:Item><ofd:ObjectRef PageRef="61">6938</ofd:ObjectRef><ofd:ObjectRef PageRef="61">6939</ofd:ObjectRef></ofd:Item>
</ofd:root>'''
    tpl_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<ofd:Template xmlns:ofd="{OFD_NS}"><ofd:Content><ofd:Layer><ofd:TextObject><ofd:TextCode>电子发票（普通发票）</ofd:TextCode></ofd:TextObject></ofd:Layer></ofd:Content></ofd:Template>'''
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("OFD.xml", ofd_xml)
        z.writestr("Doc_0/Document.xml", f'<ofd:Document xmlns:ofd="{OFD_NS}"/>')
        z.writestr("Doc_0/Pages/Page_0/Content.xml", page_xml)
        z.writestr("Doc_0/Tags/CustomTag.xml", custom_tag)
        z.writestr("Doc_0/Templates/Tpl_0/Content.xml", tpl_xml)
    return buf.getvalue()


def test_tax_ofd_customdata_and_customtag_fields():
    result = invoice_parser.parse_ofd_invoice(_tax_ofd_bytes())
    assert result["ok"] is True
    inv = result["invoice"]
    assert inv["invoice_no"] == "26532000000538870411"
    assert inv["invoice_date"] == "2026-04-07"
    assert inv["invoice_type"] == "普票"
    assert inv["seller"] == "某科技有限公司"
    assert inv["buyer"] == "财付通支付科技有限公司"
    assert inv["total_inclusive"] == 144.28
    assert inv["amount_exclusive"] == 144.28
    assert inv["tax_amount"] == 0.0
    assert inv["direction"] == "销项"
    assert inv["item_name"] == "*现代服务**现代服务*外包服务费"
    assert "***" in inv["note"]
    assert result["errors"] == []


def test_tax_ofd_with_tax_amount_and_negative_red_invoice():
    normal = invoice_parser.parse_ofd_invoice(_tax_ofd_bytes(amount="751.69", tax="7.52"))["invoice"]
    assert normal["amount_exclusive"] == 751.69
    assert normal["tax_amount"] == 7.52
    assert normal["total_inclusive"] == 759.21
    red = invoice_parser.parse_ofd_invoice(_tax_ofd_bytes(invoice_no="26532000001907308741", amount="-751.69", tax="-7.52"))["invoice"]
    assert red["total_inclusive"] == -759.21
    assert red["tax_amount"] == -7.52


def test_duplicate_import_backfills_missing_item_name():
    from ledger.store import table

    old = invoice_parser.parse_ofd_invoice(_tax_ofd_bytes())["invoice"]
    old["item_name"] = ""
    saved = invoice_parser.save_invoices([old])
    assert len(saved["saved"]) == 1
    assert table("invoices").read()[0]["item_name"] == ""
    new = invoice_parser.parse_ofd_invoice(_tax_ofd_bytes())["invoice"]
    result = invoice_parser.save_invoices([new])
    assert result["saved"] == []
    assert any("补充" in item["reason"] for item in result["skipped"])
    assert table("invoices").read()[0]["item_name"] == "*现代服务**现代服务*外包服务费"
