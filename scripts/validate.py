#!/usr/bin/env python3
"""Validate an array of benchmark records against the result schema.

usage: validate.py schema.json records.json [--quarantine quarantine.json]

Without --quarantine, exits 1 when any record fails: fail-closed, for local
checks and the sample data. With --quarantine (how scripts/build-index.sh
calls it, #181), the failing records are collected instead: each is written to
the quarantine file as {"id", "errors": [{"path", "message"}]}, the exit code
is 0, and scripts/build-index.py --exclude drops them from data/index.json so
one schema-skewed record no longer stops publication for every hive. A record
that fails and has no usable id cannot be excluded, so it still fails the
build rather than be published unvalidated.
"""
import datetime as dt
import json
import re
import sys

from jsonschema import Draft202012Validator, FormatChecker

# RFC 3339 date-time, the JSON Schema "date-time" format.
_DATE_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[Tt](\d{2}:\d{2}:\d{2})(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$")


def is_date_time(value):
    if not isinstance(value, str):
        return True
    m = _DATE_TIME.match(value)
    if not m:
        return False
    date, time, _, offset = m.groups()
    offset = "+00:00" if offset in ("Z", "z") else offset
    try:
        dt.datetime.fromisoformat(f"{date}T{time}{offset}")
    except ValueError:
        return False
    return True


def format_checker():
    checker = FormatChecker()
    # jsonschema only checks "date-time" when the optional rfc3339-validator
    # package is installed (CI installs plain jsonschema), and otherwise
    # silently accepts any string. published_at / opened_at / merged_at drive
    # the index month and re-publish order, so always check them.
    if "date-time" not in checker.checkers:
        checker.checks("date-time")(is_date_time)
    return checker


def main() -> int:
    args = sys.argv[1:]
    quarantine_path = None
    if "--quarantine" in args:
        i = args.index("--quarantine")
        if i + 1 >= len(args):
            print("usage: validate.py schema.json records.json [--quarantine out.json]", file=sys.stderr)
            return 2
        quarantine_path = args[i + 1]
        del args[i:i + 2]
    if len(args) != 2:
        print("usage: validate.py schema.json records.json [--quarantine out.json]", file=sys.stderr)
        return 2
    schema_path, data_path = args
    with open(schema_path) as f:
        schema = json.load(f)
    with open(data_path) as f:
        records = json.load(f)
    if isinstance(records, dict):
        records = [records]
    validator = Draft202012Validator(schema, format_checker=format_checker())
    bad = 0
    quarantined = []  # one entry per invalid record with a usable id
    unquarantinable = False
    for rec in records:
        errors = sorted(validator.iter_errors(rec), key=lambda e: list(e.path))
        if not errors:
            continue
        rid = rec.get("id")
        usable = isinstance(rid, str) and bool(rid)
        entry = {"id": rid, "errors": []} if usable else None
        for err in errors:
            bad += 1
            loc = "/".join(str(p) for p in err.path) or "<root>"
            print(f"{rid if usable else '?'}: {loc}: {err.message}", file=sys.stderr)
            if entry is not None:
                entry["errors"].append({"path": loc, "message": err.message})
        if entry is not None:
            quarantined.append(entry)
        elif quarantine_path is not None:
            # build-index.py excludes by id; a record without one cannot be
            # kept out of the index, so fail the build instead of publish it.
            unquarantinable = True
    if quarantine_path is not None:
        with open(quarantine_path, "w") as f:
            json.dump(quarantined, f)
            f.write("\n")
        print(f"validated {len(records)} records, {bad} errors, {len(quarantined)} quarantined to {quarantine_path}")
        if unquarantinable:
            print("a failing record has no usable id, so it cannot be quarantined; failing the build", file=sys.stderr)
            return 1
        return 0
    print(f"validated {len(records)} records, {bad} errors")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
