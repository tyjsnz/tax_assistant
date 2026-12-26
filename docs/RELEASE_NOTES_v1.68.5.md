# v1.68.5 修复：真实税务 OFD 发票解析失败

发布日期：2026-12-26

## 问题

真实税务 OFD 扫描后提示：

```text
OFD 内未找到含发票号码/价税合计的 XML。
```

不是不支持 OFD，而是旧解析只识别“XML 标签直接等于字段名”的 OFD（旧式 OriginalInvoice.xml）。你这些 OFD 是税务/数电 OFD（Suwell 生成），字段存在：

1. `OFD.xml` 的键值属性：

```xml
<ofd:CustomData Name="发票号码">26532000000538870411</ofd:CustomData>
<ofd:CustomData Name="合计金额">144.28</ofd:CustomData>
<ofd:CustomData Name="合计税额">***</ofd:CustomData>
<ofd:CustomData Name="开票日期">2026年04月07日</ofd:CustomData>
...
```

2. `Doc_0/Tags/CustomTag.xml` 的语义标签 + 页面 `TextObject` 引用：

```xml
<ofd:InvoiceNo><ofd:ObjectRef>6922</ofd:ObjectRef></ofd:InvoiceNo>
<ofd:SellerName>...6927...</ofd:SellerName>
<ofd:TaxInclusiveTotalAmount>...6934/6935...</ofd:TaxInclusiveTotalAmount>
```

旧解析把每个 XML 标签名当字段名，既不认 `CustomData Name="发票号码"`，也不认 CustomTag 到页面对象的引用，所以找不到字段。

## 修复内容

- `OFD.xml` 的 `CustomData Name` 键值支持；
- `CustomTag.xml` 语义标签 → 页面 `TextObject` 反查：
  - 发票号码、开票日期；
  - 销售方/购买方名称与税号；
  - 不含税金额、税额、价税合计；
- 免税/不征税发票的税额 `***` 按 0 处理，价税合计取 `TaxInclusiveTotalAmount`；
- 支持负数红冲发票（如 -751.69 / -7.52 / -759.21）；
- 发票类型从页面文本“电子发票（普通发票）”识别为普票；
- 旧式 `OriginalInvoice.xml` OFD 保持兼容；
- XML / PDF 解析路径不受影响。

## 用你本地 8 张真实 OFD 验证

| 项目 | 结果 |
|---|---|
| 解析成功 | 8 / 8 |
| 导入成功 | 8 / 8，错误 0 |
| 税额 `***`（免税/不征税） | 4 张，按税额 0 处理 |
| 负数红冲发票 | 1 张，金额 -759.21 正确保留 |
| 发票号码/日期/购销方/金额 | 全部识别 |

注意：你说的 `.../云睿/dzfp` 目录里目前实际是 8 个 XML；8 个 OFD 在同级目录 `dzfp_禄劝云睿网络科技开发有限公司/`。扫描 OFD 时请选这个目录（或包含它的上级目录），不要把 XML 和 OFD 同时重复导入；同一发票号码+日期会按重复跳过。

## 验证

- 全量测试 **959** 项通过；
- 新增 OFD 测试：CustomData/CustomTag、价税合计、免税 ***、负数红冲、旧式 OriginalInvoice.xml 兼容。

## 分发

- 在线演示更新 v1.68.5；
- 本地构建 macOS arm64（Apple 芯片）v1.68.5；
- 不上传可执行程序到 GitHub/服务器，不创建 tag/Release。
