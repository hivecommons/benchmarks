#!/usr/bin/env python3
"""Convert hive evidence bundles (pkg/evidence.Bundle, schema v1) into
benchmark records (schema/result.schema.json).

usage: convert-evidence.py --evidence DIR --hive-id ID [--hive-version V]
                           [--cluster LABEL] [--public-repos FILE] [--out DIR]
                           [--since YYYY-MM-DD]
                           [--sandbox-runtime none] [--exporter NAME]
                           [--launch-cost /data/launch-cost.json]
                           [--verify-key FILE]

Seal (#254): every bundle that carries a `hash` is checked against its own
content first (scripts/evidencesig.py); a mismatch drops the bundle like
invalid JSON (counted in bundles_bad, named on stderr), so an edited bundle
never becomes a record. With --verify-key (the hive's Ed25519 public key,
hex or base64), a bundle must also be signed under that key, or it is
dropped. Without it, signatures are not checked: a matching hash shows the
file is intact, not who wrote it. The summary counts the outcome as
seal=<unsealed>/<hashed>/<verified>.

Cluster: --cluster sets every record's source.cluster, the free-form
cluster / environment label of the schema (e.g. kind, openshift,
bare-metal). Without it records carry no source.cluster.
scripts/backfill-from-cluster.sh always passes it, derived from the kube context name: lke when the name
contains "lke", oke when it contains "oke", otherwise the context name
itself. Pass the same label when re-converting a saved evidence tree by
hand, or the hive's records carry inconsistent labels.

Cost: with --launch-cost, each record gets cost.basis=tokens_x_pricing from
hive's launch attribution (author: kicks naming the issues the PR closed or
the PR itself; reviewer: review-swarm kicks naming the PR). Otherwise
cost.basis=unknown (scripts/costlib.py). Cost never carries repo names.

One record per pull request per role:
  * role=author   when the PR author is a hive agent (author.kind == "agent")
  * role=reviewer when the PR carries swarm verdicts (any author kind)

A role whose attribution carries no model (an agent author without
author.model, or verdicts none of which has one) writes no record — the
schema requires model.name — but is counted in the summary
(skipped_no_model=A+R) and named in one bounded WARN line per PR, so the
drop can never read as nothing to publish (#247).

Privacy: repo names are emitted only when the repo is listed in --public-repos
(owner/name per line); otherwise task.repo and source.org are omitted. The
hive is identified by a stable hash (see hive_hash). Logins, finding text and
paths are never read into the output.

Existing month files in --out are merged by record id (the new copy wins), so
a partial run (--since) keeps the records it did not regenerate.

Stdlib only.
"""
import argparse
import collections
import costlib
import datetime as dt
import evidencesig
import glob
import hashlib
import json
import modelid
import os
import sys

HASH_DOMAIN = "hivecommons-benchmarks/v1/"
ZERO_TIME = "0001-01-01T00:00:00Z"
VERDICT_RANK = {"reject": 4, "changes_requested": 3, "requires_human": 2, "comment": 1, "approve": 0}
HARNESSES = {"agy", "aider", "bob", "claude", "cline", "codex", "copilot", "gemini", "goose", "kilo",
             "muse", "omnigent", "omp", "opencode", "openhands", "pi", "clanker",
             "codewhale", "crush", "droid", "grok", "hermes", "kiro", "openclaw", "qwen"}
KIND_HINTS = [("doc", "docs"), ("sec", "security-fix"), ("ci", "ci-repair"), ("release", "release"),
              ("dep", "dependency-update"), ("renovate", "dependency-update"), ("triage", "triage"),
              ("refactor", "refactor")]

# The bundle fields (pkg/evidence.Bundle, schema v1) this converter reads, as
# dotted paths; list items flatten to "verdicts[].model". A path read for
# presence only (merged = bool(merge) or ...) is listed bare. Two hand-kept
# copies pin this list so it cannot drift silently (#275):
# check-hive-ports-drift.py resolves every path against hive's own bundle
# schema (src/pkg/evidence/schema/v1.json), and test_convert_evidence.py
# asserts its fixtures carry exactly these paths, so the parsing, the
# fixtures and hive's schema stay tied together.
BUNDLE_FIELDS = (
    "author", "author.agent", "author.backend", "author.kind", "author.model",
    "backfill", "backfill.closed_at", "backfill.state",
    "ci", "ci.status",
    "created_at",
    "followed_up_by",
    "head_sha",
    "human_actions",
    "issue_closures", "issue_closures[].issue", "issue_closures[].repo",
    "issue_reopens",
    "merge", "merge.at", "merge.method", "merge.opened_at",
    "number",
    "outcome", "outcome.closed_at", "outcome.merged_at", "outcome.state",
    "policy", "policy.acmm_level",
    "repo",
    "reverted_by",
    "sentinel",
    "updated_at",
    "verdicts", "verdicts[].backend", "verdicts[].confidence", "verdicts[].model", "verdicts[].verdict",
)


def hive_hash(hive_id: str) -> str:
    return hashlib.sha256((HASH_DOMAIN + hive_id).encode()).hexdigest()[:16]


def parse_time(s):
    if not s or s.startswith("0001-01-01"):
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def provider_of(model: str) -> str:
    """Vendor of a raw model id, from the one attribution rule the repo
    documents (docs/INVENTORY.md: model.provider via modelfamily): modelid
    (the port of hive's pkg/modelfamily.Resolve). Gateway prefixes such as
    openai-codex/ name the routing layer, not the vendor, so they fold to the
    family's vendor instead of leaking into the provider dimension (#189).
    """
    return modelid.resolve(model)[1]


def harness_of(backend: str) -> str:
    b = (backend or "").lower()
    return b if b in HARNESSES else "other"


def kind_of(agent_name: str) -> str:
    n = (agent_name or "").lower()
    for hint, kind in KIND_HINTS:
        if hint in n:
            return kind
    return "unknown"


def worst_verdict(verdicts):
    best = None
    for v in verdicts:
        name = v.get("verdict")
        if name in VERDICT_RANK and (best is None or VERDICT_RANK[name] > VERDICT_RANK[best]):
            best = name
    return best or "none"


MAX_BAD_LINES = 500  # bound stderr noise; bundles_bad=N in the summary line stays exact
MAX_NO_MODEL_LINES = 500  # same bound for model-less skips; skipped_no_model=A+R stays exact


def load_bundles(root, public_key=None, seal=None):
    """Bundles grouped by (repo, number), and the count dropped. seal, when
    given, is a Counter that gets one count per kept bundle's seal status
    (evidencesig.check)."""
    groups = collections.defaultdict(list)
    bad = 0
    if seal is None:
        seal = collections.Counter()

    def drop(path, why):
        nonlocal bad
        bad += 1
        if bad <= MAX_BAD_LINES:
            print(f"{path}: {why}", file=sys.stderr)

    for path in glob.iglob(os.path.join(root, "*", "*", "*", "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            b = json.loads(text)
        except (OSError, ValueError):
            drop(path, "invalid JSON")
            continue
        if not isinstance(b, dict) or not b.get("repo") or not b.get("number"):
            drop(path, "missing repo or number")
            continue
        status, why = evidencesig.check(text, b, public_key)
        if status == "bad":
            drop(path, why)
            continue
        seal[status] += 1
        groups[(b["repo"], int(b["number"]))].append(b)
    return groups, bad


def pr_record_base(repo, number, bundles, hive, public_repos, now_iso):
    latest = max(bundles, key=lambda b: parse_time(b.get("updated_at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc))
    first = min(bundles, key=lambda b: parse_time(b.get("created_at")) or dt.datetime.max.replace(tzinfo=dt.timezone.utc))
    heads = {b.get("head_sha") for b in bundles if b.get("head_sha")}

    merge = latest.get("merge") or {}
    outcome = latest.get("outcome") or {}
    backfill = latest.get("backfill") or {}
    merged = bool(merge) or outcome.get("state") == "merged" or backfill.get("state") == "merged"
    closed = (not merged) and (outcome.get("state") == "closed" or backfill.get("state") == "closed")

    opened = parse_time(merge.get("opened_at")) or parse_time(first.get("created_at"))
    merged_at = parse_time(merge.get("at")) or parse_time(outcome.get("merged_at"))
    closed_at = parse_time(outcome.get("closed_at")) or parse_time(backfill.get("closed_at"))
    end = merged_at if merged else closed_at
    wall = (end - opened).total_seconds() if (opened and end and end >= opened) else None

    first_ci = (first.get("ci") or {}).get("status")
    ci_first = True if first_ci == "success" else False if first_ci == "failure" else None
    last_ci = (latest.get("ci") or {}).get("status")
    ci_at_merge = last_ci if last_ci in ("success", "failure", "pending") else "unknown"

    verdicts = latest.get("verdicts") or []
    method = merge.get("method") if merge.get("method") in ("merge", "squash", "rebase") else ("unrecorded" if merged else None)

    out = {
        "pr_opened": True,
        "pr_merged": merged,
        "pr_closed_unmerged": closed,
        "ci_green_first_try": ci_first,
        "ci_status_at_merge": ci_at_merge,
        "review_verdict": worst_verdict(verdicts),
        "human_interventions": len(latest.get("human_actions") or []),
        "retries": max(len(heads) - 1, 0),
    }
    if method:
        out["merge_method"] = method
    if verdicts:
        confs = [v.get("confidence") for v in verdicts if isinstance(v.get("confidence"), (int, float))]
        if confs:
            out["review_confidence"] = round(min(max(min(confs), 0.0), 1.0), 3)
        models = sorted({v.get("model") for v in verdicts if v.get("model")})
        if models:
            out["reviewer_models"] = models
    if wall is not None:
        out["wall_clock_s"] = round(wall)
    if opened:
        out["opened_at"] = iso(opened)
    if merged_at:
        out["merged_at"] = iso(merged_at)

    quality = {}
    if merged:
        quality["reverted_within_14d"] = bool(latest.get("reverted_by"))
        quality["followed_up_within_14d"] = bool(latest.get("followed_up_by"))
        quality["issue_reopened"] = bool(latest.get("issue_reopens"))
    acmm = (latest.get("policy") or {}).get("acmm_level")
    if isinstance(acmm, int) and 0 <= acmm <= 6:
        quality["acmm_level"] = acmm
    if latest.get("sentinel"):
        quality["sentinel_findings"] = len(latest["sentinel"])

    task = {"repo_consent": repo in public_repos, "repo_visibility": "public" if repo in public_repos else "private"}
    if repo in public_repos:
        task["repo"] = repo
    if isinstance(acmm, int) and 0 <= acmm <= 6:
        task["acmm_level"] = acmm

    source = {"hive_id": hive["hash"], "hive_version": hive["version"], "exporter": hive["exporter"]}
    if repo in public_repos:
        source["org"] = repo.split("/")[0]
    if hive.get("cluster"):
        source["cluster"] = hive["cluster"]

    month = (merged_at or end or opened or parse_time(latest.get("created_at")) or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m")
    return latest, out, quality, task, source, month


def cost_refs(repo, number, latest):
    """(ref, kind) pairs as hive's launch log spells them: governor kicks use
    the short repo name (hive#123, kind issue); review-swarm kicks use the
    full name (hivecommons/hive#123, kind pr)."""
    short = repo.split("/")[-1]
    author = [(f"{short}#{number}", "issue"), (f"{repo}#{number}", "issue")]
    for ic in latest.get("issue_closures") or []:
        if isinstance(ic.get("issue"), int):
            irepo = ic.get("repo") or repo
            author += [(f"{irepo.split('/')[-1]}#{ic['issue']}", "issue"), (f"{irepo}#{ic['issue']}", "issue")]
    reviewer = [(f"{repo}#{number}", "pr"), (f"{short}#{number}", "pr")]
    return author, reviewer


def convert(args):
    launch_cost = costlib.LaunchCostIndex(args.launch_cost)
    if args.launch_cost and not launch_cost.ok:
        # Supplied but unreadable: every record below gets cost.basis=unknown
        # and build-index imputes fleet medians, so say so instead of looking
        # like a hive that simply has no attribution data.
        print(f"WARN {args.hive_id}: --launch-cost {args.launch_cost} did not load (missing, unreadable or not a "
              "launch-cost store); records get cost.basis=unknown", file=sys.stderr)
    lc_state = "none" if not args.launch_cost else ("loaded" if launch_cost.ok else "unloadable")
    public_repos = set()
    if args.public_repos:
        with open(args.public_repos) as f:
            public_repos = {ln.split()[0] for ln in f if ln.strip() and not ln.startswith("#")}
    hive = {"hash": hive_hash(args.hive_id), "version": args.hive_version or "unknown", "exporter": args.exporter, "cluster": args.cluster}
    now = dt.datetime.now(dt.timezone.utc)
    now_iso = iso(now)
    since = parse_time(args.since + "T00:00:00Z") if args.since else None

    public_key = None
    if args.verify_key:
        try:
            public_key = evidencesig.load_public_key(args.verify_key)
        except (OSError, ValueError) as e:
            print(f"ERROR {args.hive_id}: --verify-key: {e}", file=sys.stderr)
            return 1
    seal = collections.Counter()
    groups, bad = load_bundles(args.evidence, public_key, seal)
    by_month = collections.defaultdict(list)
    stats = collections.Counter()
    no_model_lines = 0

    def no_model_warn(ref, why):
        # Bounded like load_bundles' drops: the WARN lines name the PR
        # (repo#number only, never bundle contents, per #221), while
        # skipped_no_model=A+R in the summary stays exact (#247).
        nonlocal no_model_lines
        no_model_lines += 1
        if no_model_lines <= MAX_NO_MODEL_LINES:
            print(f"WARN {ref}: {why}", file=sys.stderr)

    for (repo, number), bundles in groups.items():
        latest, out, quality, task, source, month = pr_record_base(repo, number, bundles, hive, public_repos, now_iso)
        if since and (parse_time(latest.get("updated_at")) or now) < since:
            stats["skipped_old"] += 1
            continue
        author = latest.get("author") or {}
        base_id = f"{hive['hash']}|{repo}|{number}|"
        verdicts = latest.get("verdicts") or []
        author_refs, reviewer_refs = cost_refs(repo, number, latest)

        if author.get("kind") == "agent" and author.get("model"):
            rec = {
                "schema_version": "2",
                "id": hashlib.sha256((base_id + "author").encode()).hexdigest()[:24],
                "published_at": now_iso,
                "source": source,
                "agent": {"name": author.get("agent") or "agent", "role": "author", "harness": harness_of(author.get("backend"))},
                "model": {"provider": provider_of(author["model"]), "name": author["model"]},
                "sandbox_runtime": args.sandbox_runtime,
                "task": dict(task, kind=kind_of(author.get("agent"))),
                "outcome": out,
                "cost": launch_cost.cost_for(author_refs),
            }
            if quality:
                rec["quality"] = quality
            by_month[month].append(rec)
            stats["author"] += 1
            stats["author_costed"] += 1 if rec["cost"]["basis"] != "unknown" else 0
        elif author.get("kind") == "agent":
            # The schema requires model.name, so no record is possible — but
            # the skip is counted and named, not dropped in silence (#247).
            stats["skipped_no_model_author"] += 1
            no_model_warn(f"{repo}#{number}", "agent PR without author.model, no author record written")

        if verdicts:
            counts = collections.Counter((v.get("backend"), v.get("model")) for v in verdicts if v.get("model"))
            if counts:
                (backend, model), _ = counts.most_common(1)[0]
                rec = {
                    "schema_version": "2",
                    "id": hashlib.sha256((base_id + "reviewer").encode()).hexdigest()[:24],
                    "published_at": now_iso,
                    "source": source,
                    "agent": {"name": "review-swarm", "role": "reviewer", "harness": harness_of(backend)},
                    "model": {"provider": provider_of(model), "name": model},
                    "sandbox_runtime": args.sandbox_runtime,
                    "task": dict(task, kind="pr-review"),
                    "outcome": out,
                    "cost": launch_cost.cost_for(reviewer_refs),
                }
                if quality:
                    rec["quality"] = quality
                by_month[month].append(rec)
                stats["reviewer"] += 1
                stats["reviewer_costed"] += 1 if rec["cost"]["basis"] != "unknown" else 0
            else:
                # Verdicts exist but none carries a model: same forced skip,
                # counted and named so the reviewer half cannot vanish (#247).
                stats["skipped_no_model_reviewer"] += 1
                no_model_warn(f"{repo}#{number}", "review verdicts without any model, no reviewer record written")

    os.makedirs(args.out, exist_ok=True)
    written = 0
    for month, recs in sorted(by_month.items()):
        path = os.path.join(args.out, f"{month}.json")
        # Merge with what is already there (new wins): with --since, recs
        # holds only part of the month.
        merged = {}
        if os.path.exists(path):
            try:
                with open(path) as f:
                    merged = {r["id"]: r for r in json.load(f)}
            except (ValueError, KeyError, TypeError) as e:
                print(f"ERROR {path}: existing month file is not valid ({e.__class__.__name__}: {e}); "
                      f"restore it with `git restore {path}` or delete it knowingly, then re-run",
                      file=sys.stderr)
                return 1
        merged.update((r["id"], r) for r in recs)
        out_recs = [merged[i] for i in sorted(merged)]
        # Write to a sibling temp file and rename over the target, so an
        # interrupted write cannot leave a truncated month file behind.
        tmp = path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(out_recs, f, indent=None, separators=(",", ":"), sort_keys=True)
                f.write("\n")
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        written += len(recs)
    print(f"{args.hive_id}: hash={hive['hash']} prs={len(groups)} bundles_bad={bad} author={stats['author']} reviewer={stats['reviewer']} skipped_old={stats['skipped_old']} skipped_no_model={stats['skipped_no_model_author']}+{stats['skipped_no_model_reviewer']} costed={stats['author_costed']}+{stats['reviewer_costed']} launch_cost={lc_state} seal={seal['unsealed']}/{seal['hashed']}/{seal['verified']} written={written} months={len(by_month)}", file=sys.stderr)
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--evidence", required=True, help="evidence root (contains <owner>/<repo>/<n>/<sha>.json)")
    p.add_argument("--hive-id", required=True)
    p.add_argument("--hive-version", default="unknown")
    p.add_argument("--cluster", default=None, help="source.cluster label: free-form cluster / environment (e.g. kind, openshift, bare-metal); backfill-from-cluster.sh derives it from the kube context")
    p.add_argument("--public-repos", help="file of owner/name repos allowed to be named")
    p.add_argument("--out", required=True, help="output dir; one <YYYY-MM>.json per month")
    p.add_argument("--since", help="skip PRs whose latest bundle is older than YYYY-MM-DD")
    p.add_argument("--sandbox-runtime", default="none")
    p.add_argument("--exporter", default="backfill-from-cluster")
    p.add_argument("--launch-cost", help="spoke /data/launch-cost.json for per-PR cost attribution")
    p.add_argument("--verify-key", help="the hive's Ed25519 public key (hex or base64); drop bundles not signed under it")
    return convert(p.parse_args())


if __name__ == "__main__":
    sys.exit(main())
