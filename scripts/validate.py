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

Error messages are built by describe_error(): they describe the failure from
the schema side (validator keyword and constraint) and never echo the failing
record's value. The lines this prints reach the public CI log, and via
scripts/build-index.sh's `quarantined` step output the public
`benchmarks: records quarantined from the index` alert issue — a record is
quarantined precisely because it failed validation, including the consent
rule, so its raw values must not be published there (#221).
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


# Cap on a rendered error description. The descriptions only contain schema
# data (keyword, constraint), which the schema file already publishes, so
# this is a backstop against a pathological schema, not a privacy measure.
_MAX_DESCRIPTION = 300

# Composite keywords: rendered without the constraint, because their
# validator_value is a list of whole subschemas.
_ALTERNATIVES = {
    "anyOf": "any of the schema's alternatives",
    "oneOf": "exactly one of the schema's alternatives",
    "allOf": "all of the schema's constraints",
}

# Numeric/size bounds: rendered as keyword=value, both from the schema.
_BOUNDS = frozenset((
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minLength", "maxLength", "minItems", "maxItems",
    "minProperties", "maxProperties", "multipleOf",
))


def describe_error(err):
    """Render a jsonschema error without the record's value.

    jsonschema's own err.message embeds the failing instance value verbatim
    (for an object or array parent, the whole subtree), and unbounded in
    length. Those messages feed the public CI log and the quarantine alert
    issue, so a record withheld for naming a repo without consent would have
    that name echoed into both (#221). Describe the failure from the schema
    side instead: the validator keyword and its constraint, which the schema
    file already publishes. Never render err.instance or err.message.
    """
    kind, constraint = err.validator, err.validator_value
    if kind == "required":
        # validator_value is the schema's full required list; the missing
        # names are the ones the parent object lacks (membership check only).
        parent = err.instance if isinstance(err.instance, dict) else {}
        missing = sorted(p for p in constraint if isinstance(p, str) and p not in parent)
        if missing:
            return f"missing required property: {', '.join(missing)}"
        return "missing a required property"
    if kind in _ALTERNATIVES:
        return f"value is not valid under {_ALTERNATIVES[kind]}"
    if kind in _BOUNDS:
        return f"value violates the schema bound {kind}={json.dumps(constraint)}"
    if kind == "pattern":
        return f"value does not match the schema pattern {json.dumps(constraint)}"
    if kind == "format":
        return f"value is not a valid {constraint}"
    if kind == "type":
        names = constraint if isinstance(constraint, str) else " or ".join(constraint)
        return f"value is not of type {names}"
    if kind == "enum":
        return "value is not one of the schema's allowed values"
    if kind == "const":
        return "value does not equal the schema's constant"
    if kind == "not":
        return f"value matches a shape the schema forbids here (must not match {json.dumps(constraint)})"
    if kind == "additionalProperties":
        # The unexpected property names come from the record, so name none.
        return "value has a property the schema does not allow"
    return f"value fails the schema's {kind} constraint"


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
        seen = set()
        for err in errors:
            loc = "/".join(str(p) for p in err.path) or "<root>"
            # Value-free by construction (see describe_error): these lines
            # reach the public log and the quarantine alert issue (#221).
            message = describe_error(err)[:_MAX_DESCRIPTION]
            # jsonschema reports one error per missing required property; the
            # schema-side rendering names them all at once, so drop repeats.
            if (loc, message) in seen:
                continue
            seen.add((loc, message))
            bad += 1
            print(f"{rid if usable else '?'}: {loc}: {message}", file=sys.stderr)
            if entry is not None:
                entry["errors"].append({"path": loc, "message": message})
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
