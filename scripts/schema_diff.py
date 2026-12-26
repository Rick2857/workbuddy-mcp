"""Compare a WorkBuddy backup's task-table DDL with what this bridge accepts.

Usage: python scripts/schema_diff.py <static-copy.db> [--baseline <older-copy.db>]

Read-only: the copy is opened with immutable=1 and never written. The live database
under %USERPROFILE%\\.workbuddy-ai is refused, because a static copy is the only safe
input. Exit code 0 means the bridge would accept this copy: either the verified DDL hash
matched, or every column and constraint the bridge uses is still compatible (additive
drift). Exit code 1 means the bridge would refuse, with the reason printed.
"""
import argparse
import difflib
import hashlib
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import _path  # noqa: F401  (adds the repository root to sys.path)
from workbuddy_mcp.errors import BridgeError
from workbuddy_mcp.tasks import DEPENDENCY_TABLES, HOME, SCHEMA, VERIFIED_VERSIONS, VERSION, check_table_columns


def read_schema(path):
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute("""SELECT type,name,tbl_name,sql FROM sqlite_master
                             WHERE type IN ('table','trigger') ORDER BY type,name""").fetchall()
    return {name: dict(type=kind, table=tbl_name, sql=sql) for kind, name, tbl_name, sql in rows}


def print_table(db, table, expected, current, baseline):
    entry = current.get(table)
    actual = hashlib.sha256(entry["sql"].encode()).hexdigest() if entry and entry["sql"] else None
    exact = actual == expected
    print(("match" if exact else "DIFF ") + f" {table}")
    print(f"      expected {expected}")
    print(f"      actual   {actual}")
    if baseline is not None:
        old = (baseline.get(table) or {}).get("sql") or ""
        new = entry["sql"] if entry else ""
        diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(),
                                         fromfile=f"baseline/{table}", tofile=f"current/{table}", lineterm=""))
        print("\n".join("      " + line for line in diff) if diff else "      (no DDL change)")
    if exact:
        print("      accepted: verified DDL hash")
        return True
    try:
        check_table_columns(db, table)
    except BridgeError as error:
        print(f"      refused: {error.message}")
        return False
    print("      accepted: required columns and INSERT constraints are compatible (additive drift)")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("database", type=Path, help="static copy of workbuddy.db")
    parser.add_argument("--baseline", type=Path, help="older copy; prints a DDL diff against it")
    options = parser.parse_args()
    if options.database.resolve() == (HOME / "workbuddy.db").resolve():
        raise SystemExit("拒绝读取运行中的数据库，请先复制一份静态备份再比较")
    if options.baseline is not None and options.baseline.resolve() == (HOME / "workbuddy.db").resolve():
        raise SystemExit("拒绝读取运行中的数据库作为 --baseline，请先复制一份静态备份再比较")
    if not options.database.is_file():
        raise SystemExit(f"找不到数据库文件 {options.database}")
    if options.baseline is not None and not options.baseline.is_file():
        raise SystemExit(f"找不到基线数据库文件 {options.baseline}")
    current = read_schema(options.database)
    baseline = read_schema(options.baseline) if options.baseline else None
    uri = options.database.resolve().as_uri() + "?mode=ro&immutable=1"
    accepted = True
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for table, expected in SCHEMA.items():
            accepted = print_table(db, table, expected, current, baseline) and accepted
        for table in DEPENDENCY_TABLES:
            try:
                check_table_columns(db, table)
            except BridgeError as error:
                print(f"REFUSED {table}: {error.message}")
                accepted = False
            else:
                print(f"ok      {table}: required columns are compatible")
    extra = sorted(set(current) - set(SCHEMA) - set(DEPENDENCY_TABLES))
    triggers = sorted(name for name, entry in current.items() if entry["type"] == "trigger")
    blocking = sorted(name for name, entry in current.items()
                      if entry["type"] == "trigger" and entry["table"] == "automations")
    if extra:
        print(f"extra {len(extra)} unverified object(s): {', '.join(extra)}")
    if triggers:
        print(f"note  triggers present: {', '.join(triggers)}")
    if blocking:
        print(f"refused: trigger(s) on automations stop every bridge call: {', '.join(blocking)}")
        accepted = False
    print(f"bridge {'ACCEPTS' if accepted else 'REFUSES'} this copy; "
          f"latest verified WorkBuddy {VERSION} (verified: {', '.join(VERIFIED_VERSIONS)})")
    return 0 if accepted else 1


if __name__ == "__main__":
    sys.exit(main())
