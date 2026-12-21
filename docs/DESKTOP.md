# 桌面版（双击运行）

目标：让不懂命令行的用户双击即可使用，不需要安装 Python、不需要运行 `streamlit run`。

## 产物

默认只构建 **macOS arm64（M1 及以后）**：

- macOS arm64：`税小智.app`（压缩为 `税小智-macos.zip`）

Windows 等其他平台**默认不构建**；需要时手动触发 `Build desktop installers` 工作流并勾选 `build_windows`，或本地按 `packaging/README.md` 构建。

## 首次打开

- macOS 未签名版本会被 Gatekeeper 提示：右键 →「打开」；正式分发建议 Apple Developer 签名 + 公证。
- Windows 未签名版本 SmartScreen 可能提示：更多信息 → 仍要运行；正式分发建议代码签名证书。

## 数据位置

- macOS：`~/Library/Application Support/税小智`
- Windows：`%APPDATA%\税小智`
- 不写入安装包，升级/重装不会覆盖账套。

## 打包

见 [packaging/README.md](../packaging/README.md)。

GitHub Actions 提供 `Build desktop installers` 工作流：

- tag 推送 / 手动触发默认只产出 macOS arm64 工件；
- 只有手动触发并勾选 `build_windows` 才构建 Windows；
- 服务器只部署网站页面，不再上传 `.app`、`.exe`、源码包、tar.gz 等程序包。

## 已构建产物

- macOS arm64：`dist_desktop/税小智.app` / `税小智-macos.zip`（约 101 MB）
- Windows（按需）：手动触发 `Build desktop installers` 并勾选 `build_windows` 才产出 `税小智-windows.zip`

> 未签名版本首次打开可能被系统拦截；这是代码签名/公证问题，不是应用本身故障。
