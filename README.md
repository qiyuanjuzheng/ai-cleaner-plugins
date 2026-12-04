# AI Cleaner Community Plugins / AI Cleaner 官方社区插件市场

Official community **Client Pack v1** registry for [AI Cleaner](https://github.com/qiyuanjuzheng/ai-cleaner).

AI Cleaner 桌面端的「**客户端插件 → 社区市场**」直接读取本仓库根目录的 [`registry.json`](registry.json)，并在安装时逐文件校验 SHA-256 摘要，在每次加载时防篡改复验。

## 收录插件 / Published Client Packs

| Plugin ID | Kind | Platforms | Description |
| --- | --- | --- | --- |
| [`cline`](plugins/cline/) | `client` | macOS · Windows · Linux | Cline (VS Code AI Coding Agent) task history, cache & `/tmp` signatures |
| [`roo-code`](plugins/roo-code/) | `client` | macOS · Windows · Linux | Roo Code (VS Code AI Coding Agent) task history, cache & `/tmp` signatures |
| [`workdaddy`](plugins/workdaddy/) | `client` | macOS · Windows · Linux | WorkDaddy desktop assistant logs, updater cache, uninstall & `/tmp` signatures |
| [`copilot-vscode`](plugins/copilot-vscode/) | `extension` → `copilot` | macOS · Windows · Linux | Extra VS Code GitHub Copilot Chat debug logs & command cache |
| [`5ire`](plugins/5ire/) | `client` | macOS | 5ire desktop assistant diagnostic logs |
| [`atomcode`](plugins/atomcode/) | `client` | macOS | AtomCode CLI diagnostic logs |
| [`boltai`](plugins/boltai/) | `client` | macOS | BoltAI macOS window restoration state |
| [`chatglm`](plugins/chatglm/) | `client` | macOS | 智谱清言 (ChatGLM) desktop app diagnostic logs |
| [`chatwise`](plugins/chatwise/) | `client` | macOS | ChatWise documented app cache |

## 如何提交新插件 / Submitting a Plugin

1. 阅读完整编写指南：[AI Cleaner Client Pack Authoring Guide](https://github.com/qiyuanjuzheng/ai-cleaner/blob/main/community-plugins/README.md)。
2. 在 `plugins/<plugin-id>/` 下创建 `manifest.json`（及可选 `i18n/en.json`、`i18n/zh-CN.json`、`logo*.png`）。
3. 本地运行校验脚本（需 Python 3 + `jsonschema==4.23.0`）：
   ```bash
   python3 scripts/validate-client-pack.py plugins/<plugin-id>
   ```
4. 提交 Pull Request 到 `main`（**无需手动编辑 `registry.json`**）。CI 会自动校验所有插件；PR 合入 `main` 后，GitHub Actions 会自动重新计算 SHA-256 摘要并提交发布最新的 `registry.json`。

## 安全不变量 / Security Invariants

- 所有插件均为**纯声明式 JSON**，禁止任何可执行代码、脚本、符号链接或非白名单文件。
- 仅合入本官方仓库并通过 SHA-256 完整性校验的插件处于 `officialRegistry` 信任级别。
- 所有扫描与文件清理规则在客户端运行时仍受 `SafetyGuard` 纵深防护与「仅移入废纸篓 / 回收站（Trash-only）」约束。

## License

MIT
