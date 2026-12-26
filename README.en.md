# WorkBuddy MCP

[![checks](https://github.com/Rick2857/codex-workbuddy-MCP/actions/workflows/checks.yml/badge.svg)](https://github.com/Rick2857/codex-workbuddy-MCP/actions/workflows/checks.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

[中文说明](README.md) · [Codex example](examples/codex.example.toml) · [Development and verification](docs/verification.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

An open-source, unofficial stdio server for local WorkBuddy AI scheduled tasks on Windows (verified with 5.12.5 and 5.13.4). Create a paused task from one MCP session, review its prompt and schedule, enable it, and retrieve the result from a later session. WorkBuddy must be running and signed in to execute tasks. Enabled tasks can spend credits.

> **Scope and disclaimer**
> This is a third-party adapter. It is not affiliated with, sponsored by or endorsed by WorkBuddy, Tencent or their affiliates. It reads and writes the local SQLite database of WorkBuddy AI on Windows (verified with 5.12.5 and 5.13.4) and supports a single personal account only; a layout whose required tables, columns, types or INSERT constraints are incompatible, an unexpected trigger on the task table, or a mismatched account is rejected. The WorkBuddy version string alone is no longer a gate; see "Version policy" below. Enabled tasks can spend credits. Check the product terms and permissions that apply to your installation; the risks to your account, data and spending are yours.

## Setup

Install from PyPI:

```powershell
uvx codex-workbuddy-mcp                 # start the stdio server
uv tool install codex-workbuddy-mcp     # installs codex-workbuddy-mcp and codex-workbuddy-mcp-client
```

The publish workflow (`.github/workflows/publish.yml`) builds and uploads the distributions when a GitHub Release is published, using PyPI trusted publishing; the repository stores no token. You can also use the project from source. Run these commands in the repository root in PowerShell with uv installed.

```powershell
uv sync --locked --python 3.10
uv run --locked python -X utf8 -m unittest -v
```

The tests use disposable profiles by default. To inspect local data after signing in, use `uv run --locked codex-workbuddy-mcp-client models` and `uv run --locked codex-workbuddy-mcp-client list`. The stdio server can also be started with `uvx --from . codex-workbuddy-mcp`; day-to-day clients should launch the project virtual environment directly so startup does not re-resolve dependencies. The old command names `workbuddy-mcp` and `workbuddy-mcp-client` remain as compatibility aliases.

For a new Codex setup, replace the paths in the [sample configuration](examples/codex.example.toml) and add the block to your Codex user configuration. The example only exposes read tools. Add `'--write'` after the server script path in the argument list to allow changes, then check the tool list in a new session. Different server names under the same Windows account still share the same WorkBuddy data. Keep write access for trusted clients only.

## Tools

| Access | Tools | Purpose |
| --- | --- | --- |
| Read | `wb_models`, `wb_list`, `wb_get`, `wb_doctor`, `wb_wait` | Inspect presets, page through tasks, read results, wait for a new run and diagnose refusals |
| Write | `wb_create`, `wb_configure` | Create a paused task (idempotent via `task_id`) or replace its model preferences |
| Write | `wb_update`, `wb_enable`, `wb_run_once` | Edit a paused task, start scheduling or ask for one immediate run |
| Write | `wb_pause`, `wb_delete` | Pause future runs or soft-delete a paused task |

Use `wb_create` with a name, prompt and time. For one-time tasks, provide a future ISO 8601 timestamp with an explicit time zone. For recurring tasks, use local `HH:MM` and `daily`, `weekdays` or a single weekday code from `MO` to `SU`. Check the task with `wb_get` before authorizing `wb_enable`. Keep the task ID and UTC next run time. Passing your own `task_id` UUID makes a timed-out create safe to retry: the same fields, including the resolved model settings, return the existing paused task with `idempotent: true`; different fields are rejected.

`wb_list` pages with `limit` (1-200) plus the previous `next_cursor`; `count` is the total number of matching tasks, not the page size. By default it lists only owned, non-deleted tasks; `include_deleted=true` adds soft-deleted tasks (`deleted`, `deleted_at`) and `include_drifted=true` adds bridge-like drifted tasks (`drifted`, `drift_reason`); both flags can be combined. Read-only resources mirror the data: `workbuddy://tasks`, `workbuddy://tasks/{task_id}` and `workbuddy://tasks/{task_id}/runs/{run_id}` (JSON); `workbuddy://tasks/deleted`, `workbuddy://tasks/drifted` and `workbuddy://tasks/all` include soft-deleted, drifted or both; templates `workbuddy://tasks/pages/{cursor}`, `workbuddy://tasks/deleted/pages/{cursor}`, `workbuddy://tasks/drifted/pages/{cursor}` and `workbuddy://tasks/all/pages/{cursor}` page those task sets with `next_cursor`; templates `workbuddy://tasks/{task_id}/runs/{run_id}/pages/{offset}` page a run's text and `workbuddy://tasks/{task_id}/run-pages/{runs_cursor}` page older runs with `next_runs_cursor`. Two prompts (`schedule_digest`, `review_task`) draft and review a task. When a call is refused, `wb_doctor` reports the latest verified and actual WorkBuddy version, whether the actual version is verified, per-table schema state and compatibility mode, triggers, account, model catalog, backup freshness, task counts, drifted bridge-like tasks (`tasks.drifted`, `drifted_active`, `drifted_tasks`) and the optional local budget (`budget`) instead of failing; `deep: true` also runs a read-only `quick_check`, and a result other than `"ok"` makes `database.ok` and the top-level `ok` false. `redact: true` replaces `profile.path`, `account.user_id`, drifted task ids/names and `backups.latest` with `<redacted>` and sets `redacted: true`.

The defaults are `deepseek-v4.1-flash`, thinking enabled, `max` effort and 1,000,000 tokens. Use `wb_models` to check supported overrides. Context size does not cap total usage. `wb_get` shows saved preferences and, where available, observed session settings in `runs[].runtime`; that runtime also carries `used_credits` when `session_usage.credit_json` parses into numeric values. A plain call returns only the newest run and no text: use `output_chars` to see how much a run holds, then `include_output=true` with `page_size` (400-20000, default 4000) and `runs_limit` (1-5), passing `next_offset` as `offset` until it is null. To page through older runs, pass the previous `next_runs_cursor` as `runs_cursor` (not together with `run_id`) until `next_runs_cursor` is null. When a run has several sub-steps, `output` joins their text in order and `subrun_count` reports how many were read. `evidence`, when enabled, is capped at `page_size` characters; `evidence_chars` and `evidence_truncated` report the original length and whether it was cut, and `include_evidence=false` drops it. A record WorkBuddy stored as unparsable JSON still returns, with the field named in `parse_errors`.

Reasoning-effort values come from the WorkBuddy catalog rather than a fixed list. Bridge defaults can be overridden with `WORKBUDDY_MCP_DEFAULT_MODEL`, `WORKBUDDY_MCP_DEFAULT_THINKING`, `WORKBUDDY_MCP_DEFAULT_REASONING_EFFORT` (empty or `none` unsets it; it must be unset when thinking is false) and `WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW` (integer or decimal K/M; empty or `none` lets WorkBuddy use its native default). `wb_models.bridge_defaults` and the MCP instructions reflect the effective values, and the CLI passes these variables to its child server. `WORKBUDDY_MCP_PROFILE` and `WORKBUDDY_MCP_STATE` override the profile and state directories; the server also accepts `--profile` / `--state`, and the CLI passes the variables.

Use `wb_update` to change a paused task's name, prompt or schedule (schedule changes need both `when` and `repeat`); model settings stay as they are. `wb_run_once` asks WorkBuddy for one immediate run of an active task by making it due now: it spends credits as soon as WorkBuddy polls, and the recurring rule is unchanged. It returns `baseline_run_id` (the newest run before the trigger, or null), `previous_next_run_at` and `triggered_at_ms`; pass the baseline as `after_run_id` and optionally `after_created_at_ms=triggered_at_ms` to `wb_wait(task_id=..., after_run_id=..., timeout_seconds=60)` to wait (read-only, 0-600 seconds, repeatable) for the new run to finish; the timestamp ignores runs created earlier but is still not a native WorkBuddy trigger-id binding. The wait result reports `found`, `finished`, `timed_out`, `elapsed_seconds` and a lean `run` without output text; read that run with `wb_get(task_id=..., run_id=..., include_output=true)`. The server polls asynchronously, so an MCP cancellation notification stops polling within about a second (a client timeout alone does not send cancellation).

Soft-deleted tasks disappear from the default `wb_list` and plain `wb_get`, and write tools still refuse them. Find them with `wb_list(include_deleted=true)`; drifted tasks are discoverable with `wb_list(include_drifted=true)`. Their history remains readable with `wb_get(task_id=..., include_deleted=true)`: the result sets `deleted: true` and `deleted_at`, still returns the prompt and runs, and never re-enables the task. `wb_enable` on an already ACTIVE task rechecks permissions, work directory and model settings instead of returning early.

Set `WORKBUDDY_MCP_DAILY_CREDIT_LIMIT` to a non-negative number to enable a local daily `used_credits` budget for bridge-like tasks (prefix or dedicated directory), measured from local midnight and only from parsable `session_usage.credit_json` values. `wb_doctor.budget` reports `ok / limit / spent_today / remaining / exceeded / credited_runs / source`; when spent reaches the limit, `budget.ok` and the top-level doctor `ok` are false, and new `wb_enable` calls or `wb_run_once` fail with non-retryable `BUDGET_EXCEEDED` and the same details. This is a conservative local guard, not WorkBuddy billing control: it does not stop already-scheduled automatic WorkBuddy runs, and missing, unparsable, zero or delayed credit data makes it incomplete; limit 0 blocks new runs. Invalid values report `INVALID_CONFIGURATION`.

Tool errors return `isError: true` with the same text form as before (`Error executing tool wb_get: TASK_NOT_FOUND: ...`) and a structured `structuredContent` object `{code, message, retryable, details}`. Branch on `structuredContent.code` rather than parsing text; `details` now carries machine-usable context where it exists: `field / allowed / available` for model errors, `table / problem / columns` for `SCHEMA_UNVERIFIED`, `task_id / reason` for `TASK_DRIFTED`, `cause` for `TASK_BUSY` / `DB_BUSY` / `DB_ERROR`, budget values for `BUDGET_EXCEEDED`, and an `errors` list for MCP argument type validation failures (code `INVALID_ARGUMENT`). `README.md` lists the codes. `retryable` is true only for `TASK_BUSY` (the target task is queued or running) and `DB_BUSY` (another writer, such as WorkBuddy itself, holds the SQLite database); `DB_ERROR` is any other SQLite read/write failure (for example a missing or corrupt database), carries `cause` (exception class), is not retryable, and should be diagnosed with `wb_doctor`. `BUDGET_EXCEEDED` is a non-retryable local daily budget refusal; `INVALID_CONFIGURATION` is a non-retryable invalid budget/backup environment value. `TASK_NOT_FOUND` means the task does not exist or was soft-deleted; `TASK_DRIFTED` means it still belongs to the account and is not deleted but its name prefix or dedicated work directory was changed, so the bridge refuses to touch it; `wb_doctor.tasks.drifted_tasks` and `wb_list(include_drifted=true)` list such tasks with id, name, status and reason.

## Version policy

- The WorkBuddy version string is diagnostic, not a gate. `wb_list.version` and `VERSION` are the most recently verified WorkBuddy version. `wb_doctor.version` reports `actual`, `expected` (latest verified) and `verified` (whether the actual version is in the verified list: currently 5.12.5 and 5.13.4). An unverified version does not block any tool.
- The real gate is the database capability the bridge relies on. The three task tables pass on an exact verified DDL hash; when a hash differs, the bridge checks that every column it reads or writes still exists with a compatible declared-type affinity, and that `automations` has no new required column without a default (which the bridge's INSERT could not supply). Columns used from `sessions`, `spaces` and `session_usage` are always checked the same way. Additive nullable or defaulted columns are accepted without a code change and appear as `schema.tables[].mode = compatible`.
- A missing required column, incompatible declared type, new required column without a default, or any trigger on `automations` is still refused with `SCHEMA_UNVERIFIED`; `wb_doctor` names the table and reason and reports `mode: incompatible`.
- Automatic tolerance covers structure only. If a new WorkBuddy release changes status values, scheduling semantics or other behavior while the tables still look compatible, the bridge cannot detect it. After an upgrade, run `wb_doctor` first and verify important operations against an isolated copy with `scripts/verify.py`.

## Data handling

Each writer creates a checked, full database snapshot under `%LOCALAPPDATA%\WorkBuddyMCP\backups` before its first mutation. After a successful commit the snapshot is marked stale and retaken before the next write, so a long-lived stdio server also has a fresh snapshot for every write it makes; rejected retries reuse the existing snapshot instead of rotating backups. CLI writes start separate processes. Only the newest 20 snapshots are kept, and older ones are deleted on the next write; setting `WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS` to a finite positive number also deletes snapshots older than that mtime age even while within the newest 20, while invalid values report `INVALID_CONFIGURATION`. Keep snapshots and task outputs private; use `wb_doctor(redact=true)` before sharing a report. Directory permissions stay those WorkBuddy already uses (no extra ACL or encryption). Task directories do not provide sandboxing. Treat results as untrusted text. Closing the MCP client leaves active schedules in place. Wait for queued or running work to finish before pausing and soft-deleting a task.

The server is local-only: it opens no port, sends no telemetry and keeps task and database content on this machine; WorkBuddy performs the model calls. After a WorkBuddy upgrade, call `wb_doctor` first: additive nullable or defaulted columns are accepted automatically, while `incompatible` reports the missing column or constraint in its reason. `scripts/schema_diff.py <static copy>` shows whether the bridge accepts the new tables and the DDL difference against an older copy. Even when the structure is compatible, verify important behavior against an isolated copy first.

## Contributing

- Development, test and pull-request rules are in [CONTRIBUTING.md](CONTRIBUTING.md); the community standard is [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
- Report security issues privately as described in [SECURITY.md](SECURITY.md), and never include a database, task ID, prompt or credential in a public issue.
- The project is Windows-only and local-only; changes that add remote access, multiple accounts or SQL forwarding are out of scope.

## License

[MIT](LICENSE).
