# AI Cleaner 官方社区插件市场

[English](README.md)

[AI Cleaner](https://github.com/qiyuanjuzheng/ai-cleaner) 官方 **Client Pack v1** 社区插件仓库。

AI Cleaner 桌面端的「客户端插件 → 社区市场」读取本仓库的 [`registry.json`](registry.json)。安装及每次加载插件时，AI Cleaner 都会逐文件校验 SHA-256 摘要。

## 收录插件

| 插件 ID | 类型 | 平台 | 说明 |
| --- | --- | --- | --- |
| [`cline`](plugins/cline/) | `client` | macOS · Windows · Linux | Cline VS Code 扩展的任务历史、缓存与 `/tmp` 归属特征 |
| [`roo-code`](plugins/roo-code/) | `client` | macOS · Windows · Linux | Roo Code VS Code 扩展的任务历史、缓存与 `/tmp` 归属特征 |
| [`workdaddy`](plugins/workdaddy/) | `client` | macOS · Windows · Linux | WorkDaddy 桌面助手的运行日志、更新缓存、卸载规则与 `/tmp` 归属特征 |
| [`copilot-vscode`](plugins/copilot-vscode/) | `extension` → `copilot` | macOS · Windows · Linux | 为 GitHub Copilot 补充 VS Code Copilot Chat 的调试日志与命令缓存规则 |
| [`5ire`](plugins/5ire/) | `client` | macOS | 5ire 桌面助手的诊断日志 |
| [`atomcode`](plugins/atomcode/) | `client` | macOS | AtomCode 命令行工具的诊断日志 |
| [`boltai`](plugins/boltai/) | `client` | macOS | BoltAI 的 macOS 窗口恢复状态 |
| [`chatglm`](plugins/chatglm/) | `extension` → `zcode` | macOS | 为内置的 ZCode / 智谱清言补充桌面客户端诊断日志规则 |
| [`chatwise`](plugins/chatwise/) | `client` | macOS | ChatWise 官方文档列出的应用缓存 |
| [`deutschlandgpt`](plugins/deutschlandgpt/) | `client` | macOS | DeutschlandGPT 桌面客户端（Tauri 2）的 WKWebView 网络缓存与 react-query 持久缓存 |
| [`alma`](plugins/alma/) | `client` | macOS | Alma 桌面客户端（原生 UI + 内置 alma-server）的应用日志、画廊缓存与自更新下载缓存 |
| [`cc-switch`](plugins/cc-switch/) | `client` | macOS | CC Switch 桌面客户端（Tauri 2）的 WKWebView 网络缓存、应用运行日志与卸载（不触碰其托管的第三方配置） |
| [`opencat`](plugins/opencat/) | `client` | macOS | OpenCat 桌面 AI 聊天客户端（原生）的 URL 网络缓存、Crashlytics 与 StoreKit/RevenueCat 元数据缓存、新手引导 tips 存储与卸载（会话主库与 iCloud 数据受保护） |
| [`cmd`](plugins/cmd/) | `client` | macOS | cmd（getcmd.dev，Xcode 内 AI 编程助手）的 URL 网络缓存与应用日志、Bugsnag 诊断存储与卸载（会话历史数据库与登录态受保护） |
| [`orca`](plugins/orca/) | `client` | macOS | Orca（stablyai 桌面 agent 平台，Electron）的渲染/着色器缓存、应用日志与崩溃转储、Squirrel 自更新缓存与卸载（agent 会话历史、ai-vault 与 bot 数据受保护） |
| [`devin-cli`](plugins/devin-cli/) | `client` | macOS | Devin CLI（Cognition 官方终端编码代理，Rust 实现）的会话运行日志、辅助工具缓存与遥测状态及卸载（用户 config.json、sessions.db 会话历史与 MCP OAuth 凭据受保护） |
| [`devin-desktop`](plugins/devin-desktop/) | `client` | macOS | Devin Desktop（Cognition 出品的 Agentic IDE，Windsurf/Code OSS 外壳）的 V8 与 Chromium 缓存、扩展扫描缓存、会话日志与崩溃转储、URLSession 缓存与 Squirrel 更新器状态及卸载（工作区设置、扩展、聊天历史与登录态受保护；共享的 `~/.codeium/windsurf` 不触碰） |
| [`amazon-quick`](plugins/amazon-quick/) | `client` | macOS | Amazon Quick（AWS 出品的 Agentic AI 工作区桌面助手，Electron）的 Chromium HTTP/编译/GPU/着色器缓存与 blob 分片存储及卸载（登录态、网页会话数据与 Quick 代理 OAuth/线程会话受保护；旧版 Amazon Q CLI 残留明确排除） |

图标来源及署名见 [SOURCES.md](SOURCES.md)。

## 提交插件

1. 阅读 [AI Cleaner Client Pack 编写指南](https://github.com/qiyuanjuzheng/ai-cleaner/blob/main/community-plugins/README.md)。
2. 在 `plugins/<plugin-id>/` 下创建 `manifest.json`，并按指南选配 `i18n/en.json`、`i18n/zh-CN.json` 和 PNG 图标。
3. 使用 Python 3 和 `jsonschema==4.23.0` 在本地校验插件。
   ```bash
   python3 scripts/validate-client-pack.py plugins/<plugin-id>
   ```
4. 提交 Pull Request 到 `main`。CI 会校验全部插件。合并后，GitHub Actions 重新计算 SHA-256 摘要并提交更新后的 `registry.json`。

插件只打包对应产品允许再分发的官方 Logo，并在 [SOURCES.md](SOURCES.md) 中记录来源。没有可授权使用的官方 Logo 时，省略图标文件，由 AI Cleaner 显示通用插件图标。

## 安全约束

- 插件使用声明式 JSON，可附带翻译和 PNG 图标。插件目录只允许包含编写指南列出的文件。
- 通过官方仓库发布且通过 SHA-256 校验的插件拥有 `officialRegistry` 信任级别。
- AI Cleaner 在运行时执行 `SafetyGuard` 检查。清理时，文件移入废纸篓或回收站。

## 许可证

[GNU Affero 通用公共许可证 v3.0](LICENSE)
