"""Structured output models. FastMCP derives each tool's outputSchema from these."""
from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(protected_namespaces=(), extra="ignore", populate_by_name=True)


class RuntimeInfo(_Model):
    model_id: str | None = None
    thought_level: str | None = None
    context_window: int | None = None
    used: int | None = None
    capacity: int | None = None
    used_credits: float | None = None


class RunInfo(_Model):
    run_id: str
    status: str | None = None
    result_success: int | None = None
    created_at: int | None = None
    updated_at: int | None = None
    failure_code: str | None = None
    reason_code: str | None = None
    kind: str | None = None
    subrun_count: int = 0
    output_chars: int = 0
    output: str | None = None
    truncated: bool = False
    next_offset: int | None = None
    evidence: str | None = None
    evidence_chars: int | None = None
    evidence_truncated: bool = False
    runtime: RuntimeInfo | None = None
    parse_errors: list[str] | None = None


class TaskSummary(_Model):
    id: str
    name: str
    status: str | None = None
    model_id: str | None = None
    thinking: bool | None = None
    reasoning_effort: str | None = None
    context_window: int | None = None
    schedule_type: str | None = None
    scheduled_at: str | None = None
    rrule: str | None = None
    next_run_at: str | None = None
    deleted: bool = False
    deleted_at: str | None = None
    drifted: bool = False
    drift_reason: str | None = None


class TaskDetail(TaskSummary):
    prompt: str = ""
    cwd: str = ""
    runs: list[RunInfo] = Field(default_factory=list)
    next_runs_cursor: str | None = None


class CreateResult(TaskSummary):
    idempotent: bool = False


class RunOnceResult(TaskSummary):
    baseline_run_id: str | None = None
    previous_next_run_at: str | None = None
    triggered_at_ms: int | None = None


class WaitResult(_Model):
    task_id: str
    baseline_run_id: str | None = None
    after_created_at_ms: int | None = None
    found: bool = False
    finished: bool = False
    timed_out: bool = False
    elapsed_seconds: float = 0.0
    run: RunInfo | None = None


class DeleteResult(_Model):
    id: str
    deleted: bool


class ListResult(_Model):
    version: str
    writable: bool
    tasks: list[TaskSummary] = Field(default_factory=list)
    count: int = 0
    next_cursor: str | None = None


class VersionCheck(_Model):
    expected: str = ""
    actual: str | None = None
    ok: bool = False
    verified: bool = False
    reason: str | None = None


class TableCheck(_Model):
    ok: bool = False
    actual: str | None = None
    expected: str = ""
    mode: str | None = None
    reason: str | None = None


class SchemaCheck(_Model):
    ok: bool = False
    tables: dict[str, TableCheck] = Field(default_factory=dict)
    reason: str | None = None


class TriggerCheck(_Model):
    ok: bool = False
    names: list[str] = Field(default_factory=list)


class AccountCheck(_Model):
    ok: bool = False
    user_id: str | None = None
    profile_dirs: int = 0
    reason: str | None = None


class ProfileCheck(_Model):
    path: str = ""
    exists: bool = False


class ModelCheck(_Model):
    ok: bool = False
    count: int = 0
    reason: str | None = None


class DriftedTask(_Model):
    id: str
    name: str = ""
    status: str | None = None
    reason: str = ""


class TaskCounts(_Model):
    owned: int = 0
    active: int = 0
    paused: int = 0
    drifted: int = 0
    drifted_active: int = 0
    drifted_tasks: list[DriftedTask] = Field(default_factory=list)


class BackupCheck(_Model):
    count: int = 0
    latest: str | None = None
    latest_age_seconds: int | None = None


class BudgetCheck(_Model):
    ok: bool = False
    currency: str = "credits"
    period: str = "local_day"
    limit: float | None = None
    spent_today: float | None = None
    remaining: float | None = None
    exceeded: bool = False
    credited_runs: int = 0
    source: str = "bridge_tasks"
    reason: str | None = None


class DatabaseCheck(_Model):
    ok: bool = False
    quick_check: str | None = None
    reason: str | None = None


class DoctorResult(_Model):
    ok: bool = False
    redacted: bool = False
    profile: ProfileCheck = Field(default_factory=ProfileCheck)
    version: VersionCheck = Field(default_factory=VersionCheck)
    schema_: SchemaCheck = Field(default_factory=SchemaCheck, alias="schema")
    triggers: TriggerCheck = Field(default_factory=TriggerCheck)
    account: AccountCheck = Field(default_factory=AccountCheck)
    models: ModelCheck = Field(default_factory=ModelCheck)
    tasks: TaskCounts = Field(default_factory=TaskCounts)
    backups: BackupCheck = Field(default_factory=BackupCheck)
    budget: BudgetCheck = Field(default_factory=BudgetCheck)
    write: bool = False
    database: DatabaseCheck = Field(default_factory=DatabaseCheck)


__all__ = [
    "AccountCheck", "BackupCheck", "BudgetCheck", "CreateResult", "DatabaseCheck", "DeleteResult", "DoctorResult",
    "DriftedTask",
    "ListResult", "ModelCheck", "ProfileCheck", "RunInfo", "RunOnceResult", "RuntimeInfo", "SchemaCheck",
    "TableCheck", "TaskCounts", "TaskDetail", "TaskSummary", "TriggerCheck", "VersionCheck",
    "WaitResult",
]
