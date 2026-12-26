# WorkBuddy MCP

[![checks](https://github.com/Rick2857/codex-workbuddy-MCP/actions/workflows/checks.yml/badge.svg)](https://github.com/Rick2857/codex-workbuddy-MCP/actions/workflows/checks.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

[English guide](README.en.md) · [配置示例](examples/codex.example.toml) · [开发与验证](docs/verification.md) · [贡献指南](CONTRIBUTING.md) · [安全策略](SECURITY.md) · [更新日志](CHANGELOG.md)

用 Codex 等本地 MCP 客户端给 WorkBuddy 安排任务，在后续会话中查询排期、取回执行结果和核对模型参数。服务通过 stdio 通信，无需操作桌面或监听端口。任务由运行中的 WorkBuddy 执行，关闭 MCP 客户端不会撤销排期。

> **适用范围与免责声明**
> 本项目是非官方的第三方适配器，与 WorkBuddy、腾讯及其关联公司没有隶属、赞助或背书关系。它直接读写 Windows 上 WorkBuddy AI（已验证 5.12.5 与 5.13.4）的本地 SQLite 数据库，仅支持单个个人账号；桥接实际使用的表、列、类型或插入约束不兼容，或触发器、账号不匹配时会拒绝操作。版本号本身不再是门禁，详见下方「版本兼容策略」。启用任务可能消耗积分。使用前请自行核对 WorkBuddy 的产品协议与授权范围，账号、数据与费用风险由使用者承担。

## 快速开始

从 PyPI 安装：

```powershell
uvx codex-workbuddy-mcp                 # 直接启动 stdio 服务
uv tool install codex-workbuddy-mcp     # 安装 codex-workbuddy-mcp 与 codex-workbuddy-mcp-client
```

发布由 `.github/workflows/publish.yml` 在创建 GitHub Release 时自动构建并上传（PyPI trusted publishing，仓库不保存令牌）。也可以直接从源码使用：在仓库根目录用 PowerShell 和 uv 安装。以下命令只创建项目内的虚拟环境并运行隔离测试，不注册服务，不读取日常任务。

```powershell
uv sync --locked --python 3.10
uv run --locked python -X utf8 -m unittest -v
```

要查询本机数据，先启动并登录 WorkBuddy，再运行以下只读命令。

```powershell
uv run --locked codex-workbuddy-mcp-client models
uv run --locked codex-workbuddy-mcp-client list
```

也可以从仓库根目录运行 `uvx --from . codex-workbuddy-mcp` 启动 stdio 服务，等待 MCP 客户端连接。日常使用建议让客户端直接启动本项目的虚拟环境，避免启动时重新解析依赖。旧的命令名 `workbuddy-mcp` / `workbuddy-mcp-client` 仍作为兼容别名保留。

### 接入 Codex

已在使用 `workbuddy_local` 的机器无需改动。克隆、编辑和测试这个仓库都不会自动更新独立安装的服务。

新机器可按 [TOML 示例](examples/codex.example.toml)填写本地绝对路径，再把该段配置加到 Codex 用户配置中。示例使用独立的 `workbuddy_project` 名称，默认只读。需要管理任务时，在 `args` 的脚本路径后加上 `'--write'`，在新会话中检查工具列表。

**两个服务名仍指向同一 Windows 账号的任务库。** 在日常机器上做开发验证请用隔离测试。只给可信客户端开放写入权限。

## 工具与命令

| MCP 工具 | CLI 子命令 | 行为 |
| --- | --- | --- |
| `wb_models` | `models` | 查询可选模型、思考开关、推理强度、上下文档位和桥接默认值 |
| `wb_list` | `list` | 分页列出任务及读写模式；`include_deleted` / `include_drifted` 可显式列出已软删除或漂移的桥接任务 |
| `wb_get` | `get` | 查看提示词、工作目录与运行历史：正文/证据按预算分页截断，旧 run 用 `runs_cursor` 翻页，`include_deleted=true` 可读已软删除任务，runtime 含实际用量/积分（如可得） |
| `wb_doctor` | `doctor` | 自检版本、表结构、触发器、账号、模型清单、备份、任务数、漂移任务与本地预算；`--deep` 的 quick_check 失败会计入 `ok`，`--redact` 脱敏分享用字段 |
| `wb_wait` | `wait` | 只读等待：等待 `after_run_id` 之后的新 run 进入终止态，返回 run 概览（不含正文）；可选 `after_created_at_ms` 与 MCP 取消失效轮询 |
| `wb_create` | `create` | 创建暂停的任务；传 `task_id` 可幂等重试 |
| `wb_configure` | `configure` | 整体替换暂停任务的模型设置，保留排期和提示词 |
| `wb_update` | `update` | 修改暂停任务的标题、提示词或排期 |
| `wb_enable` | `enable` | 启用任务并计算下次执行时间；已 ACTIVE 也会复查权限、目录和模型设置 |
| `wb_run_once` | `run-once` | 让已启用任务立即执行一次，会消耗积分；返回触发前的 `baseline_run_id`、`previous_next_run_at` 与 `triggered_at_ms` |
| `wb_pause` | `pause` | 暂停后续排期 |
| `wb_delete` | `delete` | 软删除已暂停任务，保留历史与文件 |

前五项为只读工具（`wb_models`、`wb_list`、`wb_get`、`wb_doctor`、`wb_wait`），其余七项需要写入权限。命令行客户端会根据子命令启动对应模式的临时服务。原有 `python server.py [--write]` 与 `python client.py <子命令>` 入口仍可使用。

只读的 MCP 资源提供同样的数据：`workbuddy://tasks`、`workbuddy://tasks/{task_id}`、`workbuddy://tasks/{task_id}/runs/{run_id}`（JSON），另有 `workbuddy://tasks/deleted`、`workbuddy://tasks/drifted`、`workbuddy://tasks/all` 分别包含软删除、漂移或两者兼有的任务；任务集合可用 `workbuddy://tasks/pages/{cursor}`、`workbuddy://tasks/deleted/pages/{cursor}`、`workbuddy://tasks/drifted/pages/{cursor}`、`workbuddy://tasks/all/pages/{cursor}`（把上一页 `next_cursor` 填进路径）翻到下一页。还有两个资源模板 `workbuddy://tasks/{task_id}/runs/{run_id}/pages/{offset}`（按字符偏移翻页一条 run 的正文）与 `workbuddy://tasks/{task_id}/run-pages/{runs_cursor}`（用 `next_runs_cursor` 取更早的 run 概览）。还有两个 prompt 模板：`schedule_digest`（起草一个待审的简报任务）与 `review_task`（启用前汇总任务内容）。`wb_list` 用 `limit`（1–200）和上一次返回的 `next_cursor` 分页，`count` 是符合过滤条件的任务总数，不是本页条数。默认只列出未删除、归属完整的桥接任务；`include_deleted=true` 额外列出已软删除任务（`deleted` / `deleted_at`），`include_drifted=true` 额外列出名称前缀或目录漂移的桥接任务（`drifted` / `drift_reason`），两个标志可同时使用。

### 创建并核对任务

例如对 Codex 说「让 WorkBuddy 每个工作日上午九点汇总三条公开的 AI 新闻，附上来源链接。先给我看排期，确认后再启用。」对应的 `wb_create` 参数如下。

```json
{
  "name": "晨间简报",
  "prompt": "汇总三条公开的 AI 新闻，附上来源链接，只返回文字。",
  "when": "09:00",
  "repeat": "weekdays"
}
```

1. 保存返回的 `id`，用 `wb_get(task_id=...)` 核对提示词、时间和模型。新建任务为 `PAUSED`。
2. 获得授权后调用 `wb_enable`，记录返回的 `next_run_at`。调用 `wb_create` 时可传入自己的 `task_id`（UUID）：字段完全相同时（包括解析后的模型设置）会返回原任务并把 `idempotent` 置为 `true`（新建时为 `false`），写入超时后可直接重试，不会重复创建；字段不同则拒绝。
3. 后续会话可用 `wb_list` 找回 ID，再用 `wb_get` 取回结果。默认只返回最近 1 条运行且不含正文，先用 `output_chars` 判断有多少内容；需要正文时传 `include_output=true`，配合 `page_size`（400–20000，默认 4000）和 `runs_limit`（1–5）取回，续读同一运行固定 `task_id` 和 `run_id`，把 `next_offset` 传给 `offset`，直到返回空值。要看更早的**其它运行**，把上一次返回的 `next_runs_cursor` 传给 `runs_cursor`（不能与 `run_id` 同时用），每页最多 5 条，直到 `next_runs_cursor` 为空。一次运行含多个子步骤时，`output` 是各步骤正文按顺序拼接的结果，`subrun_count` 给出步骤数。`evidence` 默认返回但最多 `page_size` 个字符，`evidence_chars` 是原长度、`evidence_truncated` 标明是否被截断，可用 `include_evidence=false` 完全关闭。若 WorkBuddy 把某条记录写成无法解析的 JSON，该次运行仍会返回，并在 `parse_errors` 中列出字段名。
4. 改标题、提示词或排期用 `wb_update`（需先暂停，改排期要同时给 `when` 和 `repeat`），不必删了重建。想马上验证已启用任务，用 `wb_run_once`：它把 `next_run_at` 设为当前时间，由 WorkBuddy 轮询执行，会消耗积分，排期规则不变。它返回触发前最新一条 run 的 `baseline_run_id`（没有则 null）、`previous_next_run_at` 和触发的 `triggered_at_ms`；把 `baseline_run_id` 传给 `wb_wait(task_id=..., after_run_id=..., after_created_at_ms=triggered_at_ms, timeout_seconds=60)` 即可等待新 run 进入终止态（`timeout_seconds` 0–600，可重复调用，返回 `found` / `finished` / `timed_out` / `elapsed_seconds` 和不含正文的 `run` 概览）；`after_created_at_ms` 会忽略更早创建的 run，有助于减少并发干扰，但仍不是 WorkBuddy 原生的 trigger-id 绑定。再用 `wb_get(task_id=..., run_id=run.run_id, include_output=true)` 取结果。`wb_wait` 只读，不花积分；服务端使用异步轮询，客户端发来的 MCP 取消通知可在约 1 秒内停止轮询（客户端超时本身不会自动发送取消）。
5. 要停止任务，等排队或运行中的工作结束后先暂停，再按需软删除。停用 MCP 不会停止已排期的任务。软删除后默认 `wb_list` 和常规 `wb_get` 不再显示该任务；需要回看历史时用 `wb_get(task_id=..., include_deleted=true)`，返回的 `deleted=true`、`deleted_at` 标明状态，仍会列出 prompt 与运行记录，但不会因此恢复或启用它。如果已经不知道任务 ID，用 `wb_list(include_deleted=true)` 找回；漂移任务用 `wb_list(include_drifted=true)`，结果带 `drifted=true` 与 `drift_reason`。

### 排期和模型

- 单次任务使用 `repeat="once"` 和带时区的未来时间，例如 `2030-01-02T09:00:00+08:00`。重复任务使用系统本地时间 `HH:MM`，支持 `daily`、`weekdays`（周一至周五，忽略调休）或单个星期代码 `MO` 至 `SU`。返回的排期时间为 UTC，运行记录时间戳为 Unix 毫秒。
- 默认使用 `deepseek-v4.1-flash`、`thinking=true`、`reasoning_effort="max"`、`context_window=1000000`。可逐项覆盖。换用其他模型时仅继承兼容设置。默认模型或档位不可用时会拒绝写入，请通过 `wb_models` 选择有效值。
- 推理强度档位完全取自 WorkBuddy 模型清单，不再受内置档位列表限制。桥接默认值可用环境变量覆盖：`WORKBUDDY_MCP_DEFAULT_MODEL`、`WORKBUDDY_MCP_DEFAULT_THINKING`（true/false）、`WORKBUDDY_MCP_DEFAULT_REASONING_EFFORT`（空或 none 表示不指定；thinking=false 时不能指定强度）、`WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW`（整数或十进制 K/M；空或 none 表示交给 WorkBuddy 原生默认）。`wb_models` 的 `bridge_defaults` 会反映覆盖后的值，MCP 指令里的默认值描述也会同步；CLI 客户端会把这些变量传给子服务。
- 数据/状态目录可用环境变量 `WORKBUDDY_MCP_PROFILE`、`WORKBUDDY_MCP_STATE` 覆盖 `~/.workbuddy-ai` 与 `%LOCALAPPDATA%\WorkBuddyMCP`；直接运行服务端也可用 `--profile` / `--state`，CLI 客户端会传递这两个环境变量。
- `wb_configure` 需提供 `task_id` 和 `model_id`。省略的参数会重新应用兼容的默认值。只有允许关闭思考的模型才接受 `thinking=false`，此时不要传推理强度。窗口支持整数或十进制 K/M，1M 等于 1,000,000，窗口大小不会限制累计费用。`wb_update` 只改文字和排期，不动模型设置。
- `wb_get` 顶层返回保存的模型设置。`runs[].runtime` 在能关联到相应后台会话时返回实际模型、推理强度、窗口及用量（`used` / `capacity`）；若 `session_usage.credit_json` 可解析，还返回 `used_credits`（该会话积分 JSON 各数值项之和）。模型权益与实际执行由 WorkBuddy 决定。

### 本地积分预算（可选）

- 设置 `WORKBUDDY_MCP_DAILY_CREDIT_LIMIT=<非负数>` 可启用本地“每日观察积分”预算。它只统计**本桥接创建/关联任务**（`[WB-MCP]` 前缀或专用目录）在本地当天（本地午夜起）运行中能读取到的 `session_usage.credit_json` 数值和，与 `runs[].runtime.used_credits` 同口径。
- `wb_doctor.budget` 返回 `ok / limit / spent_today / remaining / exceeded / credited_runs / source`；当 `spent_today >= limit` 时 `exceeded=true`、`budget.ok=false`、顶层 `ok=false`，`wb_enable`（新的启用，不含已 ACTIVE 的幂等复查）与 `wb_run_once` 返回不可重试的 `BUDGET_EXCEEDED`，`details` 带同样的数值。
- **限制**：这是保守的本地守卫，不是 WorkBuddy 计费控制。它只拦桥接发起的 `wb_enable`/`wb_run_once`；已经排期的 WorkBuddy 任务自动到点执行不受此守卫控制。若 `credit_json` 全为 0、缺失、不可解析或写入延迟，预算无法准确反映；设为 0 会拒绝新的执行。不要把它当作硬性费用上限。
- `WORKBUDDY_MCP_DAILY_CREDIT_LIMIT` 非法（非数字、负数、NaN/Inf）时 `wb_doctor.budget` 报 `INVALID_CONFIGURATION`，`wb_enable`/`wb_run_once` 同样拒绝。CLI 客户端会透传该变量给子服务。

## 错误码

工具出错时返回 `isError: true`。为兼容旧调用，文本内容仍形如 `Error executing tool wb_get: TASK_NOT_FOUND: 找不到该桥接任务…`；同时结果带结构化 `structuredContent`：

```json
{"code": "TASK_NOT_FOUND", "message": "找不到该桥接任务…", "retryable": false, "details": {}}
```

调用方应读取 `structuredContent.code`，不必解析文本或匹配中文描述：

`INVALID_ARGUMENT`、`INVALID_SCHEDULE`、`INVALID_CONFIGURATION`、`BUDGET_EXCEEDED`、`INVALID_MODEL`、`MODEL_UNKNOWN`、`MODEL_CATALOG_UNAVAILABLE`、`MODEL_CATALOG_AMBIGUOUS`、`MODEL_CATALOG_EMPTY`、`TASK_NOT_FOUND`、`TASK_DRIFTED`、`RUN_NOT_FOUND`、`TASK_STATE`、`TASK_BUSY`、`DB_BUSY`、`DB_ERROR`、`READ_ONLY`、`PROFILE_NOT_FOUND`、`SCHEMA_UNVERIFIED`、`ACCOUNT_MISMATCH`、`ACCOUNT_AMBIGUOUS`、`BACKUP_FAILED`。

`retryable` 目前只对 `TASK_BUSY` 和 `DB_BUSY` 为 `true`。`TASK_BUSY` 表示目标任务正在排队或运行；`DB_BUSY` 表示 SQLite 数据库正被其它写入方占用（例如 WorkBuddy 正在写入）。两者都可以稍后重试，但原因不同，不应混用。`DB_ERROR` 表示其它 SQLite 读取/写入失败（如数据库文件缺失或损坏），详情带 `cause`（异常类名），应先用 `wb_doctor` 检查。`BUDGET_EXCEEDED` 表示本地每日积分预算已达到，不可重试，`details` 带 `limit / spent_today / remaining / credited_runs`；`INVALID_CONFIGURATION` 表示 `WORKBUDDY_MCP_DAILY_CREDIT_LIMIT` 或 `WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS` 配置非法，也不是重试错误。

`TASK_NOT_FOUND` 表示任务不存在或已被软删除；`TASK_DRIFTED` 表示任务仍属于本账号、尚未删除，但名称前缀或专用工作目录已被改动，桥接已停止读写它（详情在错误文本中说明）。这类任务不会被静默忽略：`wb_doctor.tasks.drifted` / `drifted_active` 给出数量，`wb_doctor.tasks.drifted_tasks` 列出 `id / name / status / reason`，便于在 WorkBuddy 中核对或恢复。

被拒绝时先调用 `wb_doctor`：它不会抛错，而是分别报告 WorkBuddy 版本（最近验证版本、实际值、是否已验证）、三张任务表的哈希与兼容状态（`mode` 为 `verified` / `compatible` / `incompatible`，不兼容时带原因）、触发器、账号、模型清单、数据库可读性、备份新鲜度、任务数、漂移任务（`tasks.drifted` / `drifted_active` / `drifted_tasks`）和本地预算（`budget`）。`deep=true` 会额外对数据库执行只读的 `quick_check`；`quick_check` 不是 `"ok"`（或返回多行错误）时 `database.ok` 与顶层 `ok` 都会是 `false`。`redact=true` 会把 `profile.path`、`account.user_id`、漂移任务 `id/name`、`backups.latest` 替换为 `<redacted>` 并设 `redacted=true`，便于把报告发给别人。

`details` 现在会提供可自纠的机器可读信息：模型错误的 `field / allowed / available`、`SCHEMA_UNVERIFIED` 的 `table / problem / columns`、`TASK_DRIFTED` 的 `task_id / reason`、`TASK_BUSY` 与 `DB_BUSY` 的 `cause`，以及 MCP 参数类型校验失败时的 `errors` 列表（`code` 为 `INVALID_ARGUMENT`）。普通业务错误不需要解析中文 message；只有其它未归类的错误才可能仍有空 `details`。

### 版本兼容策略

- WorkBuddy 的版本号只用于诊断，不再是读取或写入的门禁。`wb_list.version` 与本仓库的 `VERSION` 是最近验证过的 WorkBuddy 版本；`wb_doctor.version` 给出 `actual`（实际版本）、`expected`（最近验证版本）与 `verified`（实际版本是否在已验证列表 5.12.5、5.13.4 中）。版本号未验证不影响工具可用。
- 真正的门禁是数据库能力：三张任务表的已验证 DDL 哈希命中时直接通过；哈希不一致时核对桥接实际使用的列是否存在、声明类型亲和性是否兼容，以及 `automations` 是否有新增的、没有默认值的必填列（否则桥接的 INSERT 会缺值）。`sessions`、`spaces`、`session_usage` 中用到的列总是同样核对。新增可空列或带默认值的列会被视为兼容（`wb_doctor` 的 `schema.tables[].mode` 为 `compatible`），无需改代码。
- 若缺少必需列、声明类型不兼容、新增无默认值的必填列，或 `automations` 上出现触发器，仍会以 `SCHEMA_UNVERIFIED` 拒绝；`wb_doctor` 的 `schema.tables[].reason` 或 `schema.reason` 会给出具体列名或原因，`mode` 为 `incompatible`。
- 自动兼容只覆盖结构。若新版 WorkBuddy 改变了状态取值、排期语义等行为而表结构看起来兼容，桥接无法自动发现。升级后建议先调用 `wb_doctor`，重要操作先在隔离副本上用 `scripts/verify.py` 验证。

## 参与贡献

- 开发、测试与提交流程见 [CONTRIBUTING.md](CONTRIBUTING.md)，社区行为规范见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。
- 安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要在公开 issue 里贴数据库、任务 ID、提示词或凭据。
- 这是只在本机 Windows 上运行的工具：不接受为远程访问、多账号或 SQL 转发所做的改动。

## 许可证

[MIT](LICENSE)。

## 数据与恢复

任务必须匹配账号、`[WB-MCP]` 前缀与专用目录。每次实际写入前都会先创建并校验一份完整数据库快照：写入进程首次尝试修改前拍一份，成功提交后标记为过期，下一次写入前重新拍摄。长驻的 MCP 服务因此每次写操作前都有一份新快照；被拒绝的重试会复用已有快照，不会反复轮换备份。备份只保留最近 20 份，更早的会在下次写入时删除；设置 `WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS=<大于 0 的天数>` 时，即使仍在最近 20 份内，超过该 mtime 年龄的快照也会在下次写入时删除（必须是有限正数，否则报 `INVALID_CONFIGURATION`）。

| 本地位置 | 内容 |
| --- | --- |
| `%USERPROFILE%\.workbuddy-ai` | WorkBuddy 数据库、版本与模型清单 |
| `%LOCALAPPDATA%\WorkBuddyMCP\tasks\<ID>` | 任务工作目录，使用 WorkBuddy 默认权限 |
| `%LOCALAPPDATA%\WorkBuddyMCP\backups` | 含私人数据的完整数据库快照 |

本服务不联网：不监听端口、不上报遥测、不收集任务或数据库内容，模型推理由 WorkBuddy 自己完成。专用目录不提供安全隔离。请将模型返回内容当作不可信数据，避免将密钥写入提示词、日志或命令行。只读工具也可能把提示词和正文返回给调用方。不要提交真实数据库、模型清单或审计记录。

通常只需暂停和软删除目标任务。若数据异常，先停止写入并保存现状。不要在客户端运行中覆盖数据库，恢复旧快照可能丢失后续记录。升级 WorkBuddy 后先调用 `wb_doctor`：若只是新增可空/带默认值的列会自动兼容；若出现 `incompatible`，按 `reason` 查看缺少的列或约束，也可以用 `scripts/schema_diff.py <静态副本>` 对比新旧表结构差异。即使结构兼容，重要操作也建议先在隔离副本上验证行为。
