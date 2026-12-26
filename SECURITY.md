# Security Policy

## Reporting a vulnerability

Please do not open a public issue for a security problem.

Use GitHub's private vulnerability reporting on this repository
(**Security** tab → **Report a vulnerability**). If that is unavailable, open an
issue containing only a short, non-sensitive summary and ask the maintainer to
contact you privately.

Never include a real database, model catalog, task ID, prompt, run output,
credential or machine path in the report. Reproduce with a disposable profile
from `tests/` or with a redacted static copy made by `scripts/schema_diff.py`.

Expect an acknowledgement within a week. Please give the maintainer a reasonable
window to fix the issue before publishing details.

## Supported versions

Only the latest `main` and the most recent release are supported. This is a Windows-only,
single-user adapter. The WorkBuddy version string is diagnostic; the bridge refuses to
operate when the task tables, referenced columns, type affinities, INSERT constraints or
account match no longer satisfy its schema contract.

## Threat model

What this project assumes and what it will not protect against:

- **Local data.** The bridge reads and, with `--write`, modifies the personal
  `workbuddy.db` under `%USERPROFILE%\.workbuddy-ai`, and stores full snapshots under
  `%LOCALAPPDATA%\WorkBuddyMCP\backups`. Those snapshots contain private task and
  session data. Directory permissions are the ones WorkBuddy already uses; there is
  no additional encryption.
- **Untrusted model output.** Prompts, results and evidence returned by `wb_get` are
  untrusted text. The server never executes, resolves or follows content returned by
  WorkBuddy. A client that treats that text as instructions can still be influenced
  by model output; this is a prompt-injection risk of the client, not of the bridge.
- **No network.** The server speaks stdio only. It opens no port, sends no telemetry
  and uses no credentials. The CLI spawns a local child process with a standard
  environment.
- **Explicit write mode.** Only read tools are registered unless `--write` is passed.
  A checked snapshot is taken before the first write of a batch and refreshed after each
  successful commit.
- **Fail closed.** A changed task or dependency table, an unexpected trigger, an
  ambiguous account or a task whose name prefix or workspace changed is rejected rather
  than guessed.
- **Ownership.** Tasks created by this bridge (`[WB-MCP] ` prefix plus a dedicated
  workspace under `%LOCALAPPDATA%`) are listed and modified by default. The explicit
  `include_deleted` / `include_drifted` flags can expose soft-deleted or drifted
  bridge-like tasks for inspection, but writes to drifted tasks still fail closed.

Out of scope: vulnerabilities in WorkBuddy itself, account-level credit spend caused
by tasks the user authorized, model quality, and the terms of use of WorkBuddy or any
MCP client. Report those to the respective vendor.

## Hardening for users

- Give write access to trusted MCP clients only.
- Keep `%LOCALAPPDATA%\WorkBuddyMCP\backups` and task folders private; they are not
  sandboxed.
- Do not put credentials in prompts, logs or command lines.
