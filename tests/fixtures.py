"""Minimal synthetic schema for offline tests. No WorkBuddy installation needed."""
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from workbuddy_mcp.tasks import SCHEMA, VERSION, Tasks, check_schema

# Only columns touched by the bridge. The production schema hashes stay in schema.py.
TABLES = {
    "automations": """CREATE TABLE automations (
        id TEXT PRIMARY KEY, name TEXT, prompt TEXT, status TEXT, schedule_type TEXT,
        scheduled_at TEXT, rrule TEXT, cwds TEXT, workspace_scope TEXT, permission_mode TEXT,
        owner_user_id TEXT, owner_status TEXT, created_at INTEGER, updated_at INTEGER,
        model_id TEXT, model_is_thinking INTEGER, reasoning_effort TEXT, context_window INTEGER,
        next_run_at INTEGER, deleted_at INTEGER, push_to_wechat INTEGER DEFAULT 0,
        push_to_wecom_bot INTEGER DEFAULT 0)""",
    "automation_runs": """CREATE TABLE automation_runs (
        thread_id TEXT PRIMARY KEY, automation_id TEXT, status TEXT, result_success INTEGER,
        failure_code TEXT, reason_code TEXT, runs_json TEXT, metadata_json TEXT,
        created_at INTEGER, updated_at INTEGER)""",
    "automation_runtime_state": """CREATE TABLE automation_runtime_state (
        automation_id TEXT PRIMARY KEY, running INTEGER)""",
}
TEST_HASHES = {name: hashlib.sha256(sql.encode()).hexdigest() for name, sql in TABLES.items()}


def model_fixture(root, sizes=(300000, 600000, 1000000)):
    directory = root / "product-snapshots"
    directory.mkdir(exist_ok=True)
    deep = dict(id="deepseek-v4.1-flash", supportsReasoning=True, onlyReasoning=True,
                reasoning=dict(supportedEfforts=["low", "high", "max"], canDisableThinking=True),
                maxInputTokens=1000000, contextWindow=dict(supportedLengths=sizes, defaultLength=300000))
    optional = dict(deep, id="switchable", onlyReasoning=False)
    agent = dict(tags=["default", "cli"], models=[deep["id"], optional["id"], "auto"])
    cfg = dict(agents=[agent], models=[deep, optional, dict(id="auto"), dict(deep, id="excluded")])
    (directory / "acc-product-config-test.json").write_text(json.dumps(cfg))


class BridgeCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="wb-mcp-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tasks = Tasks(self.root, self.root / "state", write=True)
        self.uid = str(uuid.uuid4())
        (self.root / f"user-{self.uid}-personal").mkdir()
        (self.root / "last-launch.json").write_text(json.dumps({"version": VERSION}))
        self.db = sqlite3.connect(self.tasks.db_path, isolation_level=None)
        self.addCleanup(self.db.close)
        backup = os.environ.get("WB_TEST_SCHEMA_DB")
        if backup:
            # Opt in with a static snapshot. Never copy records or execute unchecked SQL.
            uri = Path(backup).resolve().as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as source:
                check_schema(source)
                for table in SCHEMA:
                    sql = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                                         (table,)).fetchone()[0]
                    self.db.execute(sql)
        else:
            self.assertEqual(SCHEMA.keys(), TABLES.keys())
            schema = patch.dict(SCHEMA, TEST_HASHES)
            schema.start()
            self.addCleanup(schema.stop)
            for sql in TABLES.values():
                self.db.execute(sql)
        self.db.executescript("""
            CREATE TABLE sessions(user_id TEXT, id TEXT, model TEXT, thought_level TEXT,
                context_window INTEGER, session_settings TEXT, is_background_automation INTEGER);
            CREATE TABLE spaces(user_id TEXT);
            CREATE TABLE session_usage(session_id TEXT, used INTEGER, size INTEGER, credit_json TEXT);
        """)
        self.db.execute("INSERT INTO sessions(user_id) VALUES(?)", (self.uid,))
        self.when = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        model_fixture(self.root)
