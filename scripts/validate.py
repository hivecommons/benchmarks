#!/usr/bin/env python3
"""Validate an array of benchmark records against the result schema.

usage: validate.py schema.json records.json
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
    schema_path, data_path = sys.argv[1], sys.argv[2]
    with open(schema_path) as f:
        schema = json.load(f)
    with open(data_path) as f:
        records = json.load(f)
    if isinstance(records, dict):
        records = [records]
    validator = Draft202012Validator(schema, format_checker=format_checker())
    bad = 0
    for rec in records:
        errors = sorted(validator.iter_errors(rec), key=lambda e: list(e.path))
        for err in errors:
            bad += 1
            loc = "/".join(str(p) for p in err.path) or "<root>"
            print(f"{rec.get('id', '?')}: {loc}: {err.message}", file=sys.stderr)
    print(f"validated {len(records)} records, {bad} errors")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
