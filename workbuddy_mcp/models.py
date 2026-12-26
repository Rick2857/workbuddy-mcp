"""Local WorkBuddy model choices, filtered like the WorkBuddy task scheduler."""
import json
import os
import re
from pathlib import Path
from typing import Any, NoReturn

from .errors import BridgeError

def _shape_error(detail: str) -> NoReturn:
    raise BridgeError("MODEL_CATALOG_UNAVAILABLE",
                      f"WorkBuddy 本地模型清单无法解析（{detail}），请重新启动客户端后重试")


def _object(value: Any, detail: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _shape_error(f"{detail} 不是对象")
    return value


def _list(value: Any, detail: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        _shape_error(f"{detail} 不是列表")
    return value


def _capabilities(model: dict[str, Any]) -> dict[str, Any]:
    model_id = model["id"]
    name = model.get("name", model_id)
    if not isinstance(name, str):
        _shape_error(f"{model_id}.name")
    reasoning_value = model.get("reasoning")
    reasoning = {} if reasoning_value is None else _object(reasoning_value, f"{model_id}.reasoning")
    only = model.get("onlyReasoning", False)
    if not isinstance(only, bool):
        _shape_error(f"{model_id}.onlyReasoning")
    declared = model.get("supportsReasoning")
    if declared is not None and not isinstance(declared, bool):
        _shape_error(f"{model_id}.supportsReasoning")
    raw_efforts = _list(reasoning.get("supportedEfforts"), f"{model_id}.reasoning.supportedEfforts")
    efforts = list(dict.fromkeys(v for v in raw_efforts if isinstance(v, str)))
    supports = only or bool(declared) or bool(raw_efforts)
    disable = reasoning.get("canDisableThinking")
    if disable is not None and not isinstance(disable, bool):
        _shape_error(f"{model_id}.reasoning.canDisableThinking")
    default_effort = reasoning.get("defaultEffort")
    if default_effort is not None and not isinstance(default_effort, str):
        _shape_error(f"{model_id}.reasoning.defaultEffort")
    window_value = model.get("contextWindow")
    window = {} if window_value is None else _object(window_value, f"{model_id}.contextWindow")
    maximum = model.get("maxInputTokens")
    if maximum is not None and (type(maximum) is not int or maximum <= 0):
        _shape_error(f"{model_id}.maxInputTokens")
    raw_sizes = _list(window.get("supportedLengths"), f"{model_id}.contextWindow.supportedLengths")
    sizes = sorted({n for n in raw_sizes
                    if type(n) is int and n > 0 and (maximum is None or n <= maximum)})
    # WorkBuddy accepts an override only when the model has multiple valid presets.
    windows = sizes if len(sizes) >= 2 else []
    default = window.get("defaultLength")
    if default is not None and type(default) is not int:
        _shape_error(f"{model_id}.contextWindow.defaultLength")
    return dict(model_id=model_id, name=name,
                supports_thinking=supports,
                can_disable_thinking=supports and not only and disable is not False,
                reasoning_efforts=efforts, default_effort=default_effort,
                context_windows=windows,
                default_window=default if default in windows else (windows[0] if windows else maximum))


def catalog(profile: Path) -> dict[str, dict[str, Any]]:
    directory = profile / "product-snapshots"
    try:
        file = max(directory.glob("acc-product-config*.json"), key=lambda f: f.stat().st_mtime_ns, default=None)
    except OSError:
        file = None
    if file is None:
        raise BridgeError("MODEL_CATALOG_UNAVAILABLE",
                          "未找到 WorkBuddy 本地模型清单，请启动并登录客户端后重试")
    try:
        config = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise BridgeError("MODEL_CATALOG_UNAVAILABLE",
                          "WorkBuddy 本地模型清单无法解析，请重新启动客户端后重试") from None
    config = _object(config, "顶层")
    raw_agents = config.get("agents")
    if not isinstance(raw_agents, list):
        _shape_error("agents 不是列表")
    agents: list[dict[str, Any]] = []
    for raw in raw_agents:
        agent = _object(raw, "agents 条目")
        tags = agent.get("tags", [])
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            _shape_error("agents[].tags 不是字符串列表")
        if {"cli", "default"}.issubset(tags):
            agents.append(agent)
    if len(agents) != 1 or not agents[0].get("models"):
        raise BridgeError("MODEL_CATALOG_AMBIGUOUS", "无法确定 WorkBuddy 默认任务代理的模型清单")
    allowed_values = agents[0]["models"]
    if not isinstance(allowed_values, list) or not all(isinstance(item, str) for item in allowed_values):
        _shape_error("agents[].models 不是字符串列表")
    allowed = set(allowed_values)
    raw_models = config.get("models")
    if not isinstance(raw_models, list):
        _shape_error("models 不是列表")
    models: dict[str, dict[str, Any]] = {}
    for raw in raw_models:
        entry = _object(raw, "models 条目")
        model_id = entry.get("id")
        if not isinstance(model_id, str) or model_id not in allowed:
            continue
        if entry.get("disabled") or entry.get("supportsToolCall") is False:
            continue
        models[model_id] = _capabilities(entry)
    if not models:
        raise BridgeError("MODEL_CATALOG_EMPTY", "本机任务模型清单为空")
    return models


def parse_window(value):
    if value is None or type(value) is int:
        return value
    if isinstance(value, str):
        match = re.fullmatch(r"([0-9]{1,9})([km]?)", value.strip().lower())
        if match:
            return int(match[1]) * {"": 1, "k": 1000, "m": 1000000}[match[2]]
    raise BridgeError("INVALID_MODEL", "context_window 使用整数 token 数或十进制 K/M 档位，例如 1M",
                      {"field": "context_window", "expected": "integer tokens or a decimal K/M label"})


def _env_flag(raw: str, name: str) -> bool:
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise RuntimeError(f"{name} 必须是 true/false，实际为 {raw!r}")


def task_defaults_from_env(environ=None):
    """Bridge defaults; deployments can override them with WORKBUDDY_MCP_DEFAULT_* variables."""
    env = os.environ if environ is None else environ
    model_id = re.sub(r"\s+", "-", (env.get("WORKBUDDY_MCP_DEFAULT_MODEL") or "").strip().lower()) \
        or "deepseek-v4.1-flash"
    raw_thinking = env.get("WORKBUDDY_MCP_DEFAULT_THINKING")
    thinking = True if raw_thinking is None else _env_flag(raw_thinking, "WORKBUDDY_MCP_DEFAULT_THINKING")
    raw_effort = env.get("WORKBUDDY_MCP_DEFAULT_REASONING_EFFORT")
    if raw_effort is None:
        effort = "max" if thinking else None
    else:
        effort = raw_effort.strip().lower()
        if effort in ("", "none", "null"):
            effort = None
    if not thinking and effort is not None:
        raise RuntimeError("thinking 关闭时 WORKBUDDY_MCP_DEFAULT_REASONING_EFFORT 必须为空或 none")
    raw_window = env.get("WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW")
    if raw_window is None:
        window = 1_000_000
    elif raw_window.strip().lower() in ("", "none", "null"):
        window = None
    else:
        try:
            window = parse_window(raw_window.strip())
        except BridgeError as error:
            raise RuntimeError(f"WORKBUDDY_MCP_DEFAULT_CONTEXT_WINDOW 无效：{error.message}") from None
    return dict(model_id=model_id, thinking=thinking, reasoning_effort=effort, context_window=window)


TASK_DEFAULTS = task_defaults_from_env()


def resolve(profile, model_id=None, thinking=None, reasoning_effort=None, context_window=None):
    if model_id is None:
        model_id = TASK_DEFAULTS["model_id"]
    models = catalog(profile)
    key = re.sub(r"\s+", "-", model_id.strip().lower())
    if key not in models:
        raise BridgeError("INVALID_MODEL", "未知或不可用于定时任务的模型，请先用 wb_models 查询 model_id",
                          {"model_id": key, "available": sorted(models)})
    model = models[key]
    # Fail if the preferred model loses a preset. A different model inherits only
    # compatible defaults. Explicit overrides are always validated as supplied.
    preferred = key == TASK_DEFAULTS["model_id"]
    if thinking is None and (preferred or model["supports_thinking"]):
        thinking = TASK_DEFAULTS["thinking"]
    if reasoning_effort is None and thinking and (
            preferred or TASK_DEFAULTS["reasoning_effort"] in model["reasoning_efforts"]):
        reasoning_effort = TASK_DEFAULTS["reasoning_effort"]
    if context_window is None and (preferred or TASK_DEFAULTS["context_window"] in model["context_windows"]):
        context_window = TASK_DEFAULTS["context_window"]
    return validate(model, thinking, reasoning_effort, context_window)


def validate(model, thinking, reasoning_effort, context_window):
    key = model["model_id"]
    if thinking is not None and type(thinking) is not bool:
        raise BridgeError("INVALID_MODEL", "thinking 必须为布尔值",
                          {"model_id": key, "field": "thinking", "expected": "boolean"})
    if thinking is not None and not model["supports_thinking"]:
        raise BridgeError("INVALID_MODEL", f"{key} 未声明可设置思考模式",
                          {"model_id": key, "field": "thinking"})
    if thinking is False and reasoning_effort is not None:
        raise BridgeError("INVALID_MODEL", "关闭思考时不能指定推理强度",
                          {"model_id": key, "field": "reasoning_effort"})
    if thinking is False and not model["can_disable_thinking"]:
        raise BridgeError("INVALID_MODEL", f"{key} 的定时任务不能关闭思考",
                          {"model_id": key, "field": "thinking"})
    if reasoning_effort is not None:
        reasoning_effort = reasoning_effort.strip().lower()
        if reasoning_effort not in model["reasoning_efforts"]:
            raise BridgeError("INVALID_MODEL", f"{key} 可用推理强度为 {model['reasoning_efforts']}",
                              {"model_id": key, "field": "reasoning_effort",
                               "allowed": model["reasoning_efforts"]})
    window = parse_window(context_window)
    if window is not None and window not in model["context_windows"]:
        raise BridgeError("INVALID_MODEL", f"{key} 可选上下文窗口为 {model['context_windows']}，不支持 {window}",
                          {"model_id": key, "field": "context_window",
                           "allowed": model["context_windows"]})
    if thinking is None:
        thinking = model["supports_thinking"]
    return (key, int(thinking), reasoning_effort, window)


def check_stored(profile, row):
    if row["model_id"] is None:
        if row["model_is_thinking"] or row["reasoning_effort"] or row["context_window"] is not None:
            raise BridgeError("INVALID_MODEL", "未指定模型的任务中存在模型参数",
                              {"field": "model_id", "model_id": None})
        return
    model = catalog(profile).get(row["model_id"])
    if model is None:
        raise BridgeError("INVALID_MODEL", "模型已不在当前定时任务清单中，请重新配置",
                          {"model_id": row["model_id"], "field": "model_id"})
    # Non-reasoning models store zero even though they have no thinking control.
    flag: bool | None = bool(row["model_is_thinking"])
    if not flag and not model["supports_thinking"]:
        flag = None
    validate(model, flag, row["reasoning_effort"], row["context_window"])
