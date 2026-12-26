"""Guardrails and behavior of the SQLite task adapter."""
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from workbuddy_mcp.errors import BridgeError, BusyError, ReadOnlyError, error_payload
from workbuddy_mcp.models import task_defaults_from_env
from workbuddy_mcp.tasks import VERSION, Tasks, check_schema, is_busy_error, prune_backups, schedule
from .fixtures import BridgeCase, TABLES, model_fixture


class BridgeTests(BridgeCase):
    def test_backup_is_checked_and_precedes_each_write(self):
        row = self.tasks.create("备份", "OK", self.when)
        self.tasks.change(row["id"], "enable")
        backups = list((self.tasks.state / "backups").glob("*.db"))
        self.assertEqual(len(backups), 2)
        counts = []
        for path in backups:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                check_schema(db)
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
                counts.append(db.execute("SELECT count(*) FROM automations").fetchone()[0])
                if counts[-1]:
                    self.assertEqual(db.execute("SELECT status FROM automations").fetchone(), ("PAUSED",))
        # The first snapshot predates the insert, the second one predates the enable.
        self.assertEqual(sorted(counts), [0, 1])
        self.assertIsNone(self.tasks.backup)

    def test_unverified_version_is_diagnostic_and_trigger_stops_writes(self):
        launch = self.root / "last-launch.json"
        launch.write_text(json.dumps({"version": "9.9.9"}))
        created = self.tasks.create("版本", "OK", self.when)
        self.assertEqual(created["status"], "PAUSED")
        report = self.tasks.doctor()
        self.assertEqual(report["version"]["actual"], "9.9.9")
        self.assertTrue(report["version"]["ok"])
        self.assertFalse(report["version"]["verified"])
        self.assertTrue(report["schema"]["ok"])
        self.assertTrue(report["ok"])
        self.db.execute("CREATE TRIGGER unexpected AFTER INSERT ON automations BEGIN SELECT 1; END")
        with self.assertRaisesRegex(ValueError, "触发器"):
            self.tasks.create("触发器", "OK", self.when)
        self.assertEqual(self.db.execute("SELECT count(*) FROM automations").fetchone(), (1,))

    def test_runtime_requires_matching_background_session(self):
        tid = self.tasks.create("运行参数", "OK", self.when)["id"]
        meta = json.dumps({"sessionId": "session", "runKind": "scheduled"})
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,metadata_json,created_at,updated_at)
            VALUES('run',?,'ACCEPTED','[]',?,1,2)""", (tid, meta))
        self.db.execute("""UPDATE sessions SET id='session',model='actual',thought_level='high',
                           context_window=600000,is_background_automation=1,session_settings=?""",
                        (json.dumps({"conversationTags": {"automationId": tid}}),))
        self.db.execute("INSERT INTO session_usage(session_id,used,size) VALUES('session',123,600000)")
        result = self.tasks.get(tid)
        self.assertEqual(result["reasoning_effort"], "max")
        self.assertEqual(result["runs"][0]["runtime"], dict(
            model_id="actual", thought_level="high", context_window=600000, used=123, capacity=600000))
        self.db.execute("UPDATE sessions SET is_background_automation=0")
        self.assertNotIn("runtime", self.tasks.get(tid)["runs"][0])
        self.db.execute("UPDATE sessions SET is_background_automation=1, session_settings='{}'")
        self.assertNotIn("runtime", self.tasks.get(tid)["runs"][0])

    def test_one_shot(self):
        row = self.tasks.create("中文 '", "只回复 OK", self.when)
        tid = row["id"]
        self.assertIsNone(row["next_run_at"])
        self.assertEqual(self.tasks.change(tid, "enable")["next_run_at"], row["scheduled_at"])
        self.assertEqual(self.tasks.change(tid, "enable")["next_run_at"], row["scheduled_at"])
        with self.assertRaises(ValueError):
            self.tasks.change(tid, "delete")
        self.tasks.change(tid, "pause")
        self.tasks.change(tid, "delete")
        self.assertEqual(self.tasks.list()["tasks"], [])
        with self.assertRaises(ValueError):
            self.tasks.get(tid)

    def test_repeat(self):
        for repeat in ("daily", "weekdays", "TU", "SU"):
            with self.subTest(repeat=repeat):
                row = self.tasks.create("测试", "OK", "09:15", repeat)
                scheduled = self.tasks.change(row["id"], "enable")
                dt = datetime.fromisoformat(scheduled["next_run_at"].replace("Z", "+00:00")).astimezone()
                self.assertGreater(dt, datetime.now().astimezone())
                self.assertEqual((dt.hour, dt.minute), (9, 15))
                self.assertIn(dt.weekday(), {"daily": range(7), "weekdays": range(5), "TU": [1], "SU": [6]}[repeat])

    def test_bad_time(self):
        for when, repeat in (("2000-01-01T00:00:00Z", "once"), ("2099-01-01T08:00", "once"),
                             ("10:00", "not-a-rule"), ("25:01", "daily"), ("10:75", "MO")):
            with self.assertRaises(ValueError):
                schedule(when, repeat)

    def test_malformed_schedule_time_is_structured(self):
        for when in ("not-a-date", "2026-13-40T99:99:99Z", "", "09:00"):
            with self.subTest(when=when):
                with self.assertRaises(BridgeError) as caught:
                    schedule(when, "once")
                self.assertEqual(caught.exception.code, "INVALID_SCHEDULE")
        with self.assertRaises(BridgeError) as caught:
            schedule(None, "once")
        self.assertEqual(caught.exception.code, "INVALID_SCHEDULE")
        tid = self.tasks.create("坏时间", "OK", self.when)["id"]
        self.db.execute("UPDATE automations SET scheduled_at='not-a-date' WHERE id=?", (tid,))
        with self.assertRaises(BridgeError) as caught:
            self.tasks.change(tid, "enable")
        self.assertEqual(caught.exception.code, "INVALID_SCHEDULE")

    def test_unparsable_rrule_is_reported_not_raised_as_keyerror(self):
        tid = self.tasks.create("规则", "OK", self.when)["id"]
        for rrule in ("FREQ=DAILY;INTERVAL=1", "FREQ=DAILY;BYHOUR=9",
                      "FREQ=DAILY;BYHOUR=9;BYMINUTE=0;NOVALUE", "FREQ=DAILY;BYHOUR=99;BYMINUTE=0",
                      "FREQ=WEEKLY;BYDAY=XX;BYHOUR=9;BYMINUTE=0", "FREQ=WEEKLY;BYDAY=MO,XX;BYHOUR=9;BYMINUTE=0",
                      ""):
            with self.subTest(rrule=rrule):
                self.db.execute("UPDATE automations SET status='PAUSED',next_run_at=NULL,"
                                "schedule_type='recurring',rrule=? WHERE id=?", (rrule, tid))
                with self.assertRaisesRegex(ValueError, "排期规则"):
                    self.tasks.change(tid, "enable")
        self.assertEqual(self.tasks.list()["tasks"][0]["status"], "PAUSED")

    def test_rrule_separator_noise_is_tolerated(self):
        tid = self.tasks.create("规则噪声", "OK", self.when)["id"]
        self.db.execute("UPDATE automations SET schedule_type='recurring',rrule=? WHERE id=?",
                        ("freq=daily;byhour=09;byminute=05;;", tid))
        row = self.tasks.change(tid, "enable")
        dt = datetime.fromisoformat(row["next_run_at"].replace("Z", "+00:00")).astimezone()
        self.assertEqual((dt.hour, dt.minute), (9, 5))

    def test_failed_create_leaves_no_workspace(self):
        with patch.object(Tasks, "lookup", side_effect=RuntimeError("插入后失败")):
            with self.assertRaises(RuntimeError):
                self.tasks.create("孤儿", "OK", self.when)
        self.assertEqual(self.db.execute("SELECT count(*) FROM automations").fetchone(), (0,))
        workspaces = self.tasks.state / "tasks"
        self.assertEqual(list(workspaces.glob("*")) if workspaces.is_dir() else [], [])

    def test_preexisting_workspace_dir_is_structured_and_rolled_back(self):
        tid = str(uuid.uuid4())
        cwd = self.tasks.cwd(tid)
        cwd.mkdir(parents=True)
        with self.assertRaises(BridgeError) as caught:
            self.tasks.create("目录占用", "OK", self.when, task_id=tid)
        self.assertEqual(caught.exception.code, "INVALID_ARGUMENT")
        self.assertEqual(self.tasks.list()["tasks"], [])
        self.assertTrue(cwd.is_dir())

    def test_corrupt_json_degrades_instead_of_failing(self):
        tid = self.tasks.create("损坏记录", "OK", self.when)["id"]
        self.db.execute("""UPDATE sessions SET id='session',model='actual',thought_level='high',
                           context_window=600000,is_background_automation=1,session_settings='{not json'""")
        cases = (("bad-meta", '[{"output":"正文"}]', '{not json', "metadata_json"),
                 ("bad-runs", '{not json', '{"runKind":"scheduled","sessionId":"session"}', "runs_json"),
                 ("bad-settings", '[{"output":"正文"}]', '{"sessionId":"session"}', "session_settings"))
        for key, runs, meta, broken in cases:
            with self.subTest(key=key):
                self.db.execute("""INSERT INTO automation_runs
                    (thread_id,automation_id,status,runs_json,metadata_json,created_at,updated_at)
                    VALUES(?,?,'ACCEPTED',?,?,1,2)""", (key, tid, runs, meta))
                entry = self.tasks.get(tid, key, include_output=True)["runs"][0]
                self.assertEqual(entry["output"], "" if key == "bad-runs" else "正文")
                self.assertEqual(entry["created_at"], 1)
                self.assertIn(broken, entry["parse_errors"])
                self.assertNotIn("runtime", entry)

    def test_every_subrun_output_is_returned(self):
        tid = self.tasks.create("多步", "OK", self.when)["id"]
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('steps',?,'ACCEPTED',?,1,2)""", (tid, json.dumps([
                {"output": None}, {"output": ""}, {"output": "第一步"}, {"output": "第二步"}])))
        page = self.tasks.get(tid, "steps", include_output=True)["runs"][0]
        self.assertEqual(page["subrun_count"], 4)
        self.assertEqual(page["output"], "第一步\n\n第二步")
        self.assertFalse(page["truncated"])
        self.assertIsNone(page["next_offset"])

    def test_paging_spans_all_subrun_output(self):
        tid = self.tasks.create("多步分页", "OK", self.when)["id"]
        joined = "A" * 5000 + "\n\n" + "B" * 5000
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('long',?,'ACCEPTED',?,1,2)""", (tid, json.dumps([
                {"output": "A" * 5000}, {"output": "B" * 5000}])))
        page = self.tasks.get(tid, "long", include_output=True)["runs"][0]
        text = page["output"]
        while page["next_offset"] is not None:
            page = self.tasks.get(tid, "long", page["next_offset"], include_output=True)["runs"][0]
            text += page["output"]
        self.assertEqual(text, joined)

    def test_error_codes_are_stable(self):
        tid = self.tasks.create("编码", "OK", self.when)["id"]
        cases = ((lambda: self.tasks.get(str(uuid.uuid4())), "TASK_NOT_FOUND"),
                 (lambda: self.tasks.create("x" * 81, "OK", self.when), "INVALID_ARGUMENT"),
                 (lambda: self.tasks.create("宽度", "OK", self.when, context_window="7k"), "INVALID_MODEL"),
                 (lambda: self.tasks.get(tid, "missing-run"), "RUN_NOT_FOUND"),
                 (lambda: self.tasks.get(tid, offset=5), "INVALID_ARGUMENT"),
                 (lambda: schedule("2000-01-01T00:00:00Z", "once"), "INVALID_SCHEDULE"))
        for call, code in cases:
            with self.subTest(code=code), self.assertRaises(BridgeError) as caught:
                call()
            self.assertEqual(caught.exception.code, code)
            self.assertTrue(str(caught.exception).startswith(code + ": "))
        with self.assertRaises(BusyError) as busy:
            self.db.execute("INSERT INTO automation_runtime_state(automation_id,running) VALUES(?,1)", (tid,))
            self.tasks.change(tid, "delete")
        self.assertEqual(busy.exception.code, "TASK_BUSY")
        with self.assertRaises(ReadOnlyError) as readonly:
            Tasks(self.root).create("只读", "OK", self.when)
        self.assertEqual(readonly.exception.code, "READ_ONLY")

    def test_database_access_failure_is_structured(self):
        profile = self.root / "broken-profile"
        profile.mkdir()
        (profile / "last-launch.json").write_text(json.dumps({"version": VERSION}))
        uid = str(uuid.uuid4())
        (profile / f"user-{uid}-personal").mkdir()
        broken = Tasks(profile, self.root / "broken-state", write=True)
        with self.assertRaises(BridgeError) as missing:
            broken.list()
        self.assertEqual(missing.exception.code, "DB_ERROR")
        self.assertEqual(missing.exception.details, {"cause": "OperationalError"})
        (profile / "workbuddy.db").write_bytes(b"not a sqlite database")
        with self.assertRaises(BridgeError) as corrupt:
            broken.list()
        self.assertEqual(corrupt.exception.code, "DB_ERROR")
        self.assertEqual(corrupt.exception.details, {"cause": "DatabaseError"})

    def test_old_backups_are_pruned(self):
        directory = self.tasks.state / "backups"
        directory.mkdir(parents=True)
        fake = []
        for n in range(25):
            path = directory / f"before-{n:05d}-{uuid.uuid4().hex[:8]}.db"
            path.write_bytes(b"")
            fake.append(path.name)
        (directory / "keep-me.txt").write_text("not a snapshot", encoding="utf-8")
        self.tasks.create("修剪", "OK", self.when)
        names = sorted(path.name for path in directory.glob("before-*.db"))
        self.assertEqual(len(names), 20)
        self.assertIsNone(self.tasks.backup)
        for n in range(6):
            self.assertEqual(list(directory.glob(f"before-{n:05d}-*.db")), [])
        fresh = sorted(set(names) - set(fake))
        self.assertEqual(len(fresh), 1)
        self.assertRegex(fresh[0], r"^before-\d{13}-[0-9a-f]{8}\.db$")
        with closing(sqlite3.connect((directory / fresh[0]).as_uri() + "?mode=ro", uri=True)) as db:
            check_schema(db)
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
        self.assertTrue((directory / "keep-me.txt").exists())

    def test_update_changes_text_and_schedule(self):
        tid = self.tasks.create("旧标题", "旧提示词", self.when)["id"]
        row = self.tasks.update(tid, name="新标题", prompt="新提示词")
        self.assertEqual(row["name"], "[WB-MCP] 新标题")
        self.assertEqual(self.tasks.get(tid)["prompt"], "新提示词")
        self.assertEqual(row["status"], "PAUSED")
        self.assertIsNone(row["next_run_at"])
        updated = self.tasks.update(tid, when="09:15", repeat="weekdays")
        self.assertEqual(updated["schedule_type"], "recurring")
        self.assertEqual(updated["rrule"], "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=15")
        self.assertEqual(self.tasks.change(tid, "enable")["status"], "ACTIVE")
        with self.assertRaises(BridgeError) as active:
            self.tasks.update(tid, prompt="运行中不能改")
        self.assertEqual(active.exception.code, "TASK_STATE")
        with self.assertRaisesRegex(BridgeError, "至少需要"):
            self.tasks.update(tid)
        with self.assertRaisesRegex(BridgeError, "同时提供"):
            self.tasks.update(tid, when="10:00")
        with self.assertRaisesRegex(BridgeError, "1–80"):
            self.tasks.update(tid, name="x" * 81)
        with self.assertRaises(BridgeError) as missing:
            self.tasks.update(str(uuid.uuid4()), prompt="不存在")
        self.assertEqual(missing.exception.code, "TASK_NOT_FOUND")

    def test_get_output_budget(self):
        tid = self.tasks.create("预算", "OK", self.when)["id"]
        text = "正文" * 2500
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('r1',?,'ACCEPTED',?,1,2)""",
                        (tid, json.dumps([{"output": text, "resultEvidence": "assistant_output"}])))
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('r2',?,'ACCEPTED',?,3,4)""", (tid, json.dumps([{"output": "第二"}])))
        lean = self.tasks.get(tid)
        self.assertEqual(len(lean["runs"]), 1)
        self.assertNotIn("output", lean["runs"][0])
        self.assertEqual(lean["runs"][0]["output_chars"], 2)
        self.assertIn("evidence", lean["runs"][0])
        self.assertIsNone(lean["runs"][0]["evidence"])
        rich = self.tasks.get(tid, include_output=True, page_size=400, runs_limit=2)
        self.assertEqual([run["run_id"] for run in rich["runs"]], ["r2", "r1"])
        self.assertEqual(len(rich["runs"][1]["output"]), 400)
        self.assertTrue(rich["runs"][1]["truncated"])
        self.assertEqual(rich["runs"][1]["next_offset"], 400)
        self.assertEqual(rich["runs"][1]["evidence"], "assistant_output")
        quiet = self.tasks.get(tid, include_evidence=False, include_output=True)
        self.assertNotIn("evidence", quiet["runs"][0])
        for kwargs, message in ((dict(runs_limit=0), "runs_limit"), (dict(runs_limit=6), "runs_limit"),
                                (dict(page_size=100), "page_size"), (dict(page_size=20001), "page_size")):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(BridgeError, message):
                self.tasks.get(tid, **kwargs)
        with self.assertRaisesRegex(BridgeError, "include_output"):
            self.tasks.get(tid, "r1", 400)

    def test_create_is_idempotent_with_task_id(self):
        fixed = str(uuid.uuid4())
        first = self.tasks.create("幂等", "OK", self.when, task_id=fixed)
        self.assertEqual(first["id"], fixed)
        self.assertNotIn("idempotent", first)
        again = self.tasks.create("幂等", "OK", self.when, task_id=fixed)
        self.assertTrue(again["idempotent"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM automations").fetchone(), (1,))
        normalized = self.tasks.create("幂等", "OK", self.when, task_id=fixed,
                                       model_id="DeepSeek V4.1 Flash", reasoning_effort="max",
                                       context_window="1m")
        self.assertTrue(normalized["idempotent"])
        for changed in (dict(model_id="switchable"), dict(reasoning_effort="low"),
                        dict(context_window="600K")):
            with self.subTest(changed=changed), self.assertRaisesRegex(BridgeError, "不同"):
                self.tasks.create("幂等", "OK", self.when, task_id=fixed, **changed)
        with self.assertRaisesRegex(BridgeError, "不同"):
            self.tasks.create("幂等", "改了", self.when, task_id=fixed)
        with self.assertRaisesRegex(BridgeError, "UUID"):
            self.tasks.create("幂等", "OK", self.when, task_id="not-a-uuid")
        self.tasks.change(fixed, "delete")
        with self.assertRaisesRegex(BridgeError, "占用"):
            self.tasks.create("幂等", "OK", self.when, task_id=fixed)

    def test_run_once_makes_task_due_without_touching_schedule(self):
        row = self.tasks.create("立即", "OK", "09:15", "daily")
        tid = row["id"]
        active = self.tasks.change(tid, "enable")
        before = datetime.fromisoformat(active["next_run_at"].replace("Z", "+00:00"))
        self.assertGreater(before, datetime.now(timezone.utc))
        due = self.tasks.run_once(tid)
        self.assertEqual(due["status"], "ACTIVE")
        self.assertEqual(due["rrule"], row["rrule"])
        now = datetime.now(timezone.utc)
        after = datetime.fromisoformat(due["next_run_at"].replace("Z", "+00:00"))
        self.assertLess(abs((after - now).total_seconds()), 30)
        self.assertLess(after, before)
        paused = self.tasks.create("暂停", "OK", self.when)["id"]
        with self.assertRaises(BridgeError) as state:
            self.tasks.run_once(paused)
        self.assertEqual(state.exception.code, "TASK_STATE")
        busy = self.tasks.create("忙", "OK", self.when)["id"]
        self.tasks.change(busy, "enable")
        self.db.execute("INSERT INTO automation_runtime_state(automation_id,running) VALUES(?,1)", (busy,))
        with self.assertRaises(BusyError):
            self.tasks.run_once(busy)

    def test_doctor_reports_readiness(self):
        report = self.tasks.doctor(deep=True)
        self.assertTrue(report["ok"])
        self.assertEqual(report["version"],
                         {"expected": VERSION, "actual": VERSION, "ok": True, "verified": True})
        self.assertTrue(report["schema"]["ok"])
        self.assertIn("automations", report["schema"]["tables"])
        self.assertEqual(report["schema"]["tables"]["automations"]["mode"], "verified")
        self.assertTrue(report["triggers"]["ok"])
        self.assertTrue(report["account"]["ok"])
        self.assertEqual(report["account"]["profile_dirs"], 1)
        self.assertTrue(report["models"]["ok"])
        self.assertGreater(report["models"]["count"], 0)
        self.assertTrue(report["database"]["ok"])
        self.assertEqual(report["database"]["quick_check"], "ok")
        self.assertEqual(report["backups"]["count"], 0)
        self.assertEqual(report["tasks"]["owned"], 0)

    def test_doctor_reports_problems_instead_of_raising(self):
        self.tasks.create("体检", "OK", self.when)
        (self.root / "last-launch.json").write_text(json.dumps({"version": "9.9.9"}))
        self.db.execute("ALTER TABLE automations ADD COLUMN extra INTEGER")
        self.db.execute("CREATE TRIGGER surprise AFTER INSERT ON automations BEGIN SELECT 1; END")
        self.db.execute("INSERT INTO spaces VALUES(?)", (str(uuid.uuid4()),))
        report = self.tasks.doctor()
        self.assertFalse(report["ok"])
        self.assertTrue(report["version"]["ok"])
        self.assertFalse(report["version"]["verified"])
        self.assertEqual(report["version"]["actual"], "9.9.9")
        table = report["schema"]["tables"]["automations"]
        self.assertTrue(table["ok"])
        self.assertEqual(table["mode"], "compatible")
        self.assertNotEqual(table["actual"], table["expected"])
        self.assertTrue(report["schema"]["ok"])
        self.assertFalse(report["triggers"]["ok"])
        self.assertEqual(report["triggers"]["names"], ["surprise"])
        self.assertFalse(report["account"]["ok"])
        self.assertTrue(report["database"]["ok"])
        self.assertIsNone(report["database"]["quick_check"])
        self.assertTrue(report["models"]["ok"])
        self.assertEqual(report["tasks"]["owned"], 0)

    def test_doctor_reports_incompatible_schema(self):
        self.tasks.create("体检", "OK", self.when)
        self.db.execute("ALTER TABLE automations DROP COLUMN reasoning_effort")
        report = self.tasks.doctor()
        table = report["schema"]["tables"]["automations"]
        self.assertFalse(table["ok"])
        self.assertEqual(table["mode"], "incompatible")
        self.assertIn("reasoning_effort", table["reason"])
        self.assertFalse(report["schema"]["ok"])
        self.assertFalse(report["ok"])
        with self.assertRaises(BridgeError) as caught:
            self.tasks.list()
        self.assertEqual(caught.exception.code, "SCHEMA_UNVERIFIED")
        self.assertIn("缺少列", caught.exception.message)

    def test_doctor_reports_dependency_column_drift(self):
        self.tasks.create("依赖", "OK", self.when)
        self.db.execute("ALTER TABLE sessions DROP COLUMN thought_level")
        report = self.tasks.doctor()
        self.assertFalse(report["schema"]["ok"])
        self.assertIn("thought_level", report["schema"]["reason"])
        self.assertFalse(report["ok"])
        with self.assertRaises(BridgeError) as caught:
            self.tasks.list()
        self.assertEqual(caught.exception.code, "SCHEMA_UNVERIFIED")
        self.assertIn("thought_level", caught.exception.message)

    def test_schema_type_drift_is_refused(self):
        self.db.execute("ALTER TABLE automations DROP COLUMN context_window")
        self.db.execute("ALTER TABLE automations ADD COLUMN context_window TEXT")
        with self.assertRaises(BridgeError) as caught:
            self.tasks.create("类型", "OK", self.when)
        self.assertEqual(caught.exception.code, "SCHEMA_UNVERIFIED")
        self.assertIn("context_window", caught.exception.message)
        self.assertIn("需要 INTEGER", caught.exception.message)
        report = self.tasks.doctor()
        table = report["schema"]["tables"]["automations"]
        self.assertEqual(table["mode"], "incompatible")
        self.assertIn("context_window", table["reason"])

    def test_doctor_reports_malformed_model_catalog(self):
        catalog = self.root / "product-snapshots" / "acc-product-config-test.json"
        agents = [dict(tags=["default", "cli"], models=["broken"])]
        cases = (
            ("reasoning", dict(agents=agents, models=[dict(id="broken", reasoning=True)])),
            ("contextWindow", dict(agents=agents, models=[dict(id="broken", contextWindow=True)])),
            ("supportedLengths", dict(agents=agents, models=[
                dict(id="broken", contextWindow=dict(supportedLengths="1M"))])),
            ("maxInputTokens", dict(agents=agents, models=[dict(id="broken", maxInputTokens="1000000")])),
            ("agents", dict(agents="not-a-list", models=[dict(id="broken")])),
        )
        for label, config in cases:
            with self.subTest(label=label):
                catalog.write_text(json.dumps(config), encoding="utf-8")
                report = self.tasks.doctor()
                self.assertFalse(report["ok"])
                self.assertFalse(report["models"]["ok"])
                self.assertEqual(report["models"]["reason"], "MODEL_CATALOG_UNAVAILABLE")
                with self.assertRaises(BridgeError) as caught:
                    self.tasks.models()
                self.assertEqual(caught.exception.code, "MODEL_CATALOG_UNAVAILABLE")
        with patch("workbuddy_mcp.tasks.catalog", side_effect=RuntimeError("unexpected")):
            report = self.tasks.doctor()
        self.assertFalse(report["models"]["ok"])
        self.assertEqual(report["models"]["reason"], "MODEL_CATALOG_UNAVAILABLE")

    def test_list_pages_with_cursor(self):
        ids = [self.tasks.create(f"分页{n}", "OK", self.when)["id"] for n in range(6)]
        first = self.tasks.list(limit=2)
        self.assertEqual(first["count"], 6)
        self.assertEqual(len(first["tasks"]), 2)
        seen = [task["id"] for task in first["tasks"]]
        cursor = first["next_cursor"]
        while cursor:
            page = self.tasks.list(limit=2, cursor=cursor)
            seen += [task["id"] for task in page["tasks"]]
            cursor = page["next_cursor"]
        self.assertEqual(sorted(seen), sorted(ids))
        for kwargs in (dict(limit=0), dict(limit=201)):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(BridgeError, "limit"):
                self.tasks.list(**kwargs)
        with self.assertRaisesRegex(BridgeError, "cursor"):
            self.tasks.list(cursor="not-a-cursor")

    def test_no_foreign_or_full_access(self):
        tid = self.tasks.create("测试", "OK", self.when)["id"]
        self.db.execute("UPDATE automations SET permission_mode='fullAccess'")
        with self.assertRaises(ValueError):
            self.tasks.change(tid, "enable")
        self.db.execute("UPDATE automations SET cwds='[]'")
        with self.assertRaises(ValueError):
            self.tasks.change(tid, "delete")
        self.assertEqual(self.tasks.list()["tasks"], [])

    def test_busy(self):
        tid = self.tasks.create("测试", "OK", self.when)["id"]
        self.db.execute("INSERT INTO automation_runtime_state(automation_id,running) VALUES(?,1)", (tid,))
        with self.assertRaises(RuntimeError):
            self.tasks.change(tid, "delete")

    def test_database_lock_is_reported_as_db_busy(self):
        tid = self.tasks.create("锁", "OK", self.when)["id"]
        locker = sqlite3.connect(self.tasks.db_path, isolation_level=None)
        try:
            locker.execute("BEGIN IMMEDIATE")
            with self.assertRaises(BusyError) as caught:
                self.tasks.update(tid, prompt="锁住时不能写")
        finally:
            locker.execute("ROLLBACK")
            locker.close()
        self.assertEqual(caught.exception.code, "DB_BUSY")
        self.assertEqual(caught.exception.details["cause"], "database_locked")
        self.assertTrue(str(caught.exception).startswith("DB_BUSY: "))
        self.assertEqual(self.tasks.get(tid)["prompt"], "OK")
        self.tasks.update(tid, prompt="解锁后写入")
        self.assertEqual(self.tasks.get(tid)["prompt"], "解锁后写入")

    def test_busy_error_detection_ignores_other_sqlite_failures(self):
        self.assertTrue(is_busy_error(sqlite3.OperationalError("database is locked")))
        self.assertTrue(is_busy_error(sqlite3.OperationalError("database table is locked")))
        self.assertTrue(is_busy_error(sqlite3.OperationalError("database is busy")))
        self.assertFalse(is_busy_error(sqlite3.OperationalError("no such table: automations")))

    def test_long_lived_writer_refreshes_backup_before_each_write(self):
        directory = self.tasks.state / "backups"

        def backups():
            return list(directory.glob("before-*.db"))

        def newest_state(task_id):
            newest = max(backups(), key=lambda path: path.stat().st_mtime_ns)
            with closing(sqlite3.connect(newest.as_uri() + "?mode=ro", uri=True)) as db:
                return db.execute("SELECT prompt,status FROM automations WHERE id=?", (task_id,)).fetchone()

        tid = self.tasks.create("长驻", "v1", self.when)["id"]
        self.assertEqual(len(backups()), 1)
        self.assertIsNone(newest_state(tid))  # the first snapshot predates the insert
        self.tasks.update(tid, prompt="v2")
        self.assertEqual(newest_state(tid), ("v1", "PAUSED"))
        self.tasks.change(tid, "enable")
        self.assertEqual(newest_state(tid), ("v2", "PAUSED"))
        self.assertEqual(len(backups()), 3)
        self.assertIsNone(self.tasks.backup)
        with self.assertRaises(BridgeError) as rejected:
            self.tasks.update(tid, prompt="不能写入")
        self.assertEqual(rejected.exception.code, "TASK_STATE")
        self.assertEqual(len(backups()), 4)
        self.assertEqual(newest_state(tid), ("v2", "ACTIVE"))
        with self.assertRaises(BridgeError) as again:
            self.tasks.update(tid, prompt="还是不能写入")
        self.assertEqual(again.exception.code, "TASK_STATE")
        self.assertEqual(len(backups()), 4)  # a rejected retry reuses the snapshot
        self.tasks.change(tid, "pause")
        self.assertEqual(len(backups()), 4)
        self.assertEqual(newest_state(tid), ("v2", "ACTIVE"))  # captured before the pause
        self.assertIsNone(self.tasks.backup)

    def test_bridge_defaults_and_per_task_overrides(self):
        expected = dict(model_id="deepseek-v4.1-flash", thinking=True, reasoning_effort="max",
                        context_window=1000000)
        self.assertEqual(self.tasks.models()["bridge_defaults"], expected)
        for overrides in ({}, {"reasoning_effort": "low"}, {"context_window": 600000},
                          {"model_id": "switchable"}, {"model_id": "switchable", "thinking": False},
                          {"model_id": "auto"}, {}):
            with self.subTest(overrides=overrides):
                row = self.tasks.create("默认值", "OK", self.when, **overrides)
                want = expected | overrides
                if want["model_id"] == "auto":
                    want.update(thinking=False, reasoning_effort=None, context_window=None)
                if not want["thinking"]:
                    want["reasoning_effort"] = None
                stored = self.tasks.get(row["id"])
                self.assertEqual({k: stored[k] for k in expected}, want)
                self.tasks.change(row["id"], "enable")

    def test_unavailable_default_is_not_silently_downgraded(self):
        model_fixture(self.root, [300000, 600000])
        report = self.tasks.doctor()
        self.assertFalse(report["models"]["ok"])
        self.assertEqual(report["models"]["reason"], "INVALID_MODEL")
        self.assertFalse(report["ok"])
        with self.assertRaises(ValueError):
            self.tasks.create("失效档位", "OK", self.when)
        self.assertEqual(self.tasks.list()["tasks"], [])
        self.tasks.create("明确指定", "OK", self.when, context_window="300K")

    def test_model_roundtrip_and_recheck(self):
        row = self.tasks.create("测试", "OK", self.when, model_id="DeepSeek V4.1 Flash",
                                reasoning_effort="max", context_window="1m")
        tid = row["id"]
        self.assertIs(self.tasks.get(tid)["thinking"], True)
        self.assertEqual(self.db.execute("SELECT model_id,model_is_thinking,reasoning_effort,context_window "
                                         "FROM automations").fetchone(), ("deepseek-v4.1-flash", 1, "max", 1000000))
        model_fixture(self.root, [300000, 600000, 1048576])
        with self.assertRaises(ValueError):
            self.tasks.change(tid, "enable")
        row = self.tasks.change(tid, "configure", model=dict(model_id="switchable", thinking=False,
                                                            context_window="600K"))
        self.assertEqual((row["status"], row["thinking"], row["reasoning_effort"], row["context_window"]),
                         ("PAUSED", False, None, 600000))
        self.tasks.change(tid, "enable")
        with self.assertRaises(ValueError):
            self.tasks.change(tid, "configure", model=dict(model_id="auto"))

    def test_invalid_overrides_never_insert(self):
        deep = "deepseek-v4.1-flash"
        bad: list[dict[str, Any]] = [
            dict(model_id="excluded"), dict(model_id=deep, thinking=False),
            dict(model_id="switchable", thinking=False, reasoning_effort="max"),
            dict(reasoning_effort="medium"), dict(model_id=deep, reasoning_effort="medium"),
            dict(model_id="auto", context_window="1m"), dict(model_id=deep, context_window=1048576),
            dict(model_id=deep, context_window=500000), dict(model_id=deep, context_window=True)]
        for args in bad:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.tasks.create("bad", "OK", self.when, **args)
        self.assertEqual(self.tasks.list()["tasks"], [])

    def test_single_choice_is_not_an_override(self):
        model_fixture(self.root, [300000, 300000, 2000000])
        self.assertEqual(self.tasks.models("switchable")["context_windows"], [])
        with self.assertRaises(ValueError):
            self.tasks.create("bad", "OK", self.when, model_id="switchable", context_window=300000)

    def test_result_pages_stay_on_the_selected_run(self):
        tid = self.tasks.create("分页", "OK", self.when)["id"]
        text = "测试📝" * 3001
        def add_run(key, order, output):
            self.db.execute("""INSERT INTO automation_runs
                (thread_id,automation_id,status,runs_json,created_at,updated_at)
                VALUES(?,?,'ACCEPTED',?,?,?)""", (key, tid, json.dumps([{"output": output}]), order, order))
        add_run("first", 1, text)
        page = self.tasks.get(tid, include_output=True)["runs"][0]
        result = page["output"]
        add_run("second", 2, "later response")
        self.assertEqual(page["next_offset"], 4000)
        while page["truncated"]:
            page = self.tasks.get(tid, page["run_id"], page["next_offset"], include_output=True)["runs"][0]
            result += page["output"]
        self.assertEqual(result, text)
        self.assertIsNone(page["next_offset"])
        other = self.tasks.create("另一个任务", "OK", self.when)["id"]
        with self.assertRaises(ValueError):
            self.tasks.get(other, "first")
        with self.assertRaises(ValueError):
            self.tasks.get(tid, offset=4000)

    def test_additive_columns_are_accepted_and_missing_columns_refused(self):
        with self.assertRaises(PermissionError):
            Tasks(self.root).create("测试", "OK", self.when)
        self.db.execute("INSERT INTO spaces VALUES(?)", (str(uuid.uuid4()),))
        with self.assertRaises(ValueError):
            self.tasks.create("测试", "OK", self.when)
        self.db.execute("DELETE FROM spaces")
        self.db.execute("ALTER TABLE automations ADD COLUMN unknown_field INTEGER")
        self.db.execute("ALTER TABLE automations ADD COLUMN later_default TEXT NOT NULL DEFAULT ''")
        row = self.tasks.create("测试", "OK", self.when)
        self.assertEqual(row["status"], "PAUSED")
        report = self.tasks.doctor()
        table = report["schema"]["tables"]["automations"]
        self.assertTrue(table["ok"])
        self.assertEqual(table["mode"], "compatible")
        self.assertTrue(report["ok"])
        self.db.execute("ALTER TABLE automations DROP COLUMN reasoning_effort")
        with self.assertRaises(BridgeError) as missing:
            self.tasks.create("缺列", "OK", self.when)
        self.assertEqual(missing.exception.code, "SCHEMA_UNVERIFIED")
        self.assertIn("reasoning_effort", missing.exception.message)
        self.assertEqual(self.db.execute("SELECT count(*) FROM automations").fetchone()[0], 1)

    def test_new_required_column_without_default_is_refused(self):
        self.db.execute("DROP TABLE automations")
        ddl = TABLES["automations"].replace(
            "push_to_wecom_bot INTEGER DEFAULT 0)",
            "push_to_wecom_bot INTEGER DEFAULT 0, required_extra TEXT NOT NULL)")
        self.db.execute(ddl)
        with self.assertRaises(BridgeError) as caught:
            self.tasks.create("必填列", "OK", self.when)
        self.assertEqual(caught.exception.code, "SCHEMA_UNVERIFIED")
        self.assertIn("必填列", caught.exception.message)
        self.assertIn("required_extra", caught.exception.message)
        report = self.tasks.doctor()
        table = report["schema"]["tables"]["automations"]
        self.assertFalse(table["ok"])
        self.assertEqual(table["mode"], "incompatible")
        self.assertIn("required_extra", table["reason"])

    def test_error_payload_shape(self):
        invalid = error_payload(BridgeError("INVALID_ARGUMENT", "bad", {"field": "x"}))
        self.assertEqual(invalid, {"code": "INVALID_ARGUMENT", "message": "bad",
                                   "retryable": False, "details": {"field": "x"}})
        busy = error_payload(BusyError("task busy"))
        self.assertEqual(busy["code"], "TASK_BUSY")
        self.assertTrue(busy["retryable"])
        self.assertEqual(busy["details"], {})
        readonly = error_payload(ReadOnlyError("read only"))
        self.assertEqual(readonly["code"], "READ_ONLY")
        self.assertFalse(readonly["retryable"])

    def test_doctor_deep_quick_check_failure_makes_report_not_ok(self):
        self.tasks.create("坏索引", "OK", self.when)
        self.db.execute("CREATE INDEX idx_checks ON automations(name)")
        root = self.db.execute("SELECT rootpage FROM sqlite_master WHERE name='idx_checks'").fetchone()[0]
        page_size = self.db.execute("PRAGMA page_size").fetchone()[0]
        self.db.close()
        path = self.tasks.db_path
        original = path.read_bytes()
        try:
            damaged = bytearray(original)
            start = (root - 1) * page_size
            damaged[start:start + 16] = b"\xff" * 16
            path.write_bytes(bytes(damaged))
            report = self.tasks.doctor(deep=True)
            self.assertIsNotNone(report["database"]["quick_check"])
            self.assertNotEqual(report["database"]["quick_check"], "ok")
            self.assertFalse(report["database"]["ok"])
            self.assertFalse(report["ok"])
        finally:
            path.write_bytes(original)

    def test_evidence_is_capped_by_page_size(self):
        tid = self.tasks.create("证据", "OK", self.when)["id"]
        long_evidence = "E" * 5000
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('e1',?,'ACCEPTED',?,1,2)""",
                        (tid, json.dumps([{"output": "x", "resultEvidence": long_evidence}])))
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('e2',?,'ACCEPTED',?,3,4)""", (tid, json.dumps([{"resultEvidence": 42}])))
        default = self.tasks.get(tid)
        self.assertIsNone(default["runs"][0]["evidence"])
        capped = self.tasks.get(tid, run_id="e1", page_size=400, include_evidence=True)["runs"][0]
        self.assertEqual(len(capped["evidence"]), 400)
        self.assertEqual(capped["evidence_chars"], 5000)
        self.assertTrue(capped["evidence_truncated"])
        full = self.tasks.get(tid, run_id="e1", page_size=20000, include_evidence=True)["runs"][0]
        self.assertEqual(full["evidence"], long_evidence)
        self.assertEqual(full["evidence_chars"], 5000)
        self.assertFalse(full["evidence_truncated"])
        quiet = self.tasks.get(tid, run_id="e1", include_evidence=False)["runs"][0]
        self.assertNotIn("evidence", quiet)
        self.assertNotIn("evidence_chars", quiet)

    def test_drifted_tasks_are_reported_and_refused(self):
        tid = self.tasks.create("漂移", "OK", self.when)["id"]
        self.tasks.change(tid, "enable")
        self.db.execute("UPDATE automations SET cwds='[]' WHERE id=?", (tid,))
        report = self.tasks.doctor()
        self.assertEqual(report["tasks"]["owned"], 0)
        self.assertEqual(report["tasks"]["drifted"], 1)
        self.assertEqual(report["tasks"]["drifted_active"], 1)
        self.assertEqual([task["id"] for task in report["tasks"]["drifted_tasks"]], [tid])
        self.assertIn("工作目录", report["tasks"]["drifted_tasks"][0]["reason"])
        self.assertTrue(report["ok"])
        with self.assertRaises(BridgeError) as drifted:
            self.tasks.get(tid)
        self.assertEqual(drifted.exception.code, "TASK_DRIFTED")
        self.assertEqual(drifted.exception.details["task_id"], tid)
        self.assertTrue(drifted.exception.details["reason"])
        with self.assertRaises(BridgeError) as blocked:
            self.tasks.change(tid, "pause")
        self.assertEqual(blocked.exception.code, "TASK_DRIFTED")
        with self.assertRaises(BridgeError) as missing:
            self.tasks.get(str(uuid.uuid4()))
        self.assertEqual(missing.exception.code, "TASK_NOT_FOUND")
        self.assertEqual(self.tasks.list()["tasks"], [])
        renamed = self.tasks.create("改名", "OK", self.when)["id"]
        self.db.execute("UPDATE automations SET name='用户改的名字' WHERE id=?", (renamed,))
        report = self.tasks.doctor()
        reasons = {task["id"]: task["reason"] for task in report["tasks"]["drifted_tasks"]}
        self.assertEqual(set(reasons), {tid, renamed})
        self.assertIn("名称缺少", reasons[renamed])
        self.assertEqual(report["tasks"]["drifted_active"], 1)

    def test_enable_rechecks_already_active_task(self):
        tid = self.tasks.create("复查", "OK", self.when)["id"]
        self.tasks.change(tid, "enable")
        self.db.execute("UPDATE automations SET permission_mode='fullAccess' WHERE id=?", (tid,))
        with self.assertRaises(BridgeError) as caught:
            self.tasks.change(tid, "enable")
        self.assertEqual(caught.exception.code, "TASK_STATE")
        self.assertIn("权限", caught.exception.message)

    def test_deleted_task_history_is_readable(self):
        tid = self.tasks.create("历史", "旧提示词", self.when)["id"]
        self.tasks.change(tid, "enable")
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('old',?,'COMPLETED',?,1,2)""", (tid, json.dumps([{"output": "历史回复"}])))
        self.tasks.change(tid, "pause")
        self.tasks.change(tid, "delete")
        with self.assertRaises(BridgeError) as gone:
            self.tasks.get(tid)
        self.assertEqual(gone.exception.code, "TASK_NOT_FOUND")
        detail = self.tasks.get(tid, include_deleted=True, include_output=True)
        self.assertTrue(detail["deleted"])
        self.assertIsNotNone(detail["deleted_at"])
        self.assertEqual(detail["prompt"], "旧提示词")
        self.assertEqual([run["run_id"] for run in detail["runs"]], ["old"])
        self.assertEqual(detail["runs"][0]["output"], "历史回复")
        self.assertNotIn(tid, [task["id"] for task in self.tasks.list()["tasks"]])
        with self.assertRaises(BridgeError) as closed:
            self.tasks.change(tid, "pause")
        self.assertEqual(closed.exception.code, "TASK_NOT_FOUND")

    def test_older_runs_paginate_with_cursor(self):
        tid = self.tasks.create("运行翻页", "OK", self.when)["id"]
        for n in range(1, 8):
            self.db.execute("""INSERT INTO automation_runs
                (thread_id,automation_id,status,runs_json,created_at,updated_at)
                VALUES(?,?,'ACCEPTED',?,?,?)""",
                            (f"r{n}", tid, json.dumps([{"output": f"out{n}"}]), n * 10, n * 10))
        first = self.tasks.get(tid, runs_limit=2, include_output=True)
        self.assertEqual([run["run_id"] for run in first["runs"]], ["r7", "r6"])
        cursor = first["next_runs_cursor"]
        self.assertIsNotNone(cursor)
        first_cursor = cursor
        seen = [run["run_id"] for run in first["runs"]]
        while cursor is not None:
            page = self.tasks.get(tid, runs_limit=2, runs_cursor=cursor, include_output=True)
            seen += [run["run_id"] for run in page["runs"]]
            cursor = page["next_runs_cursor"]
        self.assertEqual(seen, [f"r{n}" for n in range(7, 0, -1)])
        with self.assertRaisesRegex(BridgeError, "next_runs_cursor"):
            self.tasks.get(tid, runs_cursor="not-a-cursor")
        with self.assertRaisesRegex(BridgeError, "run_id"):
            self.tasks.get(tid, run_id="r3", runs_cursor=first_cursor)
        single = self.tasks.get(tid, run_id="r3")
        self.assertEqual([run["run_id"] for run in single["runs"]], ["r3"])
        self.assertIsNone(single["next_runs_cursor"])

    def test_run_once_reports_baseline_and_previous_next(self):
        tid = self.tasks.create("基线", "OK", "09:15", "daily")["id"]
        active = self.tasks.change(tid, "enable")
        first = self.tasks.run_once(tid)
        self.assertIsNone(first["baseline_run_id"])
        self.assertEqual(first["previous_next_run_at"], active["next_run_at"])
        self.assertIsInstance(first["triggered_at_ms"], int)
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,result_success,created_at,updated_at)
            VALUES('r-old',?,'ACCEPTED','[]',1,1,2)""", (tid,))
        second = self.tasks.run_once(tid)
        self.assertEqual(second["baseline_run_id"], "r-old")
        self.assertEqual(second["previous_next_run_at"], first["next_run_at"])

    def test_wait_returns_terminal_run_and_reports_timeout(self):
        tid = self.tasks.create("等待", "OK", self.when)["id"]
        self.tasks.change(tid, "enable")
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,result_success,created_at,updated_at)
            VALUES('old',?,'ACCEPTED','[]',1,1,1)""", (tid,))
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('fresh',?,'IN_PROGRESS','[]',20,20)""", (tid,))
        partial = self.tasks.wait(tid, "old", timeout_seconds=0)
        self.assertTrue(partial["found"])
        self.assertFalse(partial["finished"])
        self.assertTrue(partial["timed_out"])
        self.assertEqual(partial["baseline_run_id"], "old")
        self.assertEqual(partial["run"]["run_id"], "fresh")
        self.db.execute("UPDATE automation_runs SET status='ACCEPTED',result_success=1 WHERE thread_id='fresh'")
        done = self.tasks.wait(tid, "old", timeout_seconds=5)
        self.assertTrue(done["found"])
        self.assertTrue(done["finished"])
        self.assertFalse(done["timed_out"])
        self.assertEqual(done["run"]["run_id"], "fresh")
        self.assertEqual(done["run"]["result_success"], 1)
        self.assertLess(done["elapsed_seconds"], 5)
        with self.assertRaises(BridgeError) as missing:
            self.tasks.wait(tid, "nope", timeout_seconds=0)
        self.assertEqual(missing.exception.code, "RUN_NOT_FOUND")
        self.assertEqual(missing.exception.details["after_run_id"], "nope")
        for timeout in (-1, 601, "10", True):
            with self.subTest(timeout=timeout), self.assertRaises(BridgeError) as bad:
                self.tasks.wait(tid, timeout_seconds=timeout)
            self.assertEqual(bad.exception.code, "INVALID_ARGUMENT")

    def test_wait_trigger_time_and_cancel_event(self):
        tid = self.tasks.create("等待因果", "OK", self.when)["id"]
        self.tasks.change(tid, "enable")
        for run_id, created in (("old", 10), ("new", 100)):
            self.db.execute("""INSERT INTO automation_runs
                (thread_id,automation_id,status,runs_json,result_success,created_at,updated_at)
                VALUES(?,?,'ACCEPTED','[]',1,?,?)""", (run_id, tid, created, created))
        found = self.tasks.wait(tid, timeout_seconds=0, after_created_at_ms=100)
        self.assertTrue(found["found"])
        self.assertEqual(found["run"]["run_id"], "new")
        self.assertEqual(found["after_created_at_ms"], 100)
        none = self.tasks.wait(tid, timeout_seconds=0, after_created_at_ms=101)
        self.assertFalse(none["found"])
        self.assertTrue(none["timed_out"])
        for bad_time in (-1, "10", True):
            with self.subTest(bad_time=bad_time), self.assertRaises(BridgeError) as bad:
                self.tasks.wait(tid, timeout_seconds=0, after_created_at_ms=bad_time)
            self.assertEqual(bad.exception.code, "INVALID_ARGUMENT")
        cancel = threading.Event()

        def stop_later():
            time.sleep(0.2)
            cancel.set()

        worker = threading.Thread(target=stop_later, daemon=True)
        worker.start()
        started = time.monotonic()
        stopped = self.tasks.wait(tid, timeout_seconds=10, after_created_at_ms=101, cancel_event=cancel)
        self.assertTrue(stopped["timed_out"])
        self.assertFalse(stopped["found"])
        self.assertLess(time.monotonic() - started, 3)

    def test_runtime_exposes_used_credits(self):
        tid = self.tasks.create("积分", "OK", self.when)["id"]
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,metadata_json,result_success,created_at,updated_at)
            VALUES('run',?,'ACCEPTED','[]',?,1,1,2)""",
                        (tid, json.dumps({"sessionId": "session", "runKind": "scheduled"})))
        self.db.execute("""UPDATE sessions SET id='session',model='actual',thought_level='high',
                           context_window=600000,is_background_automation=1,session_settings=?""",
                        (json.dumps({"conversationTags": {"automationId": tid}}),))
        self.db.execute("""INSERT INTO session_usage(session_id,used,size,credit_json)
                           VALUES('session',123,600000,?)""",
                        (json.dumps({"model-a": 1.5, "model-b": 2}),))
        runtime = self.tasks.get(tid)["runs"][0]["runtime"]
        self.assertEqual(runtime["used_credits"], 3.5)
        self.assertEqual((runtime["used"], runtime["capacity"]), (123, 600000))
        self.db.execute("UPDATE session_usage SET credit_json='{bad' WHERE session_id='session'")
        broken = self.tasks.get(tid)["runs"][0]
        self.assertNotIn("used_credits", broken["runtime"])
        self.assertIn("credit_json", broken["parse_errors"])

    def test_daily_credit_budget_guard_and_doctor(self):
        tid = self.tasks.create("预算", "OK", self.when)["id"]
        with patch.dict(os.environ, {"WORKBUDDY_MCP_DAILY_CREDIT_LIMIT": "5"}):
            status = self.tasks.doctor()["budget"]
            self.assertTrue(status["ok"])
            self.assertEqual(status["limit"], 5.0)
            self.assertEqual((status["spent_today"], status["remaining"], status["exceeded"]),
                             (0.0, 5.0, False))
            self.assertEqual(self.tasks.change(tid, "enable")["status"], "ACTIVE")
            now = int(datetime.now(timezone.utc).timestamp() * 1000)
            self.db.execute("""INSERT INTO automation_runs
                (thread_id,automation_id,status,runs_json,metadata_json,result_success,created_at,updated_at)
                VALUES('budget-run',?,'ACCEPTED','[]',?,1,?,?)""",
                            (tid, json.dumps({"sessionId": "budget-session"}), now, now + 1))
            self.db.execute("""UPDATE sessions SET id='budget-session',model='actual',thought_level='high',
                               context_window=600000,is_background_automation=1,session_settings=?""",
                            (json.dumps({"conversationTags": {"automationId": tid}}),))
            self.db.execute("""INSERT INTO session_usage(session_id,used,size,credit_json)
                               VALUES('budget-session',123,600000,?)""",
                            (json.dumps({"model-a": 2, "model-b": 1.5}),))
            status = self.tasks.doctor()["budget"]
            self.assertEqual(status["spent_today"], 3.5)
            self.assertEqual(status["remaining"], 1.5)
            self.assertEqual(status["credited_runs"], 1)
            self.assertFalse(status["exceeded"])
        with patch.dict(os.environ, {"WORKBUDDY_MCP_DAILY_CREDIT_LIMIT": "3"}):
            report = self.tasks.doctor()
            self.assertFalse(report["ok"])
            self.assertFalse(report["budget"]["ok"])
            self.assertTrue(report["budget"]["exceeded"])
            self.assertEqual(report["budget"]["reason"], "BUDGET_EXCEEDED")
            with self.assertRaises(BridgeError) as caught:
                self.tasks.run_once(tid)
            self.assertEqual(caught.exception.code, "BUDGET_EXCEEDED")
            self.assertEqual(caught.exception.details["spent_today"], 3.5)
            self.assertEqual(self.tasks.change(tid, "pause")["status"], "PAUSED")
            with self.assertRaises(BridgeError) as caught:
                self.tasks.change(tid, "enable")
            self.assertEqual(caught.exception.code, "BUDGET_EXCEEDED")
        with patch.dict(os.environ, {"WORKBUDDY_MCP_DAILY_CREDIT_LIMIT": "not-a-number"}):
            report = self.tasks.doctor()
            self.assertFalse(report["ok"])
            self.assertFalse(report["budget"]["ok"])
            self.assertEqual(report["budget"]["reason"], "INVALID_CONFIGURATION")
            with self.assertRaises(BridgeError) as caught:
                self.tasks.change(tid, "enable")
            self.assertEqual(caught.exception.code, "INVALID_CONFIGURATION")

    def test_list_can_include_deleted_and_drifted(self):
        live = self.tasks.create("正常", "OK", self.when)["id"]
        drifted = self.tasks.create("漂移", "OK", self.when)["id"]
        self.db.execute("UPDATE automations SET cwds='[]' WHERE id=?", (drifted,))
        deleted = self.tasks.create("删除", "OK", self.when)["id"]
        self.tasks.change(deleted, "delete")
        default = self.tasks.list()
        self.assertEqual([task["id"] for task in default["tasks"]], [live])
        self.assertEqual(default["count"], 1)
        self.assertFalse(default["tasks"][0]["deleted"])
        self.assertFalse(default["tasks"][0]["drifted"])
        with_deleted = self.tasks.list(include_deleted=True)
        self.assertEqual({task["id"] for task in with_deleted["tasks"]}, {live, deleted})
        self.assertEqual(with_deleted["count"], 2)
        gone = next(task for task in with_deleted["tasks"] if task["id"] == deleted)
        self.assertTrue(gone["deleted"])
        self.assertIsNotNone(gone["deleted_at"])
        with_drifted = self.tasks.list(include_drifted=True)
        self.assertEqual({task["id"] for task in with_drifted["tasks"]}, {live, drifted})
        bad = next(task for task in with_drifted["tasks"] if task["id"] == drifted)
        self.assertTrue(bad["drifted"])
        self.assertIn("工作目录", bad["drift_reason"])
        both = self.tasks.list(include_deleted=True, include_drifted=True)
        self.assertEqual(both["count"], 3)
        self.assertEqual({task["id"] for task in both["tasks"]}, {live, drifted, deleted})
        seen = []
        cursor = None
        while True:
            page = self.tasks.list(limit=1, cursor=cursor, include_deleted=True, include_drifted=True)
            seen += [task["id"] for task in page["tasks"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(sorted(seen), sorted([live, drifted, deleted]))

    def test_structured_details_for_schema_and_model_errors(self):
        data = self.tasks.models("DeepSeek V4.1 Flash")
        self.assertIn("bridge_defaults", data)
        with self.assertRaises(BridgeError) as unknown:
            self.tasks.models("no-such-model")
        self.assertEqual(unknown.exception.code, "MODEL_UNKNOWN")
        self.assertEqual(unknown.exception.details["model_id"], "no-such-model")
        self.assertTrue(unknown.exception.details["available"])
        with self.assertRaises(BridgeError) as effort:
            self.tasks.create("模型详情", "OK", self.when, reasoning_effort="medium")
        self.assertEqual(effort.exception.code, "INVALID_MODEL")
        self.assertEqual(effort.exception.details["field"], "reasoning_effort")
        self.assertIn("max", effort.exception.details["allowed"])
        self.db.execute("ALTER TABLE automations DROP COLUMN reasoning_effort")
        with self.assertRaises(BridgeError) as schema_error:
            self.tasks.create("结构详情", "OK", self.when)
        self.assertEqual(schema_error.exception.code, "SCHEMA_UNVERIFIED")
        self.assertEqual(schema_error.exception.details,
                         {"table": "automations", "problem": "missing_columns",
                          "columns": ["reasoning_effort"]})

    def test_model_catalog_dynamic_efforts_and_defaults_env(self):
        config = self.root / "product-snapshots" / "acc-product-config-test.json"
        data = json.loads(config.read_text(encoding="utf-8"))
        data["models"][0]["reasoning"]["supportedEfforts"].append("ultra")
        config.write_text(json.dumps(data), encoding="utf-8")
        caps = self.tasks.models("deepseek-v4.1-flash")
        self.assertIn("ultra", caps["reasoning_efforts"])
        row = self.tasks.create("动态档位", "OK", self.when, reasoning_effort="ultra")
        self.assertEqual(row["reasoning_effort"], "ultra")
        self.assertEqual(task_defaults_from_env({}), dict(model_id="deepseek-v4.1-flash", thinking=True,
                                                         reasoning_effort="max", context_window=1000000))
        custom = task_defaults_from_env({"WORKBUDDY_MCP_DEFAULT_MODEL": " switchable ",
                                         "WORKBUDDY_MCP_DEFAULT_THINKING": "false",
                                         "WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW": "600K"})
        self.assertEqual(custom, dict(model_id="switchable", thinking=False,
                                      reasoning_effort=None, context_window=600000))
        normalized = task_defaults_from_env({"WORKBUDDY_MCP_DEFAULT_MODEL": " DeepSeek V4.1 Flash "})
        self.assertEqual(normalized["model_id"], "deepseek-v4.1-flash")
        with self.assertRaises(RuntimeError):
            task_defaults_from_env({"WORKBUDDY_MCP_DEFAULT_THINKING": "maybe"})
        with self.assertRaises(RuntimeError):
            task_defaults_from_env({"WORKBUDDY_MCP_DEFAULT_THINKING": "false",
                                    "WORKBUDDY_MCP_DEFAULT_REASONING_EFFORT": "max"})
        with self.assertRaises(RuntimeError):
            task_defaults_from_env({"WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW": "bogus"})

    def test_profile_state_and_default_model_env_overrides(self):
        env = dict(os.environ)
        env.update({"WORKBUDDY_MCP_PROFILE": str(self.root / "profile-from-env"),
                    "WORKBUDDY_MCP_STATE": str(self.root / "state-from-env"),
                    "WORKBUDDY_MCP_DEFAULT_MODEL": "switchable"})
        code = ("import json, workbuddy_mcp.tasks as t; from workbuddy_mcp.models import TASK_DEFAULTS; "
                "print(json.dumps({'home': str(t.HOME), 'state': str(t.STATE), "
                "'model': TASK_DEFAULTS['model_id']}))")
        result = subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parent.parent),
                                env=env, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(Path(data["home"]).resolve(), (self.root / "profile-from-env").resolve())
        self.assertEqual(Path(data["state"]).resolve(), (self.root / "state-from-env").resolve())
        self.assertEqual(data["model"], "switchable")

    def test_doctor_redact_hides_local_identity(self):
        self.tasks.create("正常", "OK", self.when)
        drifted = self.tasks.create("漂移", "OK", self.when)["id"]
        self.db.execute("UPDATE automations SET cwds='[]' WHERE id=?", (drifted,))
        plain = self.tasks.doctor()
        self.assertFalse(plain["redacted"])
        self.assertEqual(plain["profile"]["path"], str(self.tasks.profile))
        self.assertEqual(plain["account"]["user_id"], self.uid)
        self.assertEqual(plain["tasks"]["drifted_tasks"][0]["id"], drifted)
        self.assertNotEqual(plain["backups"]["latest"], "<redacted>")
        hidden = self.tasks.doctor(redact=True)
        self.assertTrue(hidden["redacted"])
        self.assertEqual(hidden["profile"]["path"], "<redacted>")
        self.assertEqual(hidden["account"]["user_id"], "<redacted>")
        self.assertEqual(hidden["tasks"]["drifted_tasks"][0]["id"], "<redacted>")
        self.assertEqual(hidden["tasks"]["drifted_tasks"][0]["name"], "<redacted>")
        self.assertEqual(hidden["backups"]["latest"], "<redacted>")
        self.assertTrue(hidden["ok"])
        self.assertEqual(hidden["tasks"]["owned"], 1)

    def test_backup_max_age_env_and_validation(self):
        directory = self.tasks.state / "backups"
        directory.mkdir(parents=True)
        now = time.time()
        old = directory / "before-00001-aaaaaaaa.db"
        recent = directory / "before-00002-bbbbbbbb.db"
        old.write_bytes(b"old")
        recent.write_bytes(b"recent")
        os.utime(old, (now - 10 * 86400, now - 10 * 86400))
        os.utime(recent, (now, now))
        with patch.dict(os.environ, {"WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS": "7"}):
            removed = prune_backups(directory, keep=2)
        self.assertEqual(removed, [old.name])
        self.assertTrue(recent.exists())
        with patch.dict(os.environ, {"WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS": "0"}):
            with self.assertRaises(BridgeError) as bad:
                prune_backups(directory, keep=2)
        self.assertEqual(bad.exception.code, "INVALID_CONFIGURATION")


if __name__ == "__main__":
    unittest.main()
