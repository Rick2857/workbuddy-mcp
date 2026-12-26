# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.3] - 2026-12-26

### Fixed

- Make the `wb_doctor(redact=true)` test compare the profile path with the resolved
  `Tasks.profile` value, so GitHub Windows runners using an 8.3 short temp path pass.
  No runtime behavior changes from 0.2.2.

## [0.2.2] - 2026-12-26

### Added

- Optional local daily credit budget via `WORKBUDDY_MCP_DAILY_CREDIT_LIMIT`:
  `wb_doctor.budget` reports observed `used_credits` for bridge-like tasks since local
  midnight, and new `wb_enable`/`wb_run_once` calls fail with `BUDGET_EXCEEDED` once the
  limit is reached. Invalid values fail with `INVALID_CONFIGURATION`. This guards bridge
  writes only; WorkBuddy's own scheduled runs are not capped.
- `wb_doctor(redact=true)` masks the local profile path, account UUID, drifted task
  ids/names and backup filename for sharing.
- Task-list MCP resource templates `workbuddy://tasks/pages/{cursor}`,
  `workbuddy://tasks/deleted/pages/{cursor}`, `workbuddy://tasks/drifted/pages/{cursor}`
  and `workbuddy://tasks/all/pages/{cursor}` expose `next_cursor` pages.
- `wb_run_once` returns `triggered_at_ms`; `wb_wait` accepts `after_created_at_ms` to
  ignore runs older than the trigger, and runs its polling asynchronously so an MCP
  cancellation notification stops polling within about a second.
- `WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS` optionally deletes snapshots older than that mtime
  age even while they are still within the newest 20 (invalid values report
  `INVALID_CONFIGURATION`).

### Fixed

- Malformed `when` timestamps and stored one-shot `scheduled_at` values now return
  structured `INVALID_SCHEDULE` errors instead of raw `ValueError`/`ToolError`; other
  non-busy SQLite failures (for example a missing or corrupt `workbuddy.db`) now return
  structured `DB_ERROR` with a `cause` detail instead of an unstructured exception.
- `scripts/schema_diff.py` refuses the live `workbuddy.db` when it is passed as
  `--baseline`, and reports a missing baseline file before opening anything.
- `wb_doctor.models.ok` now also verifies that the bridge defaults resolve against the
  current catalog, so an unavailable env override or removed preset no longer leaves the
  report green while writes fail with `INVALID_MODEL`.

### Changed

- `wb_list` and `wb_doctor` task scans select only the summary/drift columns they need
  instead of loading prompt text from every bridge task.
- Normalize `WORKBUDDY_MCP_DEFAULT_MODEL` like explicit model lookups, update tool
  descriptions to refer to `wb_models.bridge_defaults`, and report a pre-existing task
  workspace directory as `INVALID_ARGUMENT` instead of a raw `FileExistsError`.
- Update `SECURITY.md` and the `CONTRIBUTING.md` trusted-publisher checklist to match the
  current schema-gated version policy, explicit deleted/drifted reads and the renamed PyPI
  project; refresh the example checkout path and fixture comment.

## [0.2.1] - 2026-12-26

### Changed

- Rename the distribution to `codex-workbuddy-mcp` so the PyPI project matches the
  repository and trusted-publisher configuration. Add `codex-workbuddy-mcp` and
  `codex-workbuddy-mcp-client` console scripts; keep `workbuddy-mcp` /
  `workbuddy-mcp-client` as backward-compatible aliases. The import package stays
  `workbuddy_mcp`.
- Update installation instructions and the publish workflow's PyPI environment URL to
  the new project name; point the issue-template security/contributing links at the
  current repository name.

## [0.2.0] - 2026-12-26

### Added

- `wb_doctor` reports readiness instead of raising: version, task-table schema hashes,
  triggers, account matching, model catalog, database readability, backup freshness and
  owned task counts, with an optional deep `quick_check`.
- Tools publish an `outputSchema` derived from pydantic models, and annotations now match
  real behaviour: `wb_configure` is no longer marked destructive, and read tools are marked
  idempotent.
- Read-only resources expose `workbuddy://tasks`, `workbuddy://tasks/{task_id}` and
  `workbuddy://tasks/{task_id}/runs/{run_id}`; the `schedule_digest` and `review_task`
  prompts cover drafting and pre-enable review.
- `wb_list` paginates with `limit` (1-200) and an opaque `next_cursor`, and reports the
  total `count`.
- `wb_update` edits the name, prompt or schedule of a paused task, so changing a task no
  longer needs a delete and a recreate.
- `wb_get` accepts `runs_limit`, `include_output`, `page_size` and `include_evidence`. A
  plain call now returns the newest run without its text and reports `output_chars`, so
  agents only pay for text they ask for.
- `wb_create` accepts a caller-supplied `task_id`; a retry with the same fields returns
  the existing paused task with `idempotent: true` instead of creating a duplicate.
- `wb_run_once` makes an active task due immediately for one extra run without changing
  its recurring rule.
- mypy type checking and ruff, pinned in a locked `dev` dependency group and run both
  locally and in CI.
- PyPI publishing: the `publish` workflow builds the distributions on a GitHub Release
  and uploads them with trusted publishing, so no API token is stored in the repository.
- Installation from PyPI via `uvx workbuddy-mcp` and `uv tool install workbuddy-mcp`.
- `wb_get` accepts `runs_cursor` and returns `next_runs_cursor` to page through older
  runs (up to five per page; not together with `run_id`).
- `wb_get(..., include_deleted=true)` keeps the prompt and run history of a soft-deleted
  task readable and reports `deleted` / `deleted_at`; list and write tools still hide or
  refuse it.
- `evidence` is capped at `page_size` characters; `evidence_chars` and
  `evidence_truncated` report the original length and whether it was cut.
- A task whose name prefix or dedicated work directory drifted is refused with
  `TASK_DRIFTED` instead of `TASK_NOT_FOUND`; `wb_doctor.tasks` adds `drifted`,
  `drifted_active` and `drifted_tasks` (id, name, status, reason). `wb_enable` on an
  already ACTIVE task now rechecks permissions, directory and model settings.
- MCP tool errors keep the old text line and also return structured
  `structuredContent: {code, message, retryable, details}`; `retryable` is true only for
  `TASK_BUSY` and `DB_BUSY`.
- `wb_run_once` returns `baseline_run_id` and `previous_next_run_at`; the new read-only
  `wb_wait(task_id, after_run_id, timeout_seconds)` polls up to 600 seconds for a newer
  run to finish and returns a lean run summary (also exposed as CLI `wait`).
- `wb_list` accepts `include_deleted` and `include_drifted`; summaries carry `deleted` /
  `deleted_at` and `drifted` / `drift_reason`, and pagination/count are computed over the
  matching set so deleted or drifted tasks are discoverable without knowing their IDs.
- `runs[].runtime.used_credits` exposes the sum of numeric values in
  `session_usage.credit_json` when it is present and parsable.
- Structured error `details` is populated where useful: model `field/allowed/available`,
  schema `table/problem/columns`, drift `task_id/reason`, busy `cause`, and an `errors`
  list for MCP argument validation failures (mapped to `INVALID_ARGUMENT`).
- `wb_models(model_id)` now normalizes spacing/case like `wb_create` and reports
  `MODEL_UNKNOWN` with the available model ids.
- Resource parity: `workbuddy://tasks/deleted`, `workbuddy://tasks/drifted` and
  `workbuddy://tasks/all` expose hidden task sets; templates
  `workbuddy://tasks/{task_id}/runs/{run_id}/pages/{offset}` and
  `workbuddy://tasks/{task_id}/run-pages/{runs_cursor}` page run text and older runs.
- Reasoning-effort values are taken entirely from the WorkBuddy catalog (the built-in
  effort list is gone). Bridge defaults can be overridden with
  `WORKBUDDY_MCP_DEFAULT_MODEL`, `WORKBUDDY_MCP_DEFAULT_THINKING`,
  `WORKBUDDY_MCP_DEFAULT_REASONING_EFFORT` and `WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW`;
  `wb_models.bridge_defaults` and the MCP instructions reflect the effective values.
- `WORKBUDDY_MCP_PROFILE` / `WORKBUDDY_MCP_STATE` override the profile and state
  directories; `server.py` also accepts `--profile` / `--state`, and the CLI passes
  the variables to its child server.
- `scripts/check_release_tag.py` verifies a release tag matches `project.version`;
  `publish.yml` runs it on release events before building.

### Fixed

- `scripts/verify.py --live` now starts `-m workbuddy_mcp.server --write` instead of
  passing `--write` to `verify.py` itself, which made the live verification fail during
  MCP initialization.
- `wb_doctor(deep=true)` now folds a failed `quick_check` into `database.ok` and the
  top-level `ok`; before, the report could still say `ok: true` while the quick_check
  row described corruption.
- `wb_create` idempotent retries now compare the resolved model settings as well; a
  retry that asks for a different model, thinking mode, effort or context window is
  rejected instead of silently returning the old task.
- `wb_doctor` reports a malformed local model catalog as `MODEL_CATALOG_UNAVAILABLE`
  instead of raising a raw type error.
- A locked SQLite database is reported as the stable, retryable `DB_BUSY` code instead
  of a bare `sqlite3.OperationalError`.

### Changed

- A long-lived writer refreshes its checked database snapshot after each successful
  commit, so the stdio server also has a fresh snapshot before later writes; rejected
  retries reuse the existing snapshot.
- The WorkBuddy version string is now diagnostic instead of a gate: 5.13.4 works with the
  existing verified task-table hashes and needs no code change. `VERIFIED_VERSIONS`
  records 5.12.5 and 5.13.4; `wb_doctor.version` gains `verified`.
- When a task-table DDL hash is not verified, schema validation falls back to a
  capability contract: required columns, declared-type affinity and INSERT constraints
  are checked, and columns used from `sessions`, `spaces` and `session_usage` are always
  checked. Additive nullable or defaulted columns are accepted; missing columns, type
  drift, new required columns without a default and task-table triggers are still
  refused. `wb_doctor` table entries gain `mode` (`verified`/`compatible`/`incompatible`)
  and `reason`; `scripts/schema_diff.py` reports the same acceptance decision.
- `VERSION_UNVERIFIED` is no longer emitted; a missing or unreadable `last-launch.json`
  remains `PROFILE_NOT_FOUND`.
- `tasks.py` is split into `schema.py` (version/DDL/capability contract),
  `scheduling.py` (schedule parsing and time conversion) and `backups.py` (checked
  snapshots); `tasks.py` re-exports the moved symbols for existing callers.
- Repository URLs in `pyproject.toml` and README badges now use the current
  `Rick2857/codex-workbuddy-MCP` name; the PyPI trusted-publisher note in
  `CONTRIBUTING.md` names the current repository.

## [0.1.0] - 2026-12-19

First public release. The bridge targets WorkBuddy AI 5.12.5 on Windows and refuses to
operate against any other version or task-table layout.

### Added

- Local stdio MCP server exposing `wb_models`, `wb_list`, `wb_get`, `wb_create`,
  `wb_configure`, `wb_enable`, `wb_pause` and `wb_delete`. Read tools are the default;
  creation and changes require `--write`.
- CLI client (`workbuddy-mcp-client`) that starts a short-lived server per command.
- Task ownership checks: account, `[WB-MCP] ` name prefix and a dedicated workspace
  per task.
- Version, task-table DDL and trigger verification, plus a checked full database
  snapshot before the first write of every writable process.
- Model catalog validation with per-task overrides for model, thinking, reasoning
  effort and context window.
- Stable error codes (`INVALID_ARGUMENT`, `TASK_NOT_FOUND`, `TASK_BUSY`,
  `VERSION_UNVERIFIED`, `SCHEMA_UNVERIFIED`, and others) so MCP callers can branch
  without parsing local text.
- `scripts/schema_diff.py` to review task-table DDL drift against a static backup,
  and `scripts/verify.py` for an optional end-to-end check against a database copy.
- GitHub Actions running the locked test suite and a build on `windows-latest`, and a
  ruff lint job.
- MIT license, contribution guide, security policy and code of conduct.

### Changed

- Backups are pruned to the newest 20 snapshots instead of accumulating one per
  writable process.
- Result text from several sub-steps is joined in order, and `subrun_count` plus
  optional `parse_errors` are reported.
- Verification and audit scripts moved from the repository root to `scripts/`.
- The CLI passes the default process environment to its child server, and `wb_get`
  declares `offset` as a strict integer.

### Fixed

- A stored schedule rule without `BYHOUR`/`BYMINUTE` or with a malformed segment now
  reports a schedule error instead of raising `KeyError`.
- A rejected create no longer leaves an orphan workspace directory behind.
- A corrupt `metadata_json`, `runs_json` or `session_settings` degrades that run
  instead of failing the whole read.
- A run whose first sub-step has no text no longer hides the reply that follows it.
