"""Schedule parsing and time conversions for WorkBuddy automation rows."""
import re
import time
from datetime import datetime, timedelta, timezone

from .errors import BridgeError

DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
RULE_ERROR = "排期规则无法识别，请在 WorkBuddy 中检查该任务的排期"


def _parse_once(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise BridgeError("INVALID_SCHEDULE", "单次任务必须使用含时区的未来 ISO 8601 时间") from None
    return dt


def now_ms():
    return time.time_ns() // 1_000_000


def iso(ms):
    if ms is not None:
        return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def schedule(when, repeat):
    if repeat == "once":
        dt = _parse_once(when)
        if dt.tzinfo is None or dt.timestamp() * 1000 <= now_ms():
            raise BridgeError("INVALID_SCHEDULE", "单次任务必须使用含时区的未来 ISO 8601 时间")
        return "once", iso(int(dt.timestamp() * 1000)), ""
    if (repeat not in ("daily", "weekdays", *DAYS) or not isinstance(when, str)
            or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", when)):
        raise BridgeError("INVALID_SCHEDULE", "重复任务使用本地时间 HH:MM 和 daily、weekdays 或 MO 至 SU")
    hour, minute = map(int, when.split(":"))
    freq = "DAILY" if repeat == "daily" else "WEEKLY;BYDAY=" + (
        "MO,TU,WE,TH,FR" if repeat == "weekdays" else repeat
    )
    return "recurring", None, f"FREQ={freq};BYHOUR={hour};BYMINUTE={minute}"


def parse_rule(rrule):
    """WorkBuddy rewrites the stored rule. Parse it defensively, never with a bare unpack."""
    if not isinstance(rrule, str):
        raise BridgeError("INVALID_SCHEDULE", RULE_ERROR)
    fields = {}
    for part in rrule.split(";"):
        if not part.strip():
            continue
        key, separator, value = part.partition("=")
        if not separator or not key.strip() or not value.strip():
            raise BridgeError("INVALID_SCHEDULE", RULE_ERROR)
        fields[key.strip().upper()] = value.strip()
    return fields


def rule_numbers(fields):
    try:
        hour, minute = int(fields["BYHOUR"]), int(fields["BYMINUTE"])
    except (KeyError, ValueError):
        raise BridgeError("INVALID_SCHEDULE", RULE_ERROR) from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise BridgeError("INVALID_SCHEDULE", RULE_ERROR)
    return hour, minute


def next_time(row):
    if row["schedule_type"] == "once":
        dt = _parse_once(row["scheduled_at"])
        if dt.tzinfo is None or dt.timestamp() * 1000 <= now_ms():
            raise BridgeError("INVALID_SCHEDULE", "单次任务已过期或时间无效")
        return int(dt.timestamp() * 1000)
    # Compute only the first occurrence. WorkBuddy advances the rule after that.
    fields = parse_rule(row["rrule"])
    hour, minute = rule_numbers(fields)
    days = tuple(value.upper() for value in fields.get("BYDAY", ",".join(DAYS)).split(",") if value)
    if not days or any(day not in DAYS for day in days):
        raise BridgeError("INVALID_SCHEDULE", RULE_ERROR)
    now = datetime.now()
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    for n in range(8):
        candidate = start + timedelta(days=n)
        if candidate > now and DAYS[candidate.weekday()] in days:
            return int(candidate.timestamp() * 1000)
    raise BridgeError("INVALID_SCHEDULE", "无可执行日期")
