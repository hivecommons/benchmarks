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
record is older than --max-silent-days (default 14) and it has been out of
contact (no record and no check-in with the hub, see below) for no longer
than --dormant-days (default 30). Silent hives exit 1. Hives out of contact
past --dormant-days are listed as dormant but do not fail: the alert already
reported the hive while it was newly quiet, which is when a broken export can
still be told from a wind-down, and after that long with no record and no
check-in nobody can act on it, least of all for a hive that publishes no
org or repo name its owner could be reached by. Alerting on it every night
would only bury a newly silent hive. A dormant hive that publishes or checks
in again is fresh or idle again at once. A hive that opts out
(benchmarks.publish: false) stops publishing and becomes silent too, which
is the point: only a human can tell a wind-down from a broken export.

An old newest record does not by itself mean a hive stopped: a hive that is
running but opened and reviewed no new PR has nothing to publish. With
--hub-status (a saved copy of the hub's GET /api/hub/benchmarks) a hive that
contacted the hub within --max-silent-days (last_contact) is listed as idle
and does not fail. An older last_contact does not make a hive idle, but it
is still contact: the --dormant-days clock runs from the newer of the hive's
newest record and its last_contact. last_contact arrived with hivecommons/hive#26659 (merged
2026-12-24): a spoke with nothing new to publish still checks in with the
hub, and only a spoke running a build with that change sends one, so a
healthy hive on an older build stays silent until it upgrades. Without the
file, or while the hub or a hive is too old to report last_contact, the hive
is never idle: unknown is never read as healthy, and its clock runs from its
newest record alone.

index.hives[] holds only hives with a published record, so a hive whose export
was broken from day one is not in it. --hub-status names such hives: every
hive in the response's hives (record counts) or last_contact that is absent
from the index is listed as "never published". It exits 1, like a silent hive,
when the hub last heard from it no longer than --dormant-days ago and either
  - the hub holds records for it, so they are lost between hub and index, or
  - it has not checked in for --max-silent-days: it reached the hub, then
    stopped before its first record.
A hive that still checks in and has no records at the hub is listed only: the
hub counts an empty batch as contact, and a spoke sends one only when its
evidence is readable and holds nothing new, so it is idle, and failing on it
would alert every night without end. Neither can a hive with no usable
last_contact fail, as nothing would ever end that alert. A hive the hub counts
at 0 records had some and they were removed (runbooks/data-takedown.md), so it
is not listed. A spoke that never got one batch accepted is unknown to the hub
endpoint too, and cannot be seen from here.

The nightly workflow runs this check in a public repository's log, and a hive
that never published never agreed to appear in it: it may have opted out. The
ids of never-published hives are therefore withheld from the output, which
counts them only; --name-unpublished lists them, for a local run against a
saved hub status (runbooks/pages-deploy-failed.md, one hive never published).

published_at is stamped by the spoke's own clock. A time more than an hour
ahead of now is not evidence of a recent record: the fleet check falls back to
the other real hives, and --per-hive reads the hive as quiet.

Usage: check-freshness.py [--max-age-hours N] [index.json]
       check-freshness.py --per-hive [--max-silent-days N] [--dormant-days N] [--hub-status FILE] [--name-unpublished] [index.json]

Stdlib only. Prints the status line first; --per-hive adds one line per
silent, idle or dormant hive with its latest_published_at, age and — where the
hive publishes consented repo names (index.hives[].repos, build-index.py) —
the repos it last worked on, so an org member can recognize the hive and
cross-check those repos' activity. Never-published hives are counted only —
their ids stay out of this log, which the nightly workflow makes public —
unless --name-unpublished (a local run) lists each with its hub record count
and last contact. When --hub-status is given but its file
has no readable last_contact, a ::warning::hub status unavailable line is
appended after the status line: no hive can be listed as idle.
"""
import argparse
import datetime as dt
import json
import sys

SECONDS_PER_DAY = 86400
# A hive whose newest record is older than this is quiet: idle when it is in
# contact with the hub, silent (alerting) when it is not.
DEFAULT_MAX_SILENT_DAYS = 14.0
# A quiet hive out of contact (no record, no check-in) for longer than this is
# dormant and no longer alerts. Override with --dormant-days.
DEFAULT_DORMANT_DAYS = 30.0
# Clock skew tolerated on published_at before it counts as future-dated.
MAX_SKEW_HOURS = 1.0


def parse_ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def is_future(ts, now):
    """Return True when ts is a timestamp further ahead of now than clock skew explains."""
    try:
        return (parse_ts(ts) - now).total_seconds() > MAX_SKEW_HOURS * 3600
    except (TypeError, ValueError):
        return False


def check(index, max_age_h, now):
    """Return (ok, message) for an index dict."""
    latest = index.get("latest_published_at")
    if not latest:
        return False, "stale: index has no latest_published_at (no real records)"
    note = ""
    if is_future(latest, now):
        note = f" (ignored future-dated latest_published_at={latest})"
        latest = max((h["latest_published_at"] for h in index.get("hives") or []
                      if not h.get("synthetic") and h.get("latest_published_at")
                      and not is_future(h["latest_published_at"], now)), default=None)
        if not latest:
            return False, "stale: no real record with a past timestamp" + note
    try:
        age_h = (now - parse_ts(latest)).total_seconds() / 3600
    except (TypeError, ValueError):
        return False, f"stale: latest_published_at={latest!r} is not a UTC timestamp" + note
    status = "fresh" if age_h <= max_age_h else "stale"
    return status == "fresh", f"{status}: latest_published_at={latest} age_h={age_h:.1f} max_age_h={max_age_h:g}{note}"


def load_hub_status(path):
    """Return the hub's ({hive_id: YYYY-MM-DD} last_contact, {hive_id: record count} hives).

    Either is None when unavailable.
    """
    try:
        with open(path) as f:
            status = json.load(f)
    except (OSError, ValueError):
        status = None
    if not isinstance(status, dict):
        return None, None
    contacts, counts = status.get("last_contact"), status.get("hives")
    return (contacts if isinstance(contacts, dict) else None,
            counts if isinstance(counts, dict) else None)


def contact_age_days(day, now):
    """Return the age in days of a last_contact date, or None when it is not contact.

    A missing or malformed date is not contact, and neither is a future one
    (skewed clock, corrupt value).
    """
    try:
        seen = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None
    age_d = (now - seen).total_seconds() / SECONDS_PER_DAY
    return age_d if age_d >= 0 else None


def never_published(index, max_silent_d, dormant_d, now, contacts, counts):
    """Return (alerted, listed) lines for hives the hub knows and the index lacks."""
    indexed = {h.get("hive_id") for h in index.get("hives") or []}
    alerted, listed = [], []
    for hid in sorted((set(contacts) | set(counts)) - indexed):
        records = counts.get(hid)
        if records == 0:  # had records, all removed: a takedown, not a broken export
            continue
        contact_d = contact_age_days(contacts.get(hid), now)
        line = f"  {hid} hub_records={records or 0}"
        if contact_d is None:
            listed.append(line + " last_contact=unknown")
            continue
        line += f" last_contact={contacts[hid]}"
        if contact_d <= dormant_d and (records or contact_d > max_silent_d):
            alerted.append(line)
        else:
            listed.append(line)
    return alerted, listed


def check_hives(index, max_silent_d, dormant_d, now, contacts=None, counts=None,
                name_unpublished=False):
    """Return (ok, message) for the per-hive check; message is multi-line.

    The ids of never-published hives appear only when name_unpublished is
    True: the nightly workflow prints this output in a public log, and a hive
    that never published never agreed to appear in it.
    """
    silent, idle, dormant, fresh = [], [], [], 0
    contacts, counts = contacts or {}, counts or {}
    for h in index.get("hives") or []:
        if h.get("synthetic"):
            continue
        hid, latest = h.get("hive_id") or "(none)", h.get("latest_published_at")
        try:
            age_d = (now - parse_ts(latest)).total_seconds() / SECONDS_PER_DAY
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
        future = is_future(latest, now)
        if future:
            line += " (future-dated)"
        contact_d = contact_age_days(contacts.get(hid), now)
        if contact_d is not None:
            line += f" last_contact={contacts[hid]}"
        # out of contact since the newer of the newest record and the last check-in
        if future:  # the record says nothing about when the hive last published
            quiet_d = 0 if contact_d is None else contact_d
        else:
            quiet_d = age_d if contact_d is None else min(age_d, contact_d)
        if not future and age_d <= max_silent_d:
            fresh += 1
        elif contact_d is not None and contact_d <= max_silent_d:
            idle.append(line)
        elif quiet_d <= dormant_d:
            silent.append(line)
        else:
            dormant.append(line)
    total = fresh + len(silent) + len(idle) + len(dormant)
    unpublished, unpublished_ok = never_published(index, max_silent_d, dormant_d, now, contacts, counts)
    ok = not silent and not unpublished
    status = "fresh" if ok else "silent"
    head = (f"{status}: {len(silent)} of {total} hives have not published in {max_silent_d:g}d "
            f"(dormant, not alerted: {len(dormant)} out of contact past {dormant_d:g}d; "
            f"idle, not alerted: {len(idle)} still in contact with the hub)")
    if unpublished or unpublished_ok:
        head += (f"; {len(unpublished) + len(unpublished_ok)} more known to the hub have never published "
                 f"({len(unpublished)} alerted)")
    lines = [head]
    if silent:
        lines += ["silent:"] + silent
    if unpublished and name_unpublished:
        lines += ["never published:"] + unpublished
    if unpublished and not name_unpublished:
        # counts only: the workflow log is public, and a hive that never
        # published may have opted out of ever appearing in it
        lines.append(f"never published: {len(unpublished) + len(unpublished_ok)} known to the hub, "
                     f"{len(unpublished)} alerted (hive ids withheld: this log is public and a hive "
                     "that never published may have opted out; run locally with "
                     "--name-unpublished to list them)")
    if idle:
        lines += ["idle:"] + idle
    if dormant:
        lines += ["dormant:"] + dormant
    if unpublished_ok:
        if name_unpublished:
            lines += ["never published, not alerted:"] + unpublished_ok
        elif not unpublished:
            # the alerted branch above already printed the combined count
            lines.append(f"never published, not alerted: {len(unpublished_ok)} known to the hub, "
                         "0 alerted (hive ids withheld from this public log; run locally with "
                         "--name-unpublished to list them)")
    return ok, "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-age-hours", type=float, default=24.0)
    ap.add_argument("--per-hive", action="store_true", help="check each hive instead of the fleet aggregate")
    ap.add_argument("--max-silent-days", type=float, default=DEFAULT_MAX_SILENT_DAYS,
                    help="a hive whose newest record is older than this is quiet: idle when it is in contact with the hub, silent (alerting) when it is not")
    ap.add_argument("--dormant-days", type=float, default=DEFAULT_DORMANT_DAYS,
                    help="a hive with no record and no hub check-in for longer than this is dormant, not silent")
    ap.add_argument("--hub-status", help="saved GET /api/hub/benchmarks response; hives in contact with the hub are idle, not silent, "
                         "and hives missing from the index are reported as never published")
    ap.add_argument("--name-unpublished", action="store_true",
                    help="with --per-hive, list the hive ids of never-published hives; meant for a local "
                         "run, since the nightly workflow log is public and a hive that never published "
                         "may have opted out of appearing in it")
    ap.add_argument("index", nargs="?", default="data/index.json")
    args = ap.parse_args(argv)
    if args.per_hive and args.dormant_days < args.max_silent_days:
        ap.error("--dormant-days must be >= --max-silent-days")
    with open(args.index) as f:
        index = json.load(f)
    now = dt.datetime.now(dt.timezone.utc)
    if args.per_hive:
        contacts, counts = load_hub_status(args.hub_status) if args.hub_status else (None, None)
        ok, msg = check_hives(index, args.max_silent_days, args.dormant_days, now, contacts, counts,
                              name_unpublished=args.name_unpublished)
        if args.hub_status and contacts is None:
            # otherwise a failed fetch reads exactly like hives that stopped checking in
            msg += ("\n::warning::hub status unavailable (no readable last_contact in --hub-status file): "
                    "no hive can be listed as idle, so a silent hive may still be in contact with the hub")
    else:
        ok, msg = check(index, args.max_age_hours, now)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
