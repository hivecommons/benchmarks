#!/usr/bin/env python3
"""Aggregate data/**/*.json records into data/index.json.

The browser never sees raw records: index.json holds pre-aggregated cells at
the grain (org, hive_id, month, role, kind, harness, runtime, acmm, provider,
model, vendor, canonical, effort, synthetic, size) plus per-hive totals.
`size` carries task.size.bucket for issue-fix records only ("" otherwise, and
"" for an issue-fix record with no bucket), so the site can apply the
METHODOLOGY.md §1 rule that an issue-fix record without a size bucket is
stored but not ranked; other kinds never split cells on size. provider
and model are the id as reported; vendor/canonical/effort are the folded
reading (scripts/modelid.py, mirroring hive's pkg/modelfamily.Resolve) so
the site shows one row per model however the CLI spelled it. Wall-clock is kept as a 12-bucket
log-scale histogram so the site can report a median without raw values.

Cost: records lacking an attributed cost get a fleet_model_median estimate
here (costlib.fill_fleet_medians) so the site can show cost per merged PR per
model; the basis mix is kept per cell (cost_basis_n) and exposed under
cost_medians so the methodology section can show what was imputed.

Quarantine (#181): records that fail schema validation are excluded from the
index rather than failing the build. scripts/build-index.sh validates the
record set this script derives (--records mode), scripts/validate.py
--quarantine writes the failing ids, and --exclude reads that file here, so
one skewed record costs only its own row on the site instead of freezing
publication for every hive. Duplicate ids and files that are not valid JSON
still fail the build.
"""
import collections
import costlib
import datetime as dt
import glob
import json
import modelid
import os
import sys

# wall-clock buckets in hours (upper bounds); last is open-ended
WALL_BUCKETS_H = [0.25, 0.5, 1, 2, 4, 8, 24, 48, 96, 168, 336, 720]

# duplicate ids listed in the log before "... and N more", the same bound
# scripts/build-index.sh puts on the quarantine list
MAX_DUPLICATES_LISTED = 500


def bucket(wall_s):
    h = wall_s / 3600
    for i, ub in enumerate(WALL_BUCKETS_H):
        if h <= ub:
            return i
    return len(WALL_BUCKETS_H)


def load(root):
    """Every record under root as (path, record), so a later failure can name
    the file a record came from."""
    recs = []
    for path in sorted(glob.glob(os.path.join(root, "**", "*.json"), recursive=True)):
        if os.path.basename(path) == "index.json":
            continue
        with open(path) as f:
            try:
                data = json.load(f)
            except ValueError as e:
                # the decoder reports line and column but not which of the files
                raise ValueError(f"{path}: not valid JSON: {e}") from e
        recs.extend((path, r) for r in (data if isinstance(data, list) else [data]))
    return recs


def _republish_key(r):
    return (r.get("published_at") or "", json.dumps(r, sort_keys=True))


def _hive_id(r):
    src = r.get("source")
    return src.get("hive_id") if isinstance(src, dict) else None


def observed_after_window(merged_at, published_at):
    """True when published_at is at least 14 days after merged_at (METHODOLOGY.md section 2)."""
    fmt = "%Y-%m-%dT%H:%M:%SZ"  # schema pins this form
    try:
        return dt.datetime.strptime(published_at, fmt) >= dt.datetime.strptime(merged_at, fmt) + dt.timedelta(days=14)
    except (TypeError, ValueError):
        return False


def collapse_republished(recs):
    """Keep only the latest re-publish of a record from the same hive.

    Record ids are stable, so a hive re-publishing the same id (e.g. a PR
    opened in one month and merged in the next lands in both month files)
    supersedes the earlier copy: the latest published_at wins, ties broken on
    the record JSON. Records without a hive_id are kept as-is so duplicate ids
    across hives (or without one) are still rejected by main(). Takes and
    returns load()'s (path, record) pairs.
    """
    out, pos = [], {}
    for path, r in recs:
        hive = _hive_id(r)
        if not hive:
            out.append((path, r))
            continue
        k = (r.get("id"), hive)
        i = pos.get(k)
        if i is None:
            pos[k] = len(out)
            out.append((path, r))
        elif _republish_key(r) > _republish_key(out[i][1]):
            out[i] = (path, r)
    return out


def report_duplicates(dupes):
    """Print every copy of each duplicate id with the file, hive and publish
    time it came from (#209). `dupes` maps id -> [(path, record), ...]."""
    print(f"duplicate ids: {len(dupes)}", file=sys.stderr)
    for rid, copies in list(dupes.items())[:MAX_DUPLICATES_LISTED]:
        for path, r in copies:
            print(f"{rid}: {path} (hive_id={_hive_id(r) or 'missing'}, "
                  f"published_at={r.get('published_at') or 'missing'})", file=sys.stderr)
    if len(dupes) > MAX_DUPLICATES_LISTED:
        print(f"... and {len(dupes) - MAX_DUPLICATES_LISTED} more duplicate id(s)", file=sys.stderr)


def unique_records(root, exclude=()):
    """The one record set both validation (build-index.sh) and the index use.

    Loads every record, collapses re-publishes and rejects duplicate ids.
    Returns None (after reporting every copy) when duplicates remain. `exclude`
    drops the records validation quarantined, by id, after the duplicate
    check (#181): the index never publishes a record that failed validation.
    """
    by_id = collections.defaultdict(list)
    pairs = collapse_republished(load(root))
    for path, r in pairs:
        by_id[r.get("id")].append((path, r))
    dupes = {i: copies for i, copies in by_id.items() if len(copies) > 1}
    if dupes:
        report_duplicates(dupes)
        return None
    return [r for _, r in pairs if r.get("id") not in exclude]


def load_exclude(path):
    """Read the quarantine file scripts/validate.py --quarantine wrote: a JSON
    array of {"id", "errors": [...]} entries. Returns the set of record ids to
    keep out of the index. An empty file (validation was skipped) or a missing
    one excludes nothing."""
    if not path or not os.path.exists(path):
        return set()
    with open(path) as f:
        content = f.read()
    if not content.strip():
        return set()
    return {e["id"] for e in json.loads(content) if isinstance(e.get("id"), str)}


def registered_keys(keys_dir):
    """Hive hashes with a key in the signing-key registry (keys/<hive_hash>.pub,
    keys/README.md). A missing directory — or a path that is not a directory,
    e.g. --keys naming a regular file — registers nothing, like --exclude with
    a missing file."""
    if not os.path.isdir(keys_dir):
        return set()
    return {n[:-len(".pub")] for n in os.listdir(keys_dir)
            if n.endswith(".pub") and os.path.isfile(os.path.join(keys_dir, n))}


def write_records(root, out_path):
    """--records mode: write unique_records() as a JSON array for validation."""
    recs = unique_records(root)
    if recs is None:
        return 1
    with open(out_path, "w") as f:
        json.dump(recs, f)
        f.write("\n")
    return 0


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "--records":
        if len(argv) != 3:
            print("usage: build-index.py --records <root> <out.json>", file=sys.stderr)
            return 2
        return write_records(argv[1], argv[2])
    usage = "usage: build-index.py [--exclude quarantine.json] [--keys dir] [root] [out.json]"
    exclude_path, keys_dir, rest, i = None, None, [], 0
    while i < len(argv):
        if argv[i] in ("--exclude", "--keys"):
            if i + 1 >= len(argv):
                print(usage, file=sys.stderr)
                return 2
            if argv[i] == "--exclude":
                exclude_path = argv[i + 1]
            else:
                keys_dir = argv[i + 1]
            i += 2
        else:
            rest.append(argv[i])
            i += 1
    if len(rest) > 2:
        print(usage, file=sys.stderr)
        return 2
    root = rest[0] if rest else "data"
    out_path = rest[1] if len(rest) > 1 else os.path.join(root, "index.json")
    # the signing-key registry sits beside the data root (keys/ next to data/)
    registered = registered_keys(keys_dir or os.path.join(os.path.dirname(os.path.abspath(root)), "keys"))
    recs = unique_records(root, load_exclude(exclude_path))
    if recs is None:
        return 1

    medians = costlib.fill_fleet_medians(recs)
    now = dt.datetime.now(dt.timezone.utc)
    # a revert can be linked for 14 days after the merge; until then false means "not yet known"
    revert_cutoff = (now - dt.timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cells = {}
    hives = {}
    for r in recs:
        src, ag, md, task, out, q = r.get("source", {}), r.get("agent", {}), r.get("model", {}), r.get("task", {}), r.get("outcome", {}), r.get("quality", {})
        month = (out.get("merged_at") or out.get("opened_at") or r["published_at"])[:7]
        acmm = task.get("acmm_level", q.get("acmm_level"))
        canonical, vendor, effort = modelid.resolve_record_model(md)
        kind = task.get("kind", "")
        # METHODOLOGY.md §1: issue-fix records need task.size.bucket to be rankable,
        # so the bucket is part of their cell grain; other kinds fold it away.
        size = (task.get("size") or {}).get("bucket", "") if kind == "issue-fix" else ""
        key = (src.get("org", ""), src.get("hive_id", ""), month, ag.get("role", ""), kind, ag.get("harness", ""),
               r.get("sandbox_runtime", ""), "" if acmm is None else str(acmm), md.get("provider", ""), md.get("name", ""),
               vendor, canonical, effort, bool(r.get("synthetic")), size)
        c = cells.get(key)
        if c is None:
            c = cells[key] = {"n": 0, "opened": 0, "merged": 0, "ci_n": 0, "ci_green": 0, "cost_n": 0, "cost_usd": 0.0, "cost_merged": 0, "cost_merged_usd": 0.0,
                              "cost_basis_n": {"reported": 0, "tokens_x_pricing": 0, "fleet_model_median": 0, "unknown": 0},
                              "revert_n": 0, "reverted": 0, "interventions": 0, "retries": 0, "wall": [0] * (len(WALL_BUCKETS_H) + 1)}
        c["n"] += 1
        if out.get("pr_opened"):
            c["opened"] += 1
        if out.get("pr_merged"):
            c["merged"] += 1
        if out.get("ci_green_first_try") in (True, False):
            c["ci_n"] += 1
            c["ci_green"] += 1 if out["ci_green_first_try"] else 0
        cost = r.get("cost") or {}
        basis = cost.get("basis") if cost.get("basis") in c["cost_basis_n"] else "unknown"
        c["cost_basis_n"][basis] += 1
        if basis != "unknown" and isinstance(cost.get("usd_est"), (int, float)):
            c["cost_n"] += 1
            c["cost_usd"] += cost["usd_est"]
            if out.get("pr_merged"):
                c["cost_merged"] += 1
                c["cost_merged_usd"] += cost["usd_est"]
        window_closed = out.get("pr_merged") and out.get("merged_at") and out["merged_at"] <= revert_cutoff
        # the exporter writes false for "no revert linked yet", so false only counts when the
        # record was published after its window closed; a recorded revert (true) always counts
        if window_closed and (q.get("reverted_within_14d") is True
                              or (q.get("reverted_within_14d") is False and observed_after_window(out["merged_at"], r["published_at"]))):
            c["revert_n"] += 1
            c["reverted"] += 1 if q["reverted_within_14d"] else 0
        c["interventions"] += out.get("human_interventions", 0) or 0
        c["retries"] += out.get("retries", 0) or 0
        if isinstance(out.get("wall_clock_s"), (int, float)) and out.get("pr_merged"):
            c["wall"][bucket(out["wall_clock_s"])] += 1

        hid = src.get("hive_id", "")
        h = hives.setdefault(hid, {"hive_id": hid, "records": 0, "attributed": 0, "authored": 0, "reviews": 0, "first": month, "last": month,
                                    "hive_version": src.get("hive_version", ""), "cluster": src.get("cluster", ""), "orgs": set(), "synthetic": bool(r.get("synthetic")),
                                    "_latest": r["published_at"], "_repos": {}})
        if r["published_at"] > h["_latest"]:  # load() reads oldest files first; keep the newest version/cluster
            h["_latest"], h["hive_version"], h["cluster"] = r["published_at"], src.get("hive_version", ""), src.get("cluster", "")
        h["records"] += 1
        h["attributed"] += 1 if task.get("repo_consent") else 0
        h["authored"] += 1 if ag.get("role") == "author" else 0
        h["reviews"] += 1 if ag.get("role") == "reviewer" else 0
        h["first"], h["last"] = min(h["first"], month), max(h["last"], month)
        if src.get("org"):
            h["orgs"].add(src["org"])
        # consented repos only: the schema publishes task.repo for public repos the
        # owner did not opt out of naming (GOVERNANCE.md rule 2)
        if task.get("repo_consent") and task.get("repo"):
            h["_repos"][task["repo"]] = max(h["_repos"].get(task["repo"], ""), r["published_at"])

    dims = ["org", "hive_id", "month", "role", "kind", "harness", "runtime", "acmm", "provider", "model", "vendor", "canonical", "effort", "synthetic", "size"]
    cell_rows = [dict(zip(dims, k), **v) for k, v in sorted(cells.items(), key=lambda kv: [str(x) for x in kv[0]])]
    for c in cell_rows:
        c["cost_usd"], c["cost_merged_usd"] = round(c["cost_usd"], 4), round(c["cost_merged_usd"], 4)
    for h in hives.values():
        h["orgs"] = sorted(h["orgs"])
        h["latest_published_at"] = h.pop("_latest")  # per-hive freshness (scripts/check-freshness.py --per-hive)
        # repos the hive worked on in its final 30 days, most recent first: the per-hive
        # freshness alert prints them so an org member can recognize a silent hive by repo
        # (scripts/check-freshness.py --per-hive; a hash alone is recognizable only to its owner)
        repos = h.pop("_repos")
        latest = dt.datetime.strptime(h["latest_published_at"], "%Y-%m-%dT%H:%M:%SZ")  # schema pins this form
        cutoff = (latest - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        h["repos"] = [repo for repo, last in sorted(repos.items(), key=lambda kv: kv[1], reverse=True) if last >= cutoff]
        # #283: whether the hive's owner has committed keys/<hive_hash>.pub. The site's
        # "Contributing hives" table shows it; it says a key is on file, not that every
        # record was signature-checked (only the backfill path verifies against keys/).
        h["key_registered"] = h["hive_id"] in registered
    real = [r for r in recs if not r.get("synthetic")]
    index = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_commit": os.environ.get("GITHUB_SHA", "local"),
        "schema_version": "1",
        "index_version": "3",
        "count": len(recs),
        "synthetic_count": len(recs) - len(real),
        "attributed_count": sum(1 for r in real if r.get("task", {}).get("repo_consent")),
        "anonymized_count": sum(1 for r in real if not r.get("task", {}).get("repo_consent")),
        "hive_count": sum(1 for h in hives.values() if not h["synthetic"]),
        "latest_published_at": max((r["published_at"] for r in real), default=None),
        "wall_buckets_h": WALL_BUCKETS_H,
        "cost": {
            "price_table_as_of": costlib.Pricing().as_of,
            "basis_n": {b: sum(1 for r in real if (r.get("cost") or {}).get("basis") == b) for b in ("reported", "tokens_x_pricing", "fleet_model_median", "unknown")},
            "medians": [{"model": m, "role": role, "usd": round(v["usd"], 4), "n": v["n"], "how": v["how"]} for (m, role), v in sorted(medians.items())],
        },
        "hives": sorted(hives.values(), key=lambda h: -h["records"]),
        "cells": cell_rows,
    }
    with open(out_path, "w") as f:
        json.dump(index, f, separators=(",", ":"))
        f.write("\n")
    print(f"wrote {out_path}: {len(recs)} records, {len(cell_rows)} cells, {index['hive_count']} hives, {os.path.getsize(out_path)//1024} KiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
