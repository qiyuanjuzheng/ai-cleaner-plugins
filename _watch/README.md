# Rules Bot / 规则巡检机器人

定时巡检各 AI 客户端的发版情况与新出现的客户端，把需要更新规则的地方汇总到**一个常驻 Issue** 里。**只读、只出报告和 Issue，不会自动改规则、不会自动开 PR。**

- 运行时间：
  - 每天北京时间凌晨 01:17（UTC 17:17）巡检，见 [`.github/workflows/rules-bot.yml`](.github/workflows/rules-bot.yml)
  - 每周一北京时间凌晨 03:07（UTC 周日 19:07）额外跑一次 **LLM 主动发现**，结果写进 `_watch/llm-discovery.json`，紧接着的巡检会把它纳入
- 结果查看：
  - Issue：**主仓库 `ai-cleaner` 的 Issues** 里标题为 **「[rules-bot] AI Client Rule Changes — Pending Review」** 的那一个（常驻，没有待办时显示 Nothing pending，不会关闭）
  - Actions → Rules bot → 最新运行 → 页面底部的 **Summary**（当天的原始报告，含本轮自动出队的项）
- 巡检数据：[`_watch/`](.) 目录（基线、待办队列由机器人自动提交；信号、报告和出队记录只作为 artifact 保留 30 天）

## 巡检什么

| 信号来源 | 监视对象 | 判断依据 |
| --- | --- | --- |
| npm registry | 内置客户端和已发布 community pack 声明的 npm 包 | 版本号变化；包被弃用（`deprecated`） |
| Homebrew API | 内置客户端和已发布 community pack 声明的 formula / cask | 版本号变化；包不存在或 formula/cask 类型标错 |
| PyPI | pipx / uv 安装的包 | 版本号变化 |
| GitHub Releases | 上述包对应的上游仓库 | 最新 release notes（作为版本更新的上下文，不单独触发） |
| npm 搜索 + GitHub 搜索 | 高下载量的 npm 包、近 14 天新建且有一定 star 的仓库 | 是否是未被支持的 AI 客户端 |
| Homebrew cask 目录 | 描述匹配「AI 聊天客户端 / 编程助手 / 本地模型运行器」的 macOS 桌面应用 | 是否是未被支持的 AI 客户端（桌面应用不发 npm 包，只有这里能发现） |
| **LLM 主动发现**（每周一 03:07） | 让 LLM 回忆最近 120 天新出现的 AI 客户端，特别要求覆盖非英语市场 | 每个 homepage 实际访问验证，打不开的丢弃；活下来的再走二次筛选 |

每轮 `collect` 从主仓库 `main` 的同一个提交读取内置客户端 manifest，再加上本仓库 `plugins/` 里已发布的 community pack，从 `uninstall.packages` 生成本轮监视列表。读取失败时，Actions 摘要会注明同步失败，本轮跳过采集并保留上次的基线和待办。可以手动刷新 [`_watch/sources.json`](sources.json) 中供查看的快照。

```bash
python3 scripts/rules_bot.py sources   # 重新生成 sources.json
```

## 判断规则

版本更新和新客户端候选交给 LLM 分类（prompt 见 [`_watch/prompts/`](prompts)）。LLM 每次都会拿到一份 `coveredClients`（当前已支持的全部客户端及其声明的包名），用来识别「其实已经覆盖」的候选。注册表返回的包缺失、类型错标和弃用信息直接生成待办，不经过 LLM。查询失败只在摘要中展示。Pi 的旧 npm 包继续保留在卸载规则里，指向已声明新包的既有弃用提示在摘要中单独标明。

| 判定 | 含义 | 落地方式 |
| --- | --- | --- |
| `none` | 版本号变了但路径没变，或候选不是终端用户客户端 | 不处理 |
| `covered` | 候选是已支持客户端的另一个包名 / cask token（`coveredBy` 指明是哪个） | 不处理，已排队的待办出队 |
| `extension` | 只需为已有客户端**追加**扫描路径 | 在本仓库提 `kind: "extension"` 插件；客户端本身是 community pack 时改该 pack |
| `core-change` | 需要**修改/删除**已有规则（路径改名、卸载残留、受保护路径、卸载声明的包名有误） | 内置客户端：去主仓库改 `clients/`，发版。community pack：在本仓库改 `plugins/<id>/manifest.json` |
| `new-plugin` | 候选是新 AI 客户端 | 在本仓库提 `kind: "client"` 插件 |

> **为什么针对内置客户端的 `core-change` 不能在本仓库解决**：extension pack 只能追加规则，不能改/删已有规则、不能带 `uninstall`、不能新增受保护路径。详见主仓库设计文档第 4.3 节。

## 首次运行

第一次运行只建立基线，不会把 24 个包全部报成「更新」。之后每天只有真正的版本变化才会触发 LLM 判定。新候选在首次发现后 14 天内持续出现在报告里，超过 14 天后不再打扰。

> cask 候选首次运行时会有一批（目前约 76 个，npm/GitHub 候选只有十几个），因为 Homebrew 目录是全量扫的、没有「最近新增」字段。LLM 一次批量判定后，之后只有新出现的才进报告。

## 判定记忆

LLM 判为 `none` 或 `covered` 的候选会记到 `_watch/baseline.json`（`discovered[key].verdict`），**之后不再送 LLM**。只有候选的 name / description / homepage 变了（比如一个库后来加了 CLI 变成客户端），才会重新判定。

判为 `new-plugin` / `core-change` / `extension` 的不记忆——它们进 `_watch/pending.json` → Issue，按下面的规则出队。

## 处理 Issue 里的待办

Issue 里的每一项都是一个 checkbox。**修好并合并就等于处理完，不需要回 Issue 勾选**：

| 区块 | 怎么处理 | 怎么出队 |
| --- | --- | --- |
| 需要在本仓库修改内置规则 | Issue 就开在 `ai-cleaner`，直接改 `clients/<id>/manifest.json`，走正常 PR 和发版 | 注册表类的项（包缺失 / 类型标错 / 已弃用）：发版到 `main` 后下一轮巡检自动移除。其余改完勾掉 |
| 在 `ai-cleaner-plugins` 修改 community pack | 改本仓库 `plugins/<id>/manifest.json`，走正常 PR | 注册表类的项：合并到 `main`、registry 发布后自动移除。其余改完勾掉 |
| 去 `ai-cleaner-plugins` 追加 extension pack | 到本仓库 `plugins/<id>/` 新建 `kind: "extension"` 的 pack | 改完勾掉 |
| 去 `ai-cleaner-plugins` 新建 client pack | 复制运行 artifacts 里的骨架到本仓库 `plugins/<id>/`，**核实并替换所有 TODO 路径**，跑校验 | 合并到 `main` 后自动移除 |

自动出队只在仓库能确定地给出答案时发生，全部是精确匹配，不做名字相似度判断：

- **新建 client pack**：待办的包名、cask token 或 id 与某个内置客户端或已发布 pack 声明的一致。`plugins/**` 合并到 `main` 后，[validate-and-publish](../.github/workflows/validate-and-publish.yml) 会在发布 registry 之后刷新一次队列，不用等第二天的巡检。
- **候选已有结论**：候选此前被 LLM 判为 `none` / `covered`（先排队、后被判掉的项）。
- **注册表异常**：下一轮巡检里该包状态恢复正常，或已不再被任何 pack 声明。查询失败（`unreachable`）不算恢复，待办保留。

**勾选只表示「确认不处理」**：

- 勾掉的 `new-plugin` 候选记进 `pending.json` 的 `dismissed`，之后不会再被提名。想恢复，把名字从该列表里删掉即可。
- 勾掉的注册表异常按包管理器、包名和异常证据记录，后续巡检发现不同的异常仍会生成待办。
- 待办不会因为放久了而消失，只会因为合并、有了结论或被勾选而出队。

> **骨架里的路径全是 TODO 占位**。LLM 不知道真实路径，`new-plugin` 的判定只是「这个候选看起来像个值得支持的客户端」，路径必须你从源码或文档里核实后填。

## 配置

在仓库 Settings → Secrets and variables → Actions 里设置：

| 名称 | 类型 | 说明 |
| --- | --- | --- |
| `LLM_API_KEY` | Secret | 单 provider 模式的 key。配了 `LLM_PROVIDERS` 后可不用 |
| `LLM_BASE_URL` | Variable | 单 provider 模式的 base URL，默认 `https://open.bigmodel.cn/api/paas/v4` |
| `LLM_MODEL` | Variable | 单 provider 模式的模型名 |
| `LLM_PROVIDERS` | Variable | **多 provider 故障转移**，见下。配了它就以它为准 |
| `LLM_KEY_PRIMARY` / `LLM_KEY_BACKUP` / `LLM_KEY_BACKUP2` | Secret | `LLM_PROVIDERS` 里 `keyEnv` 引用的密钥槽 |
| `MAIN_REPO_ISSUE_TOKEN` | Secret | 跨仓库开 Issue 用的 fine-grained PAT（Resource owner 选组织，仅 `ai-cleaner`，仅 Issues 读写）。不配则退回在本仓库开 Issue |

### LLM 故障转移 / LLM failover

额度用完或某个 provider 挂了，不该让整次巡检作废。在 Variables 里加 `LLM_PROVIDERS`：

```json
[
  { "name": "glm",    "baseUrl": "https://open.bigmodel.cn/api/paas/v4",                           "model": "glm-5.4",        "keyEnv": "LLM_KEY_PRIMARY" },
  { "name": "gemini", "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai",        "model": "gemini-2.5-flash", "keyEnv": "LLM_KEY_BACKUP", "maxTokens": 4096 },
  { "name": "ds",     "baseUrl": "https://api.deepseek.com/v1",                                    "model": "deepseek-chat",  "keyEnv": "LLM_KEY_BACKUP2" }
]
```

Gemini 走它官方的 OpenAI 兼容层（`/v1beta/openai`），`Authorization: Bearer <key>` 即可，不需要额外的 SDK。

可选字段 `maxTokens`：默认 8192，某些模型输出上限更低时按 provider 单独调小。

- 按顺序尝试；402（额度用完）、429（限流）、401/403、超时、5xx 都换下一个
- **有些服务用 400 表示密钥无效或额度用完**（Gemini 就是这样："Please pass a valid API key"）。这类 400 也会换下一家；只有真正「请求格式错误」的 400 才停
- `keyEnv` 指向的 secret 为空时该条自动跳过，不会报错——可以先提交列表再补密钥
- **同一轮里记住上次成功的那个**，后续批次直接用它，不再反复撞已失效的
- 全部失败才报错，错误信息列出每个 provider 的具体原因
- Summary 的「判定所用模型」一行显示这次实际用了谁

只配 `LLM_API_KEY` 也能跑，行为与以前一致。

接口协议是 OpenAI 兼容的 `/chat/completions`，所以几个月后换供应商只需要改 `LLM_BASE_URL` 和 `LLM_MODEL`，不用改代码。

> `MAIN_REPO_ISSUE_TOKEN` 到期后（创建时选的 90 天），bot 会在日志里报 401/403 并退回本仓库开 Issue。到 https://github.com/settings/personal-access-tokens 重新生成一个换上即可。

## 手动触发

Actions → Rules bot → Run workflow：

- `force_llm`：没有更新的时候也调一次 LLM，用来验证 key 和模型名是否正确。
- `run_llm_discovery`：顺带跑一次 LLM 主动发现。
- `retriage_pending`：用当前的 prompt 和已支持清单，把**已排队**的 `new-plugin` 候选重新判定一遍。判为 `covered`、或有把握（置信度不是 `low`）的 `none` 的出队并记入判定记忆；「无法确认」的 `none` 和当天巡检刚判过的项保持不动。日常巡检不会重发已排队的候选，所以规则或清单更新后想清理积压，用这个。排队项的候选信息可能已经不在当轮信号里，传给模型的比当初少，所以它只出队能确定的。

## 本地调试

```bash
python3 scripts/test_rules_bot.py          # 单元测试，不需要网络
GITHUB_TOKEN=$(gh auth token) \
  python3 scripts/rules_bot.py collect     # 真实采集，写 _watch/signals.json
LLM_API_KEY=xxx python3 scripts/rules_bot.py analyze
# 或测试多 provider：
LLM_PROVIDERS='[{"name":"a","baseUrl":"https://…","model":"m","keyEnv":"K1"},{"name":"b","baseUrl":"https://…","model":"m2","keyEnv":"K2"}]' K1=x K2=y \
  python3 scripts/rules_bot.py analyze
python3 scripts/rules_bot.py pending       # 把判定合并进 _watch/pending.json，并让已解决的待办出队
python3 scripts/rules_bot.py retriage      # 重新判定已排队的候选（调 LLM）
python3 scripts/rules_bot.py report        # 打印 Markdown 报告
python3 scripts/rules_bot.py open-issue    # 同步 Issue（会真的调 GitHub API）
```
