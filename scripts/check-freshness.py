#!/usr/bin/env python3
"""Fail when the newest real (non-synthetic) fleet record is too old.

Reads latest_published_at from an index built by scripts/build-index.sh and
exits 1 when it is older than --max-age-hours (default 24), or missing. A
failed pages deploy already opens an issue; this covers the other stale case
in runbooks/pages-deploy-failed.md: the site deploys, but the hub has stopped
committing records. The hub commits hourly, so a day without a record means
publishing has stopped, not that the fleet was quiet.

Usage: check-freshness.py [--max-age-hours N] [index.json]

Stdlib only. Prints one line: the status, latest_published_at and its age.
"""
import argparse
import datetime as dt
import json
import sys


def parse_ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def check(index, max_age_h, now):
    """Return (ok, message) for an index dict."""
    latest = index.get("latest_published_at")
    if not latest:
        return False, "stale: index has no latest_published_at (no real records)"
    try:
        age_h = (now - parse_ts(latest)).total_seconds() / 3600
    except (TypeError, ValueError):
        return False, f"stale: latest_published_at={latest!r} is not a UTC timestamp"
    status = "fresh" if age_h <= max_age_h else "stale"
    return status == "fresh", f"{status}: latest_published_at={latest} age_h={age_h:.1f} max_age_h={max_age_h:g}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-age-hours", type=float, default=24.0)
    ap.add_argument("index", nargs="?", default="data/index.json")
    args = ap.parse_args(argv)
    with open(args.index) as f:
        index = json.load(f)
    ok, msg = check(index, args.max_age_hours, dt.datetime.now(dt.timezone.utc))
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
