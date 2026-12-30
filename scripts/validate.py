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

Error lines and quarantine messages describe the constraint that failed, never
the record's value (#221): jsonschema's own messages embed the failing value
verbatim — for the consent rules the whole `task`/`source` object, un-consented
repo name included — and these lines reach the public CI log and the
alert-on-quarantine issue. Triage finds the record itself by id in data/
(runbooks/pages-deploy-failed.md).

Records validate independently, so a large input is checked in chunks across
worker processes (#223): pure-Python jsonschema costs ~0.3 ms a record, and the
fleet data is tens of thousands of records. Results come back in input order,
so the error lines, the quarantine file and the exit code are the same as a
serial run. VALIDATE_JOBS sets the worker count (default: the CPUs available);
VALIDATE_JOBS=1, or an input of at most PARALLEL_MIN records, runs serially.
"""
import datetime as dt
import json
import multiprocessing
import os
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


def _show(constraint):
    """Render a schema-side constraint (never record data) for a message."""
    if isinstance(constraint, str):
        return repr(constraint)
    return json.dumps(constraint, sort_keys=True, default=str)


def error_message(err):
    """A value-free rendering of a jsonschema validation error (#221).

    err.message interpolates the failing instance value — for the consent
    rules that is the entire task/source object, un-consented repo name
    included — and the lines built from it are printed to the CI log and
    carried into the alert-on-quarantine issue. Render from the validator
    keyword and the schema-side constraint instead: the schema is public,
    the record is not. Each branch names only schema-side parts; the
    fallback trusts no message jsonschema formatted for us.
    """
    keyword, constraint = err.validator, err.validator_value
    if keyword == "required":
        present = err.instance.keys() if isinstance(err.instance, dict) else ()
        missing = [name for name in constraint if name not in present]
        return "is missing required property " + ", ".join(repr(n) for n in missing)
    if keyword == "enum":
        return "is not one of the allowed values " + _show(constraint)
    if keyword == "const":
        return "is not the required value " + _show(constraint)
    if keyword == "pattern":
        return "does not match the required pattern " + _show(constraint)
    if keyword == "format":
        return "is not a valid " + _show(constraint)
    if keyword == "type":
        return "is not of type " + _show(constraint)
    if keyword == "minLength":
        return f"is shorter than {constraint} characters"
    if keyword == "maxLength":
        return f"is longer than {constraint} characters"
    if keyword == "minimum":
        return f"is less than {constraint}"
    if keyword == "maximum":
        return f"is greater than {constraint}"
    if keyword == "anyOf":
        return "does not match any allowed form"
    if keyword == "oneOf":
        return "does not match exactly one allowed form"
    if keyword == "not":
        # The consent rules land here (task carrying repo without
        # repo_consent, source carrying org without it); say what the schema
        # withholds when the forbidden subschema is that simple shape.
        if (isinstance(constraint, dict) and set(constraint) == {"required"}
                and isinstance(constraint["required"], list)):
            names = ", ".join(repr(n) for n in constraint["required"])
            return f"must not carry {names} here (the schema withholds it without consent)"
        return "is not allowed here (must not satisfy " + _show(constraint) + ")"
    if keyword == "additionalProperties":
        # The unexpected property names come from the record, so name none.
        return "has properties the schema does not allow"
    if keyword is None:
        return "failed validation"
    return "failed the " + _show(keyword) + " constraint"


# Below this many records, starting worker processes costs more than it saves.
PARALLEL_MIN = 1000
# Records per task handed to a worker.
CHUNK = 250


def make_validator(schema):
    return Draft202012Validator(schema, format_checker=format_checker())


def record_errors(validator, rec):
    """The distinct (path, message) lines for one record, in report order."""
    errors = sorted(validator.iter_errors(rec), key=lambda e: list(e.path))
    lines = []
    seen = set()
    for err in errors:
        loc = "/".join(str(p) for p in err.path) or "<root>"
        msg = error_message(err)
        # jsonschema emits one error per missing property while the
        # value-free rendering names the whole missing set, so identical
        # lines carry nothing further; report each distinct line once.
        if (loc, msg) in seen:
            continue
        seen.add((loc, msg))
        lines.append((loc, msg))
    return lines


_worker_validator = None


def _init_worker(schema):  # pragma: no cover - runs in pool workers
    global _worker_validator
    _worker_validator = make_validator(schema)


def _check_chunk(chunk):  # pragma: no cover - runs in pool workers
    return [record_errors(_worker_validator, rec) for rec in chunk]


def jobs():
    """Worker processes to use: VALIDATE_JOBS, else the CPUs available."""
    raw = os.environ.get("VALIDATE_JOBS", "")
    if raw.strip():
        try:
            return max(1, int(raw))
        except ValueError:
            return 1
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except AttributeError:  # pragma: no cover - not on Linux
        return max(1, os.cpu_count() or 1)


def all_errors(schema, records):
    """record_errors for every record, in input order, in parallel when large."""
    n = jobs()
    if n == 1 or len(records) <= PARALLEL_MIN:
        validator = make_validator(schema)
        return [record_errors(validator, rec) for rec in records]
    chunks = [records[i:i + CHUNK] for i in range(0, len(records), CHUNK)]
    n = min(n, len(chunks))
    with multiprocessing.Pool(n, initializer=_init_worker, initargs=(schema,)) as pool:
        # imap keeps input order, so the output matches a serial run.
        return [lines for chunk in pool.imap(_check_chunk, chunks) for lines in chunk]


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
    bad = 0
    quarantined = []  # one entry per invalid record with a usable id
    unquarantinable = False
    for rec, lines in zip(records, all_errors(schema, records)):
        if not lines:
            continue
        rid = rec.get("id")
        usable = isinstance(rid, str) and bool(rid)
        entry = {"id": rid, "errors": []} if usable else None
        for loc, msg in lines:
            bad += 1
            print(f"{rid if usable else '?'}: {loc}: {msg}", file=sys.stderr)
            if entry is not None:
                entry["errors"].append({"path": loc, "message": msg})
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
