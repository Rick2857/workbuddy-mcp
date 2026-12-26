"""Exercise MCP across two processes with a shared, disposable profile."""
import asyncio
import json
import sys
import tempfile
import uuid
from pathlib import Path
from unittest.mock import patch

from pydantic import AnyUrl

from workbuddy_mcp.client import call, connect
from workbuddy_mcp.server import serve
from workbuddy_mcp.tasks import SCHEMA, Tasks, encode_position
from .fixtures import BridgeCase, TEST_HASHES

READ = {"wb_get", "wb_list", "wb_models", "wb_doctor", "wb_wait"}
WRITE = {"wb_create", "wb_configure", "wb_update", "wb_enable", "wb_pause", "wb_delete", "wb_run_once"}


class StdioTests(BridgeCase):
    def test_cross_session_lifecycle(self):
        asyncio.run(self.exercise_tools())

    async def exercise_tools(self):
        args = ["-m", "tests.test_stdio", str(self.root)]
        if SCHEMA == TEST_HASHES:
            args.append("--synthetic")
        async with connect(*args, "--write") as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            self.assertEqual(set(tools), READ | WRITE)
            self.assertFalse(tools["wb_configure"].annotations.destructiveHint)
            self.assertTrue(tools["wb_run_once"].annotations.destructiveHint)
            self.assertTrue(tools["wb_doctor"].annotations.readOnlyHint)
            self.assertIn("runs", tools["wb_get"].outputSchema["properties"])
            bad_when = await client.call_tool("wb_create", {"name": "bad", "prompt": "OK",
                                                            "when": "not-a-date"})
            self.assertTrue(bad_when.isError)
            self.assertEqual(bad_when.structuredContent["code"], "INVALID_SCHEDULE")
            defaults = (await call(client, "wb_models"))["bridge_defaults"]
            task = await call(client, "wb_create", name="中文测试", prompt="仅回答 OK", when=self.when)
            self.assertEqual({k: task[k] for k in defaults}, defaults)
            self.assertEqual(task["status"], "PAUSED")
            tid = task["id"]
            updated = await call(client, "wb_configure", task_id=tid, model_id=task["model_id"],
                                 context_window="600K", reasoning_effort="low")
            self.assertEqual(updated["context_window"], 600000)
            renamed = await call(client, "wb_update", task_id=tid, prompt="仅回答 OK（更新后）",
                                 when=self.when, repeat="once")
            self.assertEqual(renamed["status"], "PAUSED")
            resources = {str(item.uri) for item in (await client.list_resources()).resources}
            self.assertIn("workbuddy://tasks", resources)
            self.assertIn("workbuddy://tasks/deleted", resources)
            self.assertIn("workbuddy://tasks/drifted", resources)
            self.assertIn("workbuddy://tasks/all", resources)
            templates = {item.uriTemplate
                         for item in (await client.list_resource_templates()).resourceTemplates}
            self.assertIn("workbuddy://tasks/{task_id}", templates)
            self.assertIn("workbuddy://tasks/{task_id}/runs/{run_id}/pages/{offset}", templates)
            self.assertIn("workbuddy://tasks/{task_id}/run-pages/{runs_cursor}", templates)
            self.assertIn("workbuddy://tasks/pages/{cursor}", templates)
            self.assertIn("workbuddy://tasks/deleted/pages/{cursor}", templates)
            self.assertIn("workbuddy://tasks/drifted/pages/{cursor}", templates)
            self.assertIn("workbuddy://tasks/all/pages/{cursor}", templates)
            listed = json.loads((await client.read_resource(AnyUrl("workbuddy://tasks"))).contents[0].text)
            self.assertTrue(listed["writable"])
            self.assertIn(tid, [task["id"] for task in listed["tasks"]])
            detail = json.loads((await client.read_resource(AnyUrl(f"workbuddy://tasks/{tid}"))).contents[0].text)
            self.assertEqual(detail["prompt"], "仅回答 OK（更新后）")
            prompt_names = {prompt.name for prompt in (await client.list_prompts()).prompts}
            self.assertEqual(prompt_names, {"schedule_digest", "review_task"})
            message = await client.get_prompt("schedule_digest", {"topic": "AI 新闻"})
            self.assertIn("AI 新闻", message.messages[0].content.text)
            self.assertEqual((await call(client, "wb_enable", task_id=tid))["status"], "ACTIVE")
            once = await call(client, "wb_run_once", task_id=tid)
            self.assertEqual(once["status"], "ACTIVE")
            self.assertIsNone(once["baseline_run_id"])
            self.assertIn("previous_next_run_at", once)

        # Only this test writes a synthetic result. The bridge reads it via wb_get.
        text = "内容" * 2100
        self.db.execute("""INSERT INTO automation_runs
            (thread_id,automation_id,status,runs_json,created_at,updated_at)
            VALUES('r',?,'ACCEPTED',?,1,2)""", (tid, json.dumps([{"output": text}])))
        async with connect(*args) as client:
            self.assertEqual({t.name for t in (await client.list_tools()).tools}, READ)
            summary = await call(client, "wb_list")
            self.assertFalse(summary["writable"])
            self.assertEqual(summary["count"], 1)
            self.assertIsNone(summary["next_cursor"])
            self.assertEqual([t["id"] for t in summary["tasks"]], [tid])
            future_cursor = encode_position(10**15, "zz")
            page_doc = json.loads((await client.read_resource(
                AnyUrl(f"workbuddy://tasks/all/pages/{future_cursor}"))).contents[0].text)
            self.assertEqual(page_doc["count"], 1)
            self.assertEqual([task["id"] for task in page_doc["tasks"]], [tid])
            waited = await call(client, "wb_wait", task_id=tid, timeout_seconds=0)
            self.assertTrue(waited["found"])
            self.assertFalse(waited["finished"])
            self.assertTrue(waited["timed_out"])
            self.assertEqual(waited["run"]["run_id"], "r")
            self.assertTrue((await call(client, "wb_doctor"))["ok"])
            redacted = await call(client, "wb_doctor", redact=True)
            self.assertTrue(redacted["redacted"])
            self.assertEqual(redacted["profile"]["path"], "<redacted>")
            self.assertEqual(redacted["account"]["user_id"], "<redacted>")
            missing = await client.call_tool("wb_get", {"task_id": str(uuid.uuid4())})
            self.assertTrue(missing.isError)
            self.assertIn("TASK_NOT_FOUND: ", missing.content[0].text)
            self.assertEqual(missing.structuredContent["code"], "TASK_NOT_FOUND")
            self.assertTrue(missing.structuredContent["message"])
            self.assertFalse(missing.structuredContent["retryable"])
            self.assertEqual(missing.structuredContent["details"], {})
            bad_args = await client.call_tool("wb_get", {"task_id": tid, "offset": 5})
            self.assertTrue(bad_args.isError)
            self.assertEqual(bad_args.structuredContent["code"], "INVALID_ARGUMENT")
            self.assertFalse(bad_args.structuredContent["retryable"])
            bad_type = await client.call_tool("wb_wait", {"task_id": tid, "timeout_seconds": "soon"})
            self.assertTrue(bad_type.isError)
            self.assertEqual(bad_type.structuredContent["code"], "INVALID_ARGUMENT")
            self.assertFalse(bad_type.structuredContent["retryable"])
            self.assertTrue(bad_type.structuredContent["details"]["errors"])
            lean = await call(client, "wb_get", task_id=tid)
            self.assertFalse(lean["runs"][0].get("output"))
            self.assertEqual(lean["runs"][0]["output_chars"], len(text))
            self.assertEqual(lean["prompt"], "仅回答 OK（更新后）")
            result = await call(client, "wb_get", task_id=tid, include_output=True)
            self.assertEqual(result["reasoning_effort"], "low")
            first = result["runs"][0]
            second = await call(client, "wb_get", task_id=tid, run_id=first["run_id"],
                                offset=first["next_offset"], include_output=True)
            self.assertEqual(first["output"] + second["runs"][0]["output"], text)
            page_doc = json.loads((await client.read_resource(
                AnyUrl(f"workbuddy://tasks/{tid}/runs/r/pages/{first['next_offset']}"))).contents[0].text)
            self.assertEqual(page_doc["output"], second["runs"][0]["output"])
        async with connect(*args, "--write") as client:
            self.assertEqual((await call(client, "wb_pause", task_id=tid))["status"], "PAUSED")
            self.assertTrue((await call(client, "wb_delete", task_id=tid))["deleted"])
            self.assertEqual((await call(client, "wb_list"))["tasks"], [])
            deleted_doc = json.loads((await client.read_resource(AnyUrl("workbuddy://tasks/deleted"))).contents[0].text)
            deleted_row = next(task for task in deleted_doc["tasks"] if task["id"] == tid)
            self.assertTrue(deleted_row["deleted"])


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve(strict=True)
    if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith("wb-mcp-test-"):
        raise ValueError("Expected a disposable test profile")
    with patch.dict(SCHEMA, TEST_HASHES if "--synthetic" in sys.argv else {}):
        serve(Tasks(root, root / "state", write="--write" in sys.argv))
