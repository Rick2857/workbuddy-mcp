"""The schema drift helper refuses the live database and reports what the bridge accepts."""
import subprocess
import sys
import unittest
from pathlib import Path

from workbuddy_mcp.tasks import HOME
from .fixtures import BridgeCase

ROOT = Path(__file__).resolve().parent.parent


class SchemaDiffTests(BridgeCase):
    def run_tool(self, *args):
        command = [sys.executable, "-X", "utf8", str(ROOT / "scripts" / "schema_diff.py"), *map(str, args)]
        return subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)

    def test_live_database_is_refused(self):
        result = self.run_tool(HOME / "workbuddy.db")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("拒绝读取运行中的数据库", result.stdout + result.stderr)

    def test_live_database_is_refused_as_baseline(self):
        result = self.run_tool(self.tasks.db_path, "--baseline", HOME / "workbuddy.db")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("拒绝读取运行中的数据库", result.stdout + result.stderr)

    def test_synthetic_copy_reports_compatible_drift(self):
        result = self.run_tool(self.tasks.db_path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DIFF", result.stdout)
        self.assertIn("compatible", result.stdout)
        self.assertIn("bridge ACCEPTS", result.stdout)
        for table in ("automations", "automation_runs", "automation_runtime_state"):
            self.assertIn(table, result.stdout)

    def test_baseline_diff_against_itself(self):
        result = self.run_tool(self.tasks.db_path, "--baseline", self.tasks.db_path)
        self.assertIn("(no DDL change)", result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_incompatible_copy_is_refused(self):
        self.db.execute("ALTER TABLE automations DROP COLUMN reasoning_effort")
        result = self.run_tool(self.tasks.db_path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("refused", result.stdout)
        self.assertIn("reasoning_effort", result.stdout)


if __name__ == "__main__":
    unittest.main()
