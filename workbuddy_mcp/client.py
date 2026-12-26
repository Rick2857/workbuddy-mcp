"""Start the local MCP server on demand and call one tool."""
import argparse
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client

HERE = Path(__file__).resolve().parent.parent
TOOLS = {"run-once": "wb_run_once"}
ENV_PASSTHROUGH = ("WORKBUDDY_MCP_PROFILE", "WORKBUDDY_MCP_STATE", "WORKBUDDY_MCP_DEFAULT_MODEL",
                   "WORKBUDDY_MCP_DEFAULT_THINKING", "WORKBUDDY_MCP_DEFAULT_REASONING_EFFORT",
                   "WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW", "WORKBUDDY_MCP_DAILY_CREDIT_LIMIT",
                   "WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS")


@asynccontextmanager
async def connect(*args):
    env = {**get_default_environment(), "LOCALAPPDATA": os.environ["LOCALAPPDATA"]}
    env.update({name: os.environ[name] for name in ENV_PASSTHROUGH if name in os.environ})
    params = StdioServerParameters(command=sys.executable, args=["-E", "-s", "-X", "utf8", *args],
                                   cwd=str(HERE),
                                   env=env)
    async with stdio_client(params) as (source, sink):
        async with ClientSession(source, sink, read_timeout_seconds=timedelta(seconds=660)) as session:
            await session.initialize()
            yield session


async def call(session, tool, **kwargs):
    result = await session.call_tool(tool, kwargs)
    if result.isError:
        raise RuntimeError(result.content[0].text)
    return result.structuredContent


async def run():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    list_cmd = commands.add_parser("list")
    list_cmd.add_argument("--limit", type=int, default=50)
    list_cmd.add_argument("--cursor")
    list_cmd.add_argument("--include-deleted", action=argparse.BooleanOptionalAction, default=False)
    list_cmd.add_argument("--include-drifted", action=argparse.BooleanOptionalAction, default=False)
    doctor = commands.add_parser("doctor")
    doctor.add_argument("--deep", action="store_true")
    doctor.add_argument("--redact", action="store_true")
    commands.add_parser("models").add_argument("--model-id")
    create = commands.add_parser("create", help="Create a PAUSED task")
    for arg in ("name", "prompt", "when"):
        create.add_argument("--" + arg, required=True)
    create.add_argument("--repeat", default="once")
    create.add_argument("--task-id", help="UUID to make an interrupted create safe to retry")
    configure = commands.add_parser("configure", help="Replace model settings for a paused task")
    configure.add_argument("task_id")
    update = commands.add_parser("update", help="Change a paused task's name, prompt or schedule")
    update.add_argument("task_id")
    for arg in ("name", "prompt", "when", "repeat"):
        update.add_argument("--" + arg)
    for cmd in (create, configure):
        cmd.add_argument("--model-id", required=cmd is configure)
        cmd.add_argument("--thinking", action=argparse.BooleanOptionalAction, default=None)
        cmd.add_argument("--reasoning-effort")
        cmd.add_argument("--context-window")
    get = commands.add_parser("get")
    get.add_argument("task_id")
    get.add_argument("--run-id")
    get.add_argument("--offset", type=int, default=0)
    get.add_argument("--runs-limit", type=int, default=1)
    get.add_argument("--include-output", action=argparse.BooleanOptionalAction, default=False)
    get.add_argument("--page-size", type=int, default=4000)
    get.add_argument("--include-evidence", action=argparse.BooleanOptionalAction, default=True)
    get.add_argument("--runs-cursor", help="previous next_runs_cursor to read older runs")
    get.add_argument("--include-deleted", action=argparse.BooleanOptionalAction, default=False)
    for action in ("enable", "pause", "delete"):
        commands.add_parser(action).add_argument("task_id")
    commands.add_parser("run-once", help="Ask WorkBuddy for one immediate run").add_argument("task_id")
    wait = commands.add_parser("wait", help="Wait for a run newer than a baseline to finish")
    wait.add_argument("task_id")
    wait.add_argument("--after-run-id")
    wait.add_argument("--after-created-at-ms", type=int,
                      help="ignore runs created before this Unix millisecond timestamp")
    wait.add_argument("--timeout-seconds", type=int, default=60)
    options = vars(parser.parse_args())
    action = options.pop("action")
    args = [] if action in ("list", "get", "models", "doctor", "wait") else ["--write"]
    error = None
    async with connect("-m", "workbuddy_mcp.server", *args) as session:
        try:
            result = await call(session, TOOLS.get(action, "wb_" + action), **options)
        except RuntimeError as exc:
            error = str(exc)
    if error is not None:
        parser.error(error)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
