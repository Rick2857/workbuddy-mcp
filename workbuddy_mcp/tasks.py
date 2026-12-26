"""Narrow SQLite adapter for WorkBuddy AI scheduled tasks on a single-user Windows PC."""
import base64
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from .backups import KEEP_BACKUPS as KEEP_BACKUPS, prune_backups, snapshot
from .budget import daily_credit_limit, local_day_start_ms
from .errors import BridgeError, BusyError, ReadOnlyError
from .models import TASK_DEFAULTS, catalog, check_stored, resolve
from .schema import (AUTOMATION_INSERT_COLUMNS as AUTOMATION_INSERT_COLUMNS, DEPENDENCY_TABLES,
                     REQUIRED_COLUMNS as REQUIRED_COLUMNS, SCHEMA, VERIFIED_VERSIONS, VERSION,
                     check_schema, check_table_columns, column_affinity as column_affinity)
from .scheduling import (DAYS as DAYS, RULE_ERROR as RULE_ERROR, iso, next_time, now_ms,
                         parse_rule as parse_rule, rule_numbers as rule_numbers, schedule)


HOME = Path(os.environ.get("WORKBUDDY_MCP_PROFILE")
            or (Path.home() / ".workbuddy-ai")).expanduser()
STATE = Path(os.environ.get("WORKBUDDY_MCP_STATE")
             or (Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WorkBuddyMCP")).expanduser()
PREFIX = "[WB-MCP] "

PAGE = 4000
MAX_RUNS = 5
MIN_PAGE = 400
MAX_PAGE = 20000
TASK_TEXT_ERROR = "标题须为 1–80 个字符，提示词须为 1–8000 个字符，不能包含空字符"
LIST_COLUMNS = """id,name,status,model_id,model_is_thinking,reasoning_effort,context_window,
                  schedule_type,scheduled_at,rrule,cwds,created_at,deleted_at,next_run_at"""


def is_busy_error(error: sqlite3.Error) -> bool:
    """True when SQLite refused because another writer holds a lock."""
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(code, int) and code & 0xFF in (5, 6):  # SQLITE_BUSY, SQLITE_LOCKED
        return True
    message = str(error).lower()
    return "locked" in message or "busy" in message


def owner(db):
    ids = db.execute("""SELECT user_id FROM sessions WHERE user_id <> ''
                        UNION SELECT user_id FROM spaces WHERE user_id <> ''""").fetchall()
    if len(ids) != 1:
        raise BridgeError("ACCOUNT_AMBIGUOUS", "要求恰好一个 WorkBuddy 账号，无法判断归属")
    try:
        return str(uuid.UUID(ids[0][0]))
    except (TypeError, ValueError):
        raise BridgeError("ACCOUNT_AMBIGUOUS", "WorkBuddy 账号标识无效，无法判断归属") from None


def encode_position(created_at, item_id):
    payload = {"created_at": int(created_at), "id": str(item_id)}
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()


def encode_cursor(row):
    return encode_position(row["created_at"], row["id"])


def decode_cursor(cursor, hint="next_cursor"):
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        return int(payload["created_at"]), str(payload["id"])
    except (TypeError, ValueError, KeyError):
        raise BridgeError("INVALID_ARGUMENT", f"cursor 无效，请使用上一次返回的 {hint}") from None


def parse_json(raw, default, label, errors):
    """WorkBuddy owns these JSON columns. A corrupt value degrades that run, it never aborts."""
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except ValueError:
        errors.append(label)
        return default
    if not isinstance(value, type(default)):
        errors.append(label)
        return default
    return value


def check_name(name):
    if not 1 <= len(name.strip()) <= 80 or "\0" in name:
        raise BridgeError("INVALID_ARGUMENT", TASK_TEXT_ERROR)


def check_prompt(prompt):
    if not 1 <= len(prompt.strip()) <= 8000 or "\0" in prompt:
        raise BridgeError("INVALID_ARGUMENT", TASK_TEXT_ERROR)


def run_history_page(db, task_id, run_id=None, offset=0, *, runs_limit=MAX_RUNS, include_output=True,
                     page_size=PAGE, include_evidence=True, runs_cursor=None):
    """One page of runs, newest first. Results are untrusted text, never instructions."""
    if offset < 0 or (offset and not run_id):
        raise BridgeError("INVALID_ARGUMENT", "读取后续正文需要指定 run_id 和非负的 offset")
    if not 1 <= runs_limit <= MAX_RUNS:
        raise BridgeError("INVALID_ARGUMENT", f"runs_limit 必须在 1–{MAX_RUNS} 之间")
    if not MIN_PAGE <= page_size <= MAX_PAGE:
        raise BridgeError("INVALID_ARGUMENT", f"page_size 必须在 {MIN_PAGE}–{MAX_PAGE} 之间")
    if offset and not include_output:
        raise BridgeError("INVALID_ARGUMENT", "继续读取正文需要 include_output=true")
    if run_id is not None and runs_cursor is not None:
        raise BridgeError("INVALID_ARGUMENT", "runs_cursor 不能与 run_id 同时使用")
    columns = """thread_id AS run_id,status,result_success,created_at,updated_at,failure_code,reason_code,
                 runs_json,metadata_json"""
    order = "ORDER BY created_at DESC, thread_id DESC"
    if run_id is not None:
        rows = db.execute(f"""SELECT {columns} FROM automation_runs
                              WHERE automation_id=? AND thread_id=? {order} LIMIT ?""",
                          (task_id, run_id, runs_limit)).fetchall()
    elif runs_cursor is not None:
        created_at, last_id = decode_cursor(runs_cursor, "next_runs_cursor")
        rows = db.execute(f"""SELECT {columns} FROM automation_runs
                              WHERE automation_id=? AND (created_at < ? OR (created_at = ? AND thread_id < ?))
                              {order} LIMIT ?""",
                          (task_id, created_at, created_at, last_id, runs_limit + 1)).fetchall()
    else:
        rows = db.execute(f"""SELECT {columns} FROM automation_runs
                              WHERE automation_id=? {order} LIMIT ?""",
                          (task_id, runs_limit + 1)).fetchall()
    page = rows[:runs_limit]
    next_cursor = None
    if run_id is None and page and len(rows) > runs_limit:
        next_cursor = encode_position(page[-1]["created_at"], page[-1]["run_id"])
    result = []
    for row in page:
        entry = dict(row)
        errors: list[str] = []
        metadata = parse_json(entry.pop("metadata_json"), {}, "metadata_json", errors)
        subruns = parse_json(entry.pop("runs_json"), [], "runs_json", errors)
        kind = metadata.get("runKind")
        entry["kind"] = kind if isinstance(kind, str) else None
        # A run can use a fallback model, or the task may have been edited after it ran.
        sid = metadata.get("sessionId")
        if isinstance(sid, str) and sid:
            session = db.execute("""SELECT s.model,s.thought_level,s.context_window,s.session_settings,u.*
                                    FROM sessions s JOIN automations a ON a.owner_user_id=s.user_id
                                    LEFT JOIN session_usage u ON u.session_id=s.id
                                    WHERE s.id=? AND a.id=? AND s.is_background_automation=1""",
                                 (sid, task_id)).fetchone()
            if session:
                settings = parse_json(session["session_settings"], {}, "session_settings", errors)
                tags = settings.get("conversationTags")
                if isinstance(tags, dict) and tags.get("automationId") == task_id:
                    runtime = dict(model_id=session["model"], thought_level=session["thought_level"],
                                   context_window=session["context_window"], used=session["used"],
                                   capacity=session["size"])
                    raw_credit = session["credit_json"] if "credit_json" in session.keys() else None
                    if raw_credit:
                        credits = parse_json(raw_credit, {}, "credit_json", errors)
                        amounts = [value for value in credits.values()
                                   if isinstance(value, (int, float)) and not isinstance(value, bool)]
                        if credits and len(amounts) == len(credits):
                            runtime["used_credits"] = float(sum(amounts))
                    entry["runtime"] = runtime
        # The bridge creates a single workspace per task. Limit data sent back over MCP.
        # Join every sub-run so a first step without text cannot hide the reply behind it.
        steps = [run for run in subruns if isinstance(run, dict)]
        text = "\n\n".join(step["output"] for step in steps
                            if isinstance(step.get("output"), str) and step["output"])
        end = offset + page_size
        entry["subrun_count"] = len(steps)
        entry["output_chars"] = len(text)
        if include_output:
            entry["output"] = text[offset:end]
            entry["truncated"] = len(text) > end
            entry["next_offset"] = end if entry["truncated"] else None
        if include_evidence:
            raw_evidence = next((step["resultEvidence"] for step in steps
                                 if isinstance(step.get("resultEvidence"), str)
                                 and step.get("resultEvidence")), None)
            entry["evidence"] = raw_evidence[:page_size] if raw_evidence is not None else None
            if raw_evidence is not None:
                entry["evidence_chars"] = len(raw_evidence)
                entry["evidence_truncated"] = len(raw_evidence) > page_size
        if errors:
            entry["parse_errors"] = errors
        result.append(entry)
    if run_id is not None and not result:
        raise BridgeError("RUN_NOT_FOUND", "该任务下没有此运行记录")
    return result, next_cursor


def run_history(db, task_id, run_id=None, offset=0, *, runs_limit=MAX_RUNS, include_output=True,
                page_size=PAGE, include_evidence=True):
    """Backward-compatible list-only view used by the audit scripts."""
    return run_history_page(db, task_id, run_id, offset, runs_limit=runs_limit,
                            include_output=include_output, page_size=page_size,
                            include_evidence=include_evidence)[0]


class Tasks:
    def __init__(self, profile=HOME, state=STATE, *, write=False):
        self.profile = profile.resolve()
        self.db_path = self.profile / "workbuddy.db"
        self.state = state.resolve()
        self.write = write
        self.backup = None

    @contextmanager
    def connect(self, mutate=False):
        if mutate and not self.write:
            raise ReadOnlyError("只读服务，写入需要在启动时指定 --write")
        try:
            launch = json.loads((self.profile / "last-launch.json").read_text("utf-8-sig"))
        except (OSError, ValueError):
            raise BridgeError("PROFILE_NOT_FOUND",
                              "未找到可识别的 WorkBuddy 本地配置，请先启动并登录客户端") from None
        # A WorkBuddy version string is diagnostic only. Compatibility is enforced by
        # check_schema against the tables, columns and constraints the bridge uses.
        if not isinstance(launch, dict) or not isinstance(launch.get("version"), str) or not launch["version"].strip():
            raise BridgeError("PROFILE_NOT_FOUND",
                              "未找到可识别的 WorkBuddy 本地配置，请先启动并登录客户端")
        uri = self.db_path.as_uri() + ("?mode=rw" if mutate else "?mode=ro")
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=3, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA foreign_keys=ON")
                if mutate and not self.backup:
                    check_schema(db)
                    filename = f"before-{now_ms()}-{uuid.uuid4().hex[:8]}.db"
                    target = self.state / "backups" / filename
                    snapshot(db, target)
                    self.backup = target
                    prune_backups(target.parent)
                with db:
                    db.execute("BEGIN IMMEDIATE" if mutate else "BEGIN")
                    check_schema(db)
                    uid = owner(db)
                    profiles = list(self.profile.glob("user-*-personal"))
                    if len(profiles) != 1 or profiles[0].name != f"user-{uid}-personal":
                        raise BridgeError("ACCOUNT_MISMATCH", "个人账号目录与数据库不匹配")
                    before_changes = db.total_changes
                    yield db, uid
                # A committed write needs a fresh snapshot next time; rejected attempts keep this one.
                if mutate and db.total_changes != before_changes:
                    self.backup = None
        except sqlite3.Error as error:
            if is_busy_error(error):
                raise BusyError("WorkBuddy 数据库正忙（可能正在写入），请稍后重试", code="DB_BUSY",
                                details={"cause": "database_locked"}) from error
            raise BridgeError(
                "DB_ERROR",
                "无法读取或写入 WorkBuddy 数据库；请确认 WorkBuddy 已启动、数据库未损坏，并用 wb_doctor 检查",
                {"cause": type(error).__name__},
            ) from error

    def cwd(self, task_id):
        try:
            return self.state / "tasks" / str(uuid.UUID(task_id))
        except (TypeError, ValueError):
            raise BridgeError("INVALID_ARGUMENT", "任务 ID 格式无效") from None

    def drift_reason(self, row):
        name_ok = isinstance(row["name"], str) and row["name"].startswith(PREFIX)
        try:
            cwds = json.loads(row["cwds"])
            cwd_ok = isinstance(cwds, list) and cwds == [str(self.cwd(row["id"]))]
        except (TypeError, ValueError, BridgeError):
            cwd_ok = False
        if name_ok and cwd_ok:
            return None
        reasons = []
        if not name_ok:
            reasons.append("名称缺少 [WB-MCP] 前缀")
        if not cwd_ok:
            reasons.append("工作目录不是桥接专用目录")
        return "；".join(reasons)

    def owned(self, row):
        return self.drift_reason(row) is None

    def bridge_related(self, row):
        """A task can still look like ours after one of its ownership markers drifted."""
        if isinstance(row["name"], str) and row["name"].startswith(PREFIX):
            return True
        try:
            cwds = json.loads(row["cwds"])
        except (TypeError, ValueError):
            return False
        if not isinstance(cwds, list):
            return False
        root = os.path.normcase(str(self.state / "tasks")) + os.sep
        return any(isinstance(cwd, str) and os.path.normcase(cwd).startswith(root) for cwd in cwds)

    def _observed_spend(self, db, uid, since_ms):
        """Sum credits of bridge-like tasks' runs since since_ms, using runtime credit_json."""
        task_rows = db.execute("SELECT id,name,cwds FROM automations WHERE owner_user_id=?",
                               (uid,)).fetchall()
        total = 0.0
        credited_runs = 0
        for task_row in task_rows:
            if not self.bridge_related(task_row):
                continue
            runs = db.execute("""SELECT automation_id,metadata_json FROM automation_runs
                                 WHERE automation_id=? AND created_at>=?""",
                              (task_row["id"], since_ms)).fetchall()
            for run in runs:
                metadata = parse_json(run["metadata_json"], {}, "metadata_json", [])
                sid = metadata.get("sessionId")
                if not isinstance(sid, str) or not sid:
                    continue
                session = db.execute("""SELECT s.session_settings,u.credit_json
                                        FROM sessions s JOIN automations a ON a.owner_user_id=s.user_id
                                        LEFT JOIN session_usage u ON u.session_id=s.id
                                        WHERE s.id=? AND a.id=? AND s.is_background_automation=1""",
                                     (sid, run["automation_id"])).fetchone()
                if not session:
                    continue
                settings = parse_json(session["session_settings"], {}, "session_settings", [])
                tags = settings.get("conversationTags")
                if not (isinstance(tags, dict) and tags.get("automationId") == run["automation_id"]):
                    continue
                raw_credit = session["credit_json"] if "credit_json" in session.keys() else None
                if not raw_credit:
                    continue
                credits = parse_json(raw_credit, {}, "credit_json", [])
                amounts = [value for value in credits.values()
                           if isinstance(value, (int, float)) and not isinstance(value, bool)]
                if credits and len(amounts) == len(credits):
                    total += float(sum(amounts))
                    credited_runs += 1
        return total, credited_runs

    def budget_status(self, now=None):
        """Observed bridge-task spend for the local day and the optional local limit."""
        report = dict(ok=False, currency="credits", period="local_day", limit=None,
                      spent_today=None, remaining=None, exceeded=False, credited_runs=0,
                      source="bridge_tasks", reason=None)
        try:
            limit = daily_credit_limit()
        except BridgeError as error:
            report["reason"] = error.code
            return report
        report.update(ok=True, limit=limit)
        if limit is None:
            return report
        try:
            with self.connect() as (db, uid):
                spent, credited = self._observed_spend(db, uid, local_day_start_ms(now))
        except BridgeError as error:
            report.update(ok=False, reason=error.code)
            return report
        exceeded = spent >= limit
        report.update(ok=not exceeded, spent_today=round(spent, 6),
                      remaining=round(max(0.0, limit - spent), 6), exceeded=exceeded,
                      credited_runs=credited, reason="BUDGET_EXCEEDED" if exceeded else None)
        return report

    def _enforce_budget(self, db, uid, now=None):
        limit = daily_credit_limit()
        if limit is None:
            return
        spent, credited = self._observed_spend(db, uid, local_day_start_ms(now))
        if spent >= limit:
            raise BridgeError(
                "BUDGET_EXCEEDED",
                "已达到本地每日积分预算上限，拒绝启动新的执行（WorkBuddy 自动到点的任务不受本守卫控制）",
                {"currency": "credits", "period": "local_day", "limit": limit,
                 "spent_today": round(spent, 6), "remaining": 0.0,
                 "credited_runs": credited, "source": "bridge_tasks"},
            )

    def lookup(self, db, uid, task_id, *, include_deleted=False):
        query = "SELECT * FROM automations WHERE id=? AND owner_user_id=?"
        if not include_deleted:
            query += " AND deleted_at IS NULL"
        row = db.execute(query, (task_id, uid)).fetchone()
        if not row:
            raise BridgeError("TASK_NOT_FOUND", "找不到该桥接任务（不存在或已删除）")
        reason = self.drift_reason(row)
        if reason:
            raise BridgeError("TASK_DRIFTED",
                              f"任务已偏离桥接管理范围（{reason}），已停止操作；请先在 WorkBuddy 中检查该任务",
                              {"task_id": task_id, "reason": reason})
        return row

    def summary(self, row):
        drift = self.drift_reason(row)
        return dict(id=row["id"], name=row["name"], status=row["status"],
                    model_id=row["model_id"],
                    thinking=bool(row["model_is_thinking"]) if row["model_id"] else None,
                    reasoning_effort=row["reasoning_effort"], context_window=row["context_window"],
                    schedule_type=row["schedule_type"], scheduled_at=row["scheduled_at"],
                    rrule=row["rrule"], next_run_at=iso(row["next_run_at"]),
                    deleted=row["deleted_at"] is not None, deleted_at=iso(row["deleted_at"]),
                    drifted=drift is not None, drift_reason=drift)

    def models(self, model_id=None):
        with self.connect():
            choices = catalog(self.profile)
        if model_id is not None:
            key = re.sub(r"\s+", "-", model_id.strip().lower())
            if key not in choices:
                raise BridgeError("MODEL_UNKNOWN", "模型不在当前定时任务清单中",
                                  {"model_id": model_id, "available": sorted(choices)})
            return dict(choices[key], bridge_defaults=TASK_DEFAULTS.copy())
        return {"models": list(choices.values()), "bridge_defaults": TASK_DEFAULTS.copy()}

    def listable(self, row, include_deleted=False, include_drifted=False):
        if row["deleted_at"] is not None and not include_deleted:
            return False
        if self.drift_reason(row) is None:
            return True
        return include_drifted and self.bridge_related(row)

    def list(self, limit=50, cursor=None, include_deleted=False, include_drifted=False):
        """One page of bridge tasks. Flags expose soft-deleted and drifted bridge-like tasks."""
        if not 1 <= limit <= 200:
            raise BridgeError("INVALID_ARGUMENT", "limit 必须在 1–200 之间")
        after = decode_cursor(cursor) if cursor is not None else None
        base = f"SELECT {LIST_COLUMNS} FROM automations WHERE owner_user_id=?"
        with self.connect() as (db, uid):
            rows = db.execute(base + " ORDER BY created_at DESC, id DESC", (uid,)).fetchall()
            visible = [row for row in rows if self.listable(row, include_deleted, include_drifted)]
            count = len(visible)
            if after is not None:
                created_at, last_id = after
                visible = [row for row in visible
                           if (row["created_at"], str(row["id"])) < (created_at, last_id)]
            page = visible[:limit]
            next_cursor = (encode_position(page[-1]["created_at"], page[-1]["id"])
                           if page and len(visible) > limit else None)
            tasks = [self.summary(row) for row in page]
        return dict(version=VERSION, writable=self.write, tasks=tasks, count=count, next_cursor=next_cursor)

    def doctor(self, deep=False, redact=False):
        """Report what the bridge needs instead of raising. Only an unreadable DB is fatal."""
        report: dict[str, Any] = {
            "ok": False,
            "redacted": bool(redact),
            "profile": {"path": str(self.profile), "exists": self.profile.is_dir()},
            "version": {"expected": VERSION, "actual": None, "ok": False, "verified": False},
            "schema": {"ok": False, "tables": {}},
            "triggers": {"ok": False, "names": []},
            "account": {"ok": False, "user_id": None, "profile_dirs": 0},
            "models": {"ok": False, "count": 0},
            "tasks": {"owned": 0, "active": 0, "paused": 0,
                      "drifted": 0, "drifted_active": 0, "drifted_tasks": []},
            "backups": {"count": 0, "latest": None, "latest_age_seconds": None},
            "budget": {"ok": False, "currency": "credits", "period": "local_day", "limit": None,
                       "spent_today": None, "remaining": None, "exceeded": False,
                       "credited_runs": 0, "source": "bridge_tasks", "reason": None},
            "write": self.write,
            "database": {"ok": False, "quick_check": None},
        }
        try:
            launch = json.loads((self.profile / "last-launch.json").read_text("utf-8-sig"))
        except (OSError, ValueError):
            launch = None
        version = launch.get("version") if isinstance(launch, dict) else None
        if isinstance(version, str) and version.strip():
            report["version"]["actual"] = version
            report["version"]["ok"] = True
            report["version"]["verified"] = version in VERIFIED_VERSIONS
        else:
            report["version"]["reason"] = "PROFILE_NOT_FOUND"
        directory = self.state / "backups"
        files = sorted(directory.glob("before-*.db"), key=lambda path: path.name) if directory.is_dir() else []
        report["backups"]["count"] = len(files)
        if files:
            newest = files[-1]
            report["backups"]["latest"] = newest.name
            try:
                report["backups"]["latest_age_seconds"] = max(0, int(time.time() - newest.stat().st_mtime))
            except OSError:
                pass
        try:
            report["models"].update(ok=True, count=len(catalog(self.profile)))
            # A catalog can parse while the configured bridge defaults are no longer available
            # for the preferred model; doctor.ok must not hide that write-time failure.
            try:
                resolve(self.profile)
            except BridgeError as error:
                report["models"].update(ok=False, reason=error.code)
        except BridgeError as error:
            report["models"]["reason"] = error.code
        except Exception:  # A diagnostic probe must not abort the rest of the report.
            report["models"]["reason"] = "MODEL_CATALOG_UNAVAILABLE"
        try:
            with closing(sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True, timeout=3,
                                     isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                tables = {}
                for table, expected in SCHEMA.items():
                    row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                                     (table,)).fetchone()
                    actual = hashlib.sha256(row[0].encode()).hexdigest() if row and row[0] else None
                    exact = actual == expected
                    entry: dict[str, Any] = {"ok": exact, "actual": actual, "expected": expected,
                                             "mode": "verified" if exact else None}
                    if not exact:
                        try:
                            check_table_columns(db, table)
                        except BridgeError as error:
                            entry.update(ok=False, mode="incompatible", reason=error.message)
                        else:
                            entry.update(ok=True, mode="compatible")
                    tables[table] = entry
                report["schema"]["tables"] = tables
                report["schema"]["ok"] = all(check["ok"] for check in tables.values())
                for table in DEPENDENCY_TABLES:
                    try:
                        check_table_columns(db, table)
                    except BridgeError as error:
                        report["schema"]["ok"] = False
                        report["schema"]["reason"] = error.message
                        break
                trigger_rows = db.execute("""SELECT name FROM sqlite_master WHERE type='trigger'
                                              AND tbl_name='automations'""").fetchall()
                report["triggers"]["names"] = [row[0] for row in trigger_rows]
                report["triggers"]["ok"] = not trigger_rows
                ids = db.execute("""SELECT user_id FROM sessions WHERE user_id <> ''
                                    UNION SELECT user_id FROM spaces WHERE user_id <> ''""").fetchall()
                dirs = list(self.profile.glob("user-*-personal"))
                report["account"]["profile_dirs"] = len(dirs)
                uid = str(ids[0][0]) if len(ids) == 1 else None
                report["account"]["user_id"] = uid
                report["account"]["ok"] = bool(uid and len(dirs) == 1
                                               and dirs[0].name == f"user-{uid}-personal")
                if report["account"]["ok"]:
                    rows = db.execute("""SELECT id,name,status,cwds FROM automations WHERE owner_user_id=?
                                         AND deleted_at IS NULL""", (uid,)).fetchall()
                    owned = [row for row in rows if self.owned(row)]
                    drifted = sorted((row for row in rows
                                      if not self.owned(row) and self.bridge_related(row)),
                                     key=lambda row: str(row["id"]))
                    report["tasks"] = {"owned": len(owned),
                                       "active": sum(1 for row in owned if row["status"] == "ACTIVE"),
                                       "paused": sum(1 for row in owned if row["status"] == "PAUSED"),
                                       "drifted": len(drifted),
                                       "drifted_active": sum(1 for row in drifted
                                                             if row["status"] == "ACTIVE"),
                                       "drifted_tasks": [
                                           {"id": row["id"], "name": row["name"], "status": row["status"],
                                            "reason": self.drift_reason(row)}
                                           for row in drifted
                                       ]}
                report["database"]["ok"] = True
                if deep:
                    qc_rows = db.execute("PRAGMA quick_check").fetchall()
                    report["database"]["quick_check"] = qc_rows[0][0] if qc_rows else None
                    report["database"]["ok"] = len(qc_rows) == 1 and qc_rows[0][0] == "ok"
        except (OSError, sqlite3.Error) as error:
            report["database"]["reason"] = type(error).__name__
        try:
            report["budget"] = self.budget_status()
        except BridgeError as error:
            report["budget"]["reason"] = error.code
        if redact:
            report["profile"]["path"] = "<redacted>"
            if report["account"]["user_id"] is not None:
                report["account"]["user_id"] = "<redacted>"
            for task in report["tasks"]["drifted_tasks"]:
                task["id"] = "<redacted>"
                task["name"] = "<redacted>"
            if report["backups"]["latest"] is not None:
                report["backups"]["latest"] = "<redacted>"
        checks = ("version", "schema", "triggers", "account", "models", "database", "budget")
        report["ok"] = all(report[name]["ok"] for name in checks)
        return report

    def get(self, task_id, run_id=None, offset=0, runs_limit=1, include_output=False,
            page_size=PAGE, include_evidence=True, runs_cursor=None, include_deleted=False):
        with self.connect() as (db, uid):
            row = self.lookup(db, uid, task_id, include_deleted=include_deleted)
            runs, next_cursor = run_history_page(db, task_id, run_id, offset, runs_limit=runs_limit,
                                                 include_output=include_output, page_size=page_size,
                                                 include_evidence=include_evidence,
                                                 runs_cursor=runs_cursor)
            return dict(**self.summary(row), prompt=row["prompt"], cwd=str(self.cwd(task_id)),
                        runs=runs, next_runs_cursor=next_cursor)

    def create(self, name, prompt, when, repeat="once", model_id=None, thinking=None,
               reasoning_effort=None, context_window=None, task_id=None):
        check_name(name)
        check_prompt(prompt)
        kind, at, rule = schedule(when, repeat)
        model = resolve(self.profile, model_id, thinking, reasoning_effort, context_window)
        if task_id is None:
            task_id = str(uuid.uuid4())
        else:
            try:
                task_id = str(uuid.UUID(task_id))
            except (TypeError, ValueError):
                raise BridgeError("INVALID_ARGUMENT", "task_id 必须是 UUID") from None
        cwd = self.cwd(task_id)
        made = False
        try:
            # Create the folder only after the row is staged so a rejected insert leaves nothing
            # behind, and drop the folder again if the commit itself fails.
            with self.connect(True) as (db, uid):
                existing = db.execute("""SELECT * FROM automations WHERE id=? AND owner_user_id=?""",
                                      (task_id, uid)).fetchone()
                if existing:
                    # A retry after a timeout must not create a second task: replay the first
                    # only when every requested field matches, otherwise the ID is taken.
                    if existing["deleted_at"] is not None or not self.owned(existing):
                        raise BridgeError("INVALID_ARGUMENT", "task_id 已被其他任务占用")
                    same_model = (
                        existing["model_id"], bool(existing["model_is_thinking"]),
                        existing["reasoning_effort"], existing["context_window"],
                    ) == (model[0], bool(model[1]), model[2], model[3])
                    same = (existing["name"] == PREFIX + name.strip() and existing["prompt"] == prompt
                            and existing["status"] == "PAUSED" and existing["schedule_type"] == kind
                            and existing["scheduled_at"] == at and existing["rrule"] == rule and same_model)
                    if not same:
                        raise BridgeError("INVALID_ARGUMENT", "task_id 已被不同的任务占用，请换一个 UUID")
                    return dict(**self.summary(existing), idempotent=True)
                now = now_ms()
                db.execute("""INSERT INTO automations
                        (id,name,prompt,status,schedule_type,scheduled_at,rrule,cwds,workspace_scope,
                         permission_mode,owner_user_id,owner_status,created_at,updated_at,
                         model_id,model_is_thinking,reasoning_effort,context_window)
                        VALUES (?,?,?,'PAUSED',?,?,?,?,'task','default',?,'confirmed',?,?,?,?,?,?)""",
                           (task_id, PREFIX + name.strip(), prompt, kind, at, rule,
                            json.dumps([str(cwd)], ensure_ascii=False), uid, now, now, *model))
                try:
                    cwd.mkdir(parents=True, exist_ok=False)
                except FileExistsError:
                    raise BridgeError("INVALID_ARGUMENT",
                                      "任务工作目录已存在，请使用新的 task_id 或先清理残留目录") from None
                made = True
                return self.summary(self.lookup(db, uid, task_id))
        except BaseException:
            if made:
                try:
                    cwd.rmdir()
                except OSError:
                    pass
            raise

    def change(self, task_id, action, *, model=None):
        if action not in ("enable", "pause", "delete", "configure"):
            raise BridgeError("INVALID_ARGUMENT", "不支持的操作")
        if action == "configure":
            if not model or not model.get("model_id"):
                raise BridgeError("INVALID_ARGUMENT", "更换模型需要 model_id")
            settings = resolve(self.profile, **model)
        with self.connect(True) as (db, uid):
            row = self.lookup(db, uid, task_id)
            running = db.execute("""SELECT 1 FROM automation_runtime_state WHERE automation_id=? AND running=1
                                    UNION SELECT 1 FROM automation_runs WHERE automation_id=?
                                    AND status IN ('QUEUED','IN_PROGRESS')""", (task_id, task_id)).fetchone()
            if running:
                raise BusyError("任务排队或运行中，请稍后操作", details={"cause": "task_running"})
            if action == "configure":
                if row["status"] != "PAUSED":
                    raise BridgeError("TASK_STATE", "更改模型参数前请先暂停任务")
                db.execute("""UPDATE automations SET model_id=?,model_is_thinking=?,reasoning_effort=?,
                              context_window=?,updated_at=? WHERE id=? AND owner_user_id=? AND deleted_at IS NULL""",
                           (*settings, now_ms(), task_id, uid))
                return self.summary(self.lookup(db, uid, task_id))
            if action == "enable" and (row["permission_mode"] != "default" or row["push_to_wechat"]
                                       or row["push_to_wecom_bot"] or not self.cwd(task_id).is_dir()):
                raise BridgeError("TASK_STATE", "任务权限、推送或工作目录已改变，拒绝启用")
            if action == "delete" and row["status"] != "PAUSED":
                raise BridgeError("TASK_STATE", "请先暂停任务")
            enabled = action == "enable"
            if enabled:
                check_stored(self.profile, row)
            if enabled and row["status"] == "ACTIVE":
                return self.summary(row)
            if enabled:
                self._enforce_budget(db, uid)
            due = next_time(row) if enabled else None
            now = now_ms()
            db.execute("""UPDATE automations SET status=?,next_run_at=?,updated_at=?,deleted_at=?
                          WHERE id=? AND owner_user_id=? AND deleted_at IS NULL""",
                       ("ACTIVE" if enabled else "PAUSED", due, now, now if action == "delete" else None,
                        task_id, uid))
            if action == "delete":
                return dict(id=task_id, deleted=True)
            return self.summary(self.lookup(db, uid, task_id))

    def update(self, task_id, *, name=None, prompt=None, when=None, repeat=None):
        """Change the text or schedule of a paused task. Model settings stay as they are."""
        if name is None and prompt is None and when is None and repeat is None:
            raise BridgeError("INVALID_ARGUMENT", "至少需要 name、prompt 或 when+repeat 中的一项")
        if (when is None) != (repeat is None):
            raise BridgeError("INVALID_ARGUMENT", "修改排期需要同时提供 when 和 repeat")
        if name is not None:
            check_name(name)
        if prompt is not None:
            check_prompt(prompt)
        kind, at, rule = schedule(when, repeat) if when is not None else (None, None, None)
        with self.connect(True) as (db, uid):
            row = self.lookup(db, uid, task_id)
            running = db.execute("""SELECT 1 FROM automation_runtime_state WHERE automation_id=? AND running=1
                                    UNION SELECT 1 FROM automation_runs WHERE automation_id=?
                                    AND status IN ('QUEUED','IN_PROGRESS')""", (task_id, task_id)).fetchone()
            if running:
                raise BusyError("任务排队或运行中，请稍后操作", details={"cause": "task_running"})
            if row["status"] != "PAUSED":
                raise BridgeError("TASK_STATE", "修改任务前请先暂停")
            columns: dict[str, Any] = {"updated_at": now_ms(), "next_run_at": None}
            if name is not None:
                columns["name"] = PREFIX + name.strip()
            if prompt is not None:
                columns["prompt"] = prompt
            if when is not None:
                columns["schedule_type"] = kind
                columns["scheduled_at"] = at
                columns["rrule"] = rule
            placeholders = ",".join(f"{column}=?" for column in columns)
            db.execute(f"UPDATE automations SET {placeholders} WHERE id=? AND owner_user_id=? "
                       "AND deleted_at IS NULL", (*columns.values(), task_id, uid))
            return self.summary(self.lookup(db, uid, task_id))

    def run_once(self, task_id):
        """Ask WorkBuddy for one immediate run by making the task due now."""
        with self.connect(True) as (db, uid):
            row = self.lookup(db, uid, task_id)
            if row["status"] != "ACTIVE":
                raise BridgeError("TASK_STATE", "立即执行需要任务处于 ACTIVE，请先 wb_enable")
            running = db.execute("""SELECT 1 FROM automation_runtime_state WHERE automation_id=? AND running=1
                                    UNION SELECT 1 FROM automation_runs WHERE automation_id=?
                                    AND status IN ('QUEUED','IN_PROGRESS')""", (task_id, task_id)).fetchone()
            if running:
                raise BusyError("任务已在排队或运行中", details={"cause": "task_running"})
            if (row["permission_mode"] != "default" or row["push_to_wechat"]
                    or row["push_to_wecom_bot"] or not self.cwd(task_id).is_dir()):
                raise BridgeError("TASK_STATE", "任务权限、推送或工作目录已改变，拒绝执行")
            check_stored(self.profile, row)
            self._enforce_budget(db, uid)
            previous = db.execute("""SELECT thread_id AS run_id FROM automation_runs WHERE automation_id=?
                                     ORDER BY created_at DESC, thread_id DESC LIMIT 1""", (task_id,)).fetchone()
            previous_next = iso(row["next_run_at"])
            now = now_ms()
            db.execute("""UPDATE automations SET next_run_at=?,updated_at=? WHERE id=? AND owner_user_id=?
                          AND deleted_at IS NULL""", (now, now, task_id, uid))
            return dict(**self.summary(self.lookup(db, uid, task_id)),
                        baseline_run_id=previous["run_id"] if previous else None,
                        previous_next_run_at=previous_next, triggered_at_ms=now)

    def wait(self, task_id, after_run_id=None, timeout_seconds=60, *,
             after_created_at_ms=None, cancel_event=None):
        """Wait for a newer run to finish; cancel_event lets a cancelled MCP request stop polling."""
        if type(timeout_seconds) is not int or not 0 <= timeout_seconds <= 600:
            raise BridgeError("INVALID_ARGUMENT", "timeout_seconds 必须是 0–600 的整数")
        if after_created_at_ms is not None and (
                type(after_created_at_ms) is not int or after_created_at_ms < 0):
            raise BridgeError("INVALID_ARGUMENT", "after_created_at_ms 必须是非负整数")
        started = time.monotonic()
        deadline = started + timeout_seconds
        baseline_created_at = None
        with self.connect() as (db, uid):
            self.lookup(db, uid, task_id)
            if after_run_id is not None:
                baseline = db.execute("""SELECT created_at FROM automation_runs
                                         WHERE automation_id=? AND thread_id=?""",
                                      (task_id, after_run_id)).fetchone()
                if not baseline:
                    raise BridgeError("RUN_NOT_FOUND", "该任务下没有 after_run_id 指定的运行记录",
                                      {"task_id": task_id, "after_run_id": after_run_id})
                baseline_created_at = baseline["created_at"]
        conditions = []
        params: list[Any] = [task_id]
        if after_run_id is not None:
            conditions.append("(created_at > ? OR (created_at = ? AND thread_id > ?))")
            params += [baseline_created_at, baseline_created_at, after_run_id]
        if after_created_at_ms is not None:
            conditions.append("created_at >= ?")
            params.append(after_created_at_ms)
        newer = (" AND " + " AND ".join(conditions)) if conditions else ""
        query = f"""SELECT thread_id AS run_id, status, result_success, created_at
                    FROM automation_runs WHERE automation_id=? {newer}"""
        while True:
            with self.connect() as (db, uid):
                self.lookup(db, uid, task_id)
                finished_row = db.execute(query + """ AND result_success IS NOT NULL
                                                       AND status NOT IN ('QUEUED','IN_PROGRESS')
                                                       ORDER BY created_at DESC, thread_id DESC LIMIT 1""",
                                          params).fetchone()
                candidate = finished_row or db.execute(query + " ORDER BY created_at DESC, thread_id DESC LIMIT 1",
                                                       params).fetchone()
            elapsed = round(time.monotonic() - started, 3)
            if finished_row or time.monotonic() >= deadline:
                run = None
                if candidate:
                    detail = self.get(task_id, candidate["run_id"], include_output=False)
                    run = detail["runs"][0] if detail["runs"] else None
                finished = finished_row is not None and run is not None
                return dict(task_id=task_id, baseline_run_id=after_run_id,
                            found=run is not None, finished=finished, timed_out=not finished,
                            elapsed_seconds=elapsed, run=run,
                            after_created_at_ms=after_created_at_ms)
            delay = min(1.0, max(0.0, deadline - time.monotonic()))
            if cancel_event is not None:
                if cancel_event.wait(delay):
                    return dict(task_id=task_id, baseline_run_id=after_run_id,
                                found=False, finished=False, timed_out=True,
                                elapsed_seconds=round(time.monotonic() - started, 3), run=None,
                                after_created_at_ms=after_created_at_ms)
            else:
                time.sleep(delay)
