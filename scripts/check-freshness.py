#!/usr/bin/env python3
"""Fail when the newest real (non-synthetic) fleet record is too old.

Reads latest_published_at from an index built by scripts/build-index.sh and
exits 1 when it is older than --max-age-hours (default 24), or missing. A
failed pages deploy already opens an issue; this covers the other stale case
in runbooks/pages-deploy-failed.md: the site deploys, but the hub has stopped
committing records. The hub commits hourly, so a day without a record means
publishing has stopped, not that the fleet was quiet.

With --per-hive it checks each real hive in index.hives[] instead, which the
fleet-wide check cannot see: one hive (spoke) stops publishing while the
others keep the aggregate fresh. A hive is "silent" when its own newest
record is older than --max-silent-days (default 14) but no older than
--dormant-days (default 90). Silent hives exit 1. Hives past --dormant-days
are listed as dormant but do not fail: by then the hive has wound down, or
an earlier alert already reported it, and alerting on it every night would
only bury a newly silent hive. A hive that opts out (benchmarks.publish:
false) stops publishing and becomes silent too, which is the point: only a
human can tell a wind-down from a broken export.

An old newest record does not by itself mean a hive stopped: a hive that is
running but opened and reviewed no new PR has nothing to publish. With
--hub-status (a saved copy of the hub's GET /api/hub/benchmarks) a hive that
contacted the hub within --max-silent-days (last_contact) is listed as idle
and does not fail. last_contact arrived with hivecommons/hive#26659 (merged
2026-12-24): a spoke with nothing new to publish still checks in with the
hub, and only a spoke running a build with that change sends one, so a
healthy hive on an older build stays silent until it upgrades. Without the
file, or while the hub or a hive is too old to report last_contact, the hive
stays silent too: unknown is never read as healthy.

Usage: check-freshness.py [--max-age-hours N] [index.json]
       check-freshness.py --per-hive [--max-silent-days N] [--dormant-days N] [--hub-status FILE] [index.json]

Stdlib only. Prints the status line first; --per-hive adds one line per
silent, idle or dormant hive with its latest_published_at, age and — where the
hive publishes consented repo names (index.hives[].repos, build-index.py) —
the repos it last worked on, so an org member can recognize the hive and
cross-check those repos' activity.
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


def load_contacts(path):
    """Return the hub's {hive_id: YYYY-MM-DD} last_contact map, or {} when unavailable."""
    try:
        with open(path) as f:
            contacts = json.load(f).get("last_contact")
    except (OSError, ValueError, AttributeError):
        contacts = None
    return contacts if isinstance(contacts, dict) else {}


def in_contact(day, max_silent_d, now):
    """True when a last_contact date is valid and no older than max_silent_d.

    A future date (skewed clock, corrupt value) is not contact either.
    """
    try:
        seen = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return False
    age_d = (now - seen).total_seconds() / 86400
    return 0 <= age_d <= max_silent_d


def check_hives(index, max_silent_d, dormant_d, now, contacts=None):
    """Return (ok, message) for the per-hive check; message is multi-line."""
    silent, idle, dormant, fresh = [], [], [], 0
    contacts = contacts or {}
    for h in index.get("hives") or []:
        if h.get("synthetic"):
            continue
        hid, latest = h.get("hive_id") or "(none)", h.get("latest_published_at")
        try:
            age_d = (now - parse_ts(latest)).total_seconds() / 86400
        except (TypeError, ValueError):
            # build-index.py always sets it; a missing value is a builder bug, so alert
            silent.append(f"  {hid} latest_published_at={latest!r} is not a UTC timestamp")
            continue
        line = f"  {hid} latest_published_at={latest} age_d={age_d:.1f}"
        repos = h.get("repos") or []
        if repos:  # consented repos from the hive's final 30 days (build-index.py); absent when the hive names no repos
            shown = ", ".join(repos[:3])
            more = f" (+{len(repos) - 3} more)" if len(repos) > 3 else ""
            line += f" repos={shown}{more}"
        if age_d <= max_silent_d:
            fresh += 1
        elif in_contact(contacts.get(hid), max_silent_d, now):
            idle.append(f"{line} last_contact={contacts[hid]}")
        elif age_d <= dormant_d:
            silent.append(line)
        else:
            dormant.append(line)
    total = fresh + len(silent) + len(idle) + len(dormant)
    status = "silent" if silent else "fresh"
    head = (f"{status}: {len(silent)} of {total} hives have not published in {max_silent_d:g}d "
            f"(dormant, not alerted: {len(dormant)} past {dormant_d:g}d; "
            f"idle, not alerted: {len(idle)} still in contact with the hub)")
    lines = [head]
    if silent:
        lines += ["silent:"] + silent
    if idle:
        lines += ["idle:"] + idle
    if dormant:
        lines += ["dormant:"] + dormant
    return not silent, "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-age-hours", type=float, default=24.0)
    ap.add_argument("--per-hive", action="store_true", help="check each hive instead of the fleet aggregate")
    ap.add_argument("--max-silent-days", type=float, default=14.0)
    ap.add_argument("--dormant-days", type=float, default=90.0)
    ap.add_argument("--hub-status", help="saved GET /api/hub/benchmarks response; hives in contact with the hub are idle, not silent")
    ap.add_argument("index", nargs="?", default="data/index.json")
    args = ap.parse_args(argv)
    if args.per_hive and args.dormant_days < args.max_silent_days:
        ap.error("--dormant-days must be >= --max-silent-days")
    with open(args.index) as f:
        index = json.load(f)
    now = dt.datetime.now(dt.timezone.utc)
    if args.per_hive:
        ok, msg = check_hives(index, args.max_silent_days, args.dormant_days, now,
                              load_contacts(args.hub_status) if args.hub_status else None)
    else:
        ok, msg = check(index, args.max_age_hours, now)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
