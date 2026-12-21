# AI Cleaner Community Plugins

[简体中文](README.zh-CN.md)

Official community **Client Pack v1** registry for [AI Cleaner](https://github.com/qiyuanjuzheng/ai-cleaner).

The community marketplace in the desktop app reads [`registry.json`](registry.json) from this repository. AI Cleaner checks each file's SHA-256 digest during installation and again whenever the plugin loads.

## Published Client Packs

| Plugin ID | Kind | Platforms | Description |
| --- | --- | --- | --- |
| [`cline`](plugins/cline/) | `client` | macOS · Windows · Linux | Cline (VS Code AI Coding Agent) task history, cache & `/tmp` signatures |
| [`roo-code`](plugins/roo-code/) | `client` | macOS · Windows · Linux | Roo Code (VS Code AI Coding Agent) task history, cache & `/tmp` signatures |
| [`workdaddy`](plugins/workdaddy/) | `client` | macOS · Windows · Linux | WorkDaddy desktop assistant logs, updater cache, uninstall & `/tmp` signatures |
| [`copilot-vscode`](plugins/copilot-vscode/) | `extension` → `copilot` | macOS · Windows · Linux | Extra VS Code GitHub Copilot Chat debug logs & command cache |
| [`5ire`](plugins/5ire/) | `client` | macOS | 5ire desktop assistant diagnostic logs |
| [`atomcode`](plugins/atomcode/) | `client` | macOS | AtomCode CLI diagnostic logs |
| [`boltai`](plugins/boltai/) | `client` | macOS | BoltAI macOS window restoration state |
| [`chatglm`](plugins/chatglm/) | `extension` → `zcode` | macOS | Additional ChatGLM desktop diagnostic logs for the built-in ZCode / ChatGLM client |
| [`chatwise`](plugins/chatwise/) | `client` | macOS | ChatWise documented app cache |
| [`deutschlandgpt`](plugins/deutschlandgpt/) | `client` | macOS | DeutschlandGPT desktop client (Tauri 2) WKWebView network caches, react-query persistence cache & uninstall |
| [`alma`](plugins/alma/) | `client` | macOS | Alma desktop client (native UI + built-in alma-server) app logs, gallery cache, self-update download cache & uninstall |
| [`cc-switch`](plugins/cc-switch/) | `client` | macOS | CC Switch desktop client (Tauri 2) WKWebView network caches, app run logs & uninstall (leaves the third-party configs it manages untouched) |
| [`opencat`](plugins/opencat/) | `client` | macOS | OpenCat desktop AI chat client (native) URLSession network caches, Crashlytics & StoreKit/RevenueCat metadata caches, TipKit onboarding store & uninstall (conversation store and iCloud data protected) |
| [`cmd`](plugins/cmd/) | `client` | macOS | cmd (AI assistant for development in Xcode, getcmd.dev) URLSession network caches & app logs, Bugsnag diagnostics storage & uninstall (chat history database and login state protected) |
| [`orca`](plugins/orca/) | `client` | macOS | Orca (stablyai desktop agent platform, Electron) rendering/shader caches, app logs & crash dumps, Squirrel self-update download cache & uninstall (agent session history, ai-vault and bot data protected) |
| [`devin-cli`](plugins/devin-cli/) | `client` | macOS | Devin CLI (Cognition terminal coding agent, Rust) per-run session logs, helper-tool cache & telemetry state, uninstall (user config.json, sessions.db session history and MCP OAuth credentials protected) |
| [`devin-desktop`](plugins/devin-desktop/) | `client` | macOS | Devin Desktop (Cognition Agentic IDE, Windsurf/Code OSS shell) V8 & Chromium caches, extension scan caches, session logs & crash dumps, URLSession cache & Squirrel updater state, uninstall (workspace settings, extensions, chat history and login state protected; shared `~/.codeium/windsurf` untouched) |
| [`amazon-quick`](plugins/amazon-quick/) | `client` | macOS | Amazon Quick (AWS Agentic AI workspace desktop assistant, Electron) Chromium HTTP/compile/GPU/shader caches & blob storage, uninstall (login state, web session data and the Quick agent's OAuth/thread sessions protected; legacy Amazon Q CLI residue explicitly excluded) |

See [Plugin logo sources](SOURCES.md) for attribution.

## Submitting a Plugin

1. Read the [AI Cleaner Client Pack Authoring Guide](https://github.com/qiyuanjuzheng/ai-cleaner/blob/main/community-plugins/README.md).
2. Add `manifest.json` under `plugins/<plugin-id>/`. You can also add translations in `i18n/en.json` and `i18n/zh-CN.json`, and PNG logos as described in the authoring guide.
3. Validate the pack locally with Python 3 and `jsonschema==4.23.0`.
   ```bash
   python3 scripts/validate-client-pack.py plugins/<plugin-id>
   ```
4. Open a pull request against `main`. CI validates all packs. After merge, GitHub Actions recalculates the SHA-256 digests and commits the updated `registry.json`.

Bundle only the corresponding product’s official logo when redistribution is permitted, and document its source in [SOURCES.md](SOURCES.md). If no authorized official logo is available, omit the logo files so AI Cleaner uses its generic plugin icon.

## Upstream Contract

`protocol/*.schema.json`, `scripts/validate-client-pack.py`, `clients/_order.json` and `clients/_templates.json` are byte-for-byte copies of `qiyuanjuzheng/ai-cleaner@main`, the contract the released app enforces. The `drift-check` job compares them on every pack PR, weekly, and on demand. Refresh them after the main repository changes the contract:

```bash
python3 scripts/sync-upstream.py           # copy from ai-cleaner@main
python3 scripts/sync-upstream.py --check   # exit 1 if any copy differs
```

## Security

- Packs use declarative JSON with optional translations and PNG assets. Bundles may contain only the files listed in the authoring guide.
- Packs published from this official repository receive the `officialRegistry` trust level after SHA-256 verification.
- AI Cleaner enforces `SafetyGuard` at runtime. File cleanup moves items to the Trash or Recycle Bin.

## License

[GNU Affero General Public License v3.0](LICENSE)
