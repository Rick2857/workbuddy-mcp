"""Optional local daily credit budget based on WorkBuddy's observed usage."""
import math
import os
from datetime import datetime

from .errors import BridgeError

ENV_DAILY_CREDIT_LIMIT = "WORKBUDDY_MCP_DAILY_CREDIT_LIMIT"


def daily_credit_limit():
    """Return the configured non-negative daily limit, or None when not configured."""
    raw = os.environ.get(ENV_DAILY_CREDIT_LIMIT)
    if raw is None or not raw.strip():
        return None
    try:
        limit = float(raw.strip())
    except (TypeError, ValueError):
        limit = None
    if limit is None or not math.isfinite(limit) or limit < 0:
        raise BridgeError("INVALID_CONFIGURATION",
                          f"{ENV_DAILY_CREDIT_LIMIT} 必须是非负有限数字（credits）",
                          {"env": ENV_DAILY_CREDIT_LIMIT, "value": raw})
    return limit


def local_day_start_ms(now=None):
    """Epoch milliseconds of local midnight for the current (or supplied) instant."""
    current = datetime.now().astimezone() if now is None else now
    start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp() * 1000)
