# v1.68.9 明确：发票 OCR 使用全局 DeepSeek API Key

发布日期：2026-12-26

## 结论

当前代码只有一个 DeepSeek API Key：

```text
设置 → API 与模型 → DeepSeek API Key
```

它同时用于：

- AI 助手
- 发票归集 → 发票 OCR（DeepSeek OCR）
- 政策联网核验（Search / Fetch）

**发票 OCR 页没有独立的 Key 输入框，也没有单独保存 OCR Key。** 之前 OCR 页只显示“未配置 DeepSeek API Key，请先到设置填写”的警告，容易让人误以为要在 OCR 页再填一次。

## 本次优化

### 发票 OCR 页

新增明确的全局 Key 状态：

- 说明“OCR 使用设置→API与模型里的全局 DeepSeek API Key，本页没有单独的 OCR Key，也不需要重复填写”；
- 已配置时：
  - 显示 `✅ 已配置（sk-****）`（只显示脱敏，不显示明文）；
  - 提供「🔑 查看/修改全局 Key」按钮，跳到设置页；
- 未配置时：
  - 明确提示去设置填写一次；
  - 按钮「⚙️ 去设置填写全局 Key」；
  - 不会在 OCR 页提供第二套 Key 输入。

### 设置页

API Key 下方新增说明：

> 这是全局 DeepSeek API Key：AI 助手、发票 OCR、政策联网核验共用同一个；发票归集 → 发票 OCR 等页面不需要、也没有单独的 Key 输入框。修改这里即可全局生效。

## 验证

- 全量测试 **969** 项通过；
- 新增 UI 测试：
  - 未配置：OCR 页显示全局 Key 说明，不存在 OCR 独立 Key 输入；
  - 已配置：显示脱敏 Key 和「查看/修改全局 Key」，不显示明文；
  - 从 OCR 页可跳转设置查看全局 Key。

## 分发

- 在线演示更新 v1.68.9；
- 本地构建 macOS arm64（Apple 芯片）v1.68.9；
- 不上传可执行程序到 GitHub/服务器，不创建 tag/Release。
