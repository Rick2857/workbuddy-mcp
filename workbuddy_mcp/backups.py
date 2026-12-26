"""Checked, pruned SQLite backups for bridge writes."""
import math
import os
import sqlite3
import time
from contextlib import closing

from .errors import BridgeError
from .schema import check_schema

KEEP_BACKUPS = 20
ENV_MAX_AGE_DAYS = "WORKBUDDY_MCP_BACKUP_MAX_AGE_DAYS"


def backup_max_age_days():
    """Optional maximum age for bridge snapshots; None keeps only the count limit."""
    raw = os.environ.get(ENV_MAX_AGE_DAYS)
    if raw is None or not raw.strip():
        return None
    try:
        days = float(raw.strip())
    except (TypeError, ValueError):
        days = None
    if days is None or not math.isfinite(days) or days <= 0:
        raise BridgeError("INVALID_CONFIGURATION",
                          f"{ENV_MAX_AGE_DAYS} 必须是大于 0 的有限天数",
                          {"env": ENV_MAX_AGE_DAYS, "value": raw})
    return days


def snapshot(db, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open("xb"):
            pass
    except FileExistsError:
        raise BridgeError("BACKUP_FAILED", "备份文件名冲突，已停止写入") from None
    try:
        with closing(sqlite3.connect(destination)) as out:
            db.backup(out)
            if out.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise BridgeError("BACKUP_FAILED", "备份校验失败")
            check_schema(out)
    except BaseException:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def prune_backups(directory, keep=KEEP_BACKUPS):
    """Drop older bridge snapshots. Names are ours, so unrelated files and the newest stay."""
    if keep <= 0:
        return []
    max_age_days = backup_max_age_days()
    cutoff = time.time() - max_age_days * 86400 if max_age_days is not None else None
    files = sorted(directory.glob("before-*.db"), key=lambda path: path.name)
    newest = set(files[-keep:])
    removed = []
    for old in files:
        try:
            too_old = cutoff is not None and old.stat().st_mtime < cutoff
        except OSError:
            continue
        if old in newest and not too_old:
            continue
        try:
            old.unlink()
            removed.append(old.name)
        except OSError:
            # Another writer may still hold the file; the next write retries.
            continue
    return removed
