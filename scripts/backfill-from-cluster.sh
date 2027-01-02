#!/usr/bin/env bash
# Recovery path being retired (ROADMAP.md, "Retire the manual backfill"): the
# hub publisher (hivecommons/hive#17716) now carries every hive. Pull evidence
# bundles from every hive-hosted-* spoke on the given kube contexts, convert
# them to benchmark records and write them under data/fleet/<hive_hash>/.
#
#   scripts/backfill-from-cluster.sh [--contexts "hive-oke lke648397-ctx"] [--since YYYY-MM-DD] [--work DIR]
#                                     [--require-keys]
#
# Needs kubectl (exec access to the spoke pods), python3, gh (repo visibility),
# timeout(1) (bounds the kubectl execs; without it they run unbounded).
# Also pulls /data/launch-cost.json so records get cost.basis=tokens_x_pricing
# where hive attributed kick spend to the PR/issue (see scripts/costlib.py).
# Its outcome is recorded too (fetched / missing / failed in
# <work>/<ctx>/<ns>/launch-cost) and shown in the summary with the costed
# record counts; a failed fetch fails the run, because those records would
# otherwise publish with fleet-median imputed cost and nothing would say so.
# The summary also carries skipped_no_model=A+R from convert-evidence.py (PRs
# whose agent author or every verdict lacks a model, so no record is possible):
# without it, records=0 reads as a hive with nothing to publish, not as data
# lost to an exporter or bundle-schema change (#247).
# The meta capture (hive_id, sandbox runtime and hive version from
# /etc/hive/hive.yaml on the spoke) records an outcome as well (fetched /
# missing-key / failed in <work>/<ctx>/<ns>/meta), and any outcome but
# fetched fails the run with the namespace left unconverted: without the
# hive_id the id falls back to the namespace suffix, which re-keys the hive
# (a new fleet dir and new record ids, so its history duplicates on the
# leaderboard) — strictly worse than a missing cost figure (#234).
# Owner opt-outs in hive.yaml are authoritative here too: benchmarks.publish:
# false withholds the namespace with an opted-out outcome (a successful run,
# not missing evidence), and benchmarks.repo_consent: false keeps that hive's
# repositories out of the visibility lookup and withholds their names. Other
# repo names are kept only for repositories GitHub reports as public; the hive
# id is hashed (see convert-evidence.py). Re-running is idempotent: records are
# merged into the hive/month file by stable id (the new copy wins), but an
# opted-out namespace is never converted, so a takedown is not merged back in.
# Note: directory names under tree/evidence/<owner>/<repo>/ are spoke-controlled
# and are never covered by the bundle seal hash or Ed25519 signature; treat them
# as untrusted input and never interpolate them into queries, templates or paths
# without validating against ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$.
#
# Signatures (#254): every bundle's seal hash is checked by
# scripts/convert-evidence.py (a bundle whose content changed after sealing is
# dropped). When the hive's Ed25519 public key is committed to the registry at
# keys/<hive_hash>.pub (see keys/README.md), it is passed to the converter as
# --verify-key, and a bundle that is not signed under that key is dropped too,
# so its records never publish. A hive whose key is not in the registry
# publishes hash-checked only: the outcome is recorded per namespace
# (registered / missing in <work>/<ctx>/<ns>/verify-key), shown in the summary
# as key=<outcome> and named in a WARN, because the registry only proves
# anything once the key comes from its owner rather than the spoke. With
# --require-keys a missing key fails the run instead (the namespace is left
# unconverted), so the pipeline can be made fail-closed once every publishing
# hive has registered a key.
# Every namespace matching the hive-hosted-* selector must produce evidence:
# the run records a per-namespace outcome (ok / no-pod / exec-failed /
# no-evidence in <work>/<ctx>/<ns>/status), prints a summary, and exits nonzero when
# any namespace came up empty (or when no namespace matched at all), so a broken scrape never looks like hives that
# stopped publishing (the only other signal is the nightly per-hive freshness
# check, 14 days by default — see runbooks/pages-deploy-failed.md).
# Every kubectl call is bounded (--request-timeout on the API calls, timeout(1)
# on the execs), so a pod that is Running but wedged fails its namespace
# instead of hanging the whole run (#233).
set -euo pipefail
cd "$(dirname "$0")/.."

CONTEXTS="hive-oke lke648397-ctx"
SINCE=""
WORK=".cache/backfill"
REQUIRE_KEYS=no
while [ $# -gt 0 ]; do
  case "$1" in
    --contexts) CONTEXTS=$2; shift 2;;
    --since) SINCE=$2; shift 2;;
    --work) WORK=$2; shift 2;;
    --require-keys) REQUIRE_KEYS=yes; shift;;
    *) echo "unknown flag $1" >&2; exit 2;;
  esac
done
mkdir -p "$WORK"

# Bounds for the kubectl calls (#233): kubectl has no default timeout, and
# --request-timeout only covers the API request, not an exec stream once the
# connection is upgraded — so a pod that is Running but wedged (its node's
# disk full and the exec'd tar blocking on I/O, or the connection black-holed
# mid-stream) hung the run with no outcome recorded. Plain API calls are
# bounded with --request-timeout (as the namespace listing already was) and
# execs with timeout(1); a call that exceeds its bound fails like any other
# and lands in the existing outcome paths (no-pod / exec-failed /
# launch-cost=failed), so the outcome contract above holds for hangs too.
# Override a bound for a slow link (or in tests) with its env var.
API_TIMEOUT=${BACKFILL_API_TIMEOUT:-30}     # seconds; get ns / pods / deploy
EXEC_TIMEOUT=${BACKFILL_EXEC_TIMEOUT:-300}  # seconds; evidence tar (large, generous)
FETCH_TIMEOUT=${BACKFILL_FETCH_TIMEOUT:-60} # seconds; launch-cost and meta execs

# Run a command under timeout(1), naming the bound in the reason when it
# fired (the message goes to the caller's stderr, so it lands in the .err
# files the WARN lines quote). Stock macOS has no timeout(1); there the
# execs run unbounded as before, with the warning below.
TIMEOUT_BIN=$(command -v timeout || true)
[ -n "$TIMEOUT_BIN" ] || echo "WARN: timeout(1) not found; kubectl execs run unbounded, so a wedged pod can still hang the run" >&2
timed() { # seconds cmd...
  local secs=$1 rc; shift
  if [ -z "$TIMEOUT_BIN" ]; then
    "$@"
    return
  fi
  "$TIMEOUT_BIN" "$secs" "$@"
  rc=$?
  if [ "$rc" = 124 ]; then
    echo "timed out after ${secs}s (unresponsive pod or stuck connection?)" >&2
  fi
  return "$rc"
}

# Last lines of a command's saved stderr, for the end of a WARN line.
reason() { # file
  if [ -s "$1" ]; then printf ': %s' "$(tail -n 3 "$1" | tr '\n' ' ' | cut -c1-300)"; fi
}

benchmarks_value() { # key meta-file
  awk -v key="$1" '
    /^benchmarks:/ { in_benchmarks=1; next }
    in_benchmarks && /^[^[:space:]#]/ { exit }
    in_benchmarks && $1 == key ":" { print tolower($2); exit }
  ' "$2"
}

pull() { # ctx ns
  local ctx=$1 ns=$2 dir="$WORK/$1/$2" pod status lc rc
  mkdir -p "$dir"
  pod=$(kubectl --context "$ctx" -n "$ns" --request-timeout="${API_TIMEOUT}s" get pods -o jsonpath='{.items[?(@.status.phase=="Running")].metadata.name}' 2>"$dir/pods.err" | tr ' ' '\n' | grep '^hive-' | head -1 || true)
  if [ -z "$pod" ]; then
    echo "no-pod" > "$dir/status"
    echo "WARN $ctx/$ns: no Running hive- pod found; not scraped (pod restarting or crashed, or the pod lookup failed?)$(reason "$dir/pods.err")" >&2
    return 0
  fi
  # fresh tree every run: leftovers from an earlier scrape must not count as evidence
  rm -rf "$dir/tree"
  mkdir -p "$dir/tree"
  status=ok
  if ! timed "$EXEC_TIMEOUT" kubectl --context "$ctx" -n "$ns" exec "$pod" -c hive -- sh -c 'cd /data && tar czf - evidence' 2>"$dir/exec.err" | tar xzf - -C "$dir/tree" 2>"$dir/tar.err"; then
    status=exec-failed
    # kubectl's error first: when it fails, the local tar only complains about empty input
    [ -s "$dir/exec.err" ] || cp "$dir/tar.err" "$dir/exec.err"
    echo "WARN $ctx/$ns: kubectl exec or tar failed on pod $pod; not scraped (retry just this hive with --contexts \"$ctx\")$(reason "$dir/exec.err")" >&2
  elif [ ! -d "$dir/tree/evidence" ] || [ -z "$(find "$dir/tree/evidence" -name '*.json' -print -quit 2>/dev/null)" ]; then
    status=no-evidence
    echo "WARN $ctx/$ns: scrape succeeded but no evidence bundles under /data/evidence on pod $pod; not scraped" >&2
  fi
  # launch attribution store: per-kick token spend keyed by issue/PR ref (cost tier tokens_x_pricing).
  # Outcome in $dir/launch-cost: fetched / missing (no file on the spoke, a
  # legitimate state) / failed (exec, tar or JSON error: the hive's records
  # would silently fall back to fleet-median cost imputation) / skipped.
  rm -f "$dir/launch-cost.json" "$dir/launch-cost.tgz" "$dir/launch-cost.err"
  lc=skipped
  if [ "$status" = ok ]; then
    lc=fetched
    rc=0
    # exit 3 from the spoke means "no such file", told apart from exec errors by kubectl's exit code
    timed "$FETCH_TIMEOUT" kubectl --context "$ctx" -n "$ns" exec "$pod" -c hive -- sh -c 'cd /data && if [ -e launch-cost.json ]; then tar czf - launch-cost.json; else exit 3; fi' >"$dir/launch-cost.tgz" 2>"$dir/launch-cost.err" || rc=$?
    if [ "$rc" = 3 ]; then
      lc=missing
      echo "WARN $ctx/$ns: no /data/launch-cost.json on pod $pod; this hive's records carry no attributed cost (cost.basis=unknown)" >&2
    elif [ "$rc" != 0 ] || ! tar xzf "$dir/launch-cost.tgz" -C "$dir" launch-cost.json 2>>"$dir/launch-cost.err"; then
      lc=failed
      echo "WARN $ctx/$ns: launch-cost fetch failed on pod $pod (kubectl exec or tar); this hive's cost figures would degrade to fleet-median imputation$(reason "$dir/launch-cost.err")" >&2
    elif ! python3 -c 'import json,sys
if not isinstance(json.load(open(sys.argv[1])), dict): sys.exit("top level is not an object")' "$dir/launch-cost.json" 2>>"$dir/launch-cost.err"; then
      lc=failed
      echo "WARN $ctx/$ns: launch-cost.json from pod $pod is not a valid store; this hive's cost figures would degrade to fleet-median imputation$(reason "$dir/launch-cost.err")" >&2
    fi
    # never hand convert-evidence.py a store this run could not read
    [ "$lc" = fetched ] || rm -f "$dir/launch-cost.json"
  fi
  echo "$lc" > "$dir/launch-cost"
  # Meta capture: hive_id (which keys the fleet directory and every record id,
  # see convert-evidence.py), the sandbox runtime, the benchmarks consent
  # settings and the hive version, read from /etc/hive/hive.yaml on the spoke.
  # Outcome in $dir/meta: fetched /
  # missing-key (exec ok but no hive_id: line — a config-format change, so the
  # id would fall back to the namespace suffix and silently re-key the hive:
  # new fleet dir, new record ids, a duplicate hive on the leaderboard) /
  # failed (exec or timeout). Not best-effort: any outcome but fetched fails
  # the run and the namespace is left unconverted (#234). The runtime and
  # version fallbacks stay, but they only fire with a fetched hive_id, and
  # agent_sandbox is optional in hive.yaml (runtime=none is a real state).
  rm -f "$dir/meta.txt" "$dir/meta.err"
  meta=failed
  if timed "$FETCH_TIMEOUT" kubectl --context "$ctx" -n "$ns" exec "$pod" -c hive -- sh -c "awk '
    /^hive_id:/ { print; next }
    /^agent_sandbox:/ || /^benchmarks:/ { capture=1; print; next }
    /^[^[:space:]#]/ { capture=0 }
    capture { print }
  ' /etc/hive/hive.yaml; (hive --version || /hive --version) 2>/dev/null" > "$dir/meta.txt" 2>"$dir/meta.err"; then
    if [ -n "$(awk '/^hive_id:/{print $2}' "$dir/meta.txt" | head -1)" ]; then
      meta=fetched
    else
      meta=missing-key
      echo "WARN $ctx/$ns: no hive_id: line from /etc/hive/hive.yaml on pod $pod; the hive id would fall back to the namespace suffix and re-key this hive (new fleet dir, new record ids)" >&2
    fi
  else
    echo "WARN $ctx/$ns: meta capture failed on pod $pod (kubectl exec); the hive id would fall back to the namespace suffix and re-key this hive (new fleet dir, new record ids)$(reason "$dir/meta.err")" >&2
  fi
  echo "$meta" > "$dir/meta"
  if [ "$meta" = fetched ] && [ "$(benchmarks_value publish "$dir/meta.txt")" = false ]; then
    status=opted-out
    rm -f "$dir/records" "$dir/costed" "$dir/skipped_no_model" "$dir/verify-key"
    echo "WITHHELD $ctx/$ns: benchmarks.publish=false; evidence was not converted and existing records were left unchanged" >&2
  fi
  kubectl --context "$ctx" -n "$ns" --request-timeout="${API_TIMEOUT}s" get deploy hive -o jsonpath='{.spec.template.spec.containers[?(@.name=="hive")].image}' > "$dir/image.txt" 2>/dev/null || true
  echo "$ctx" > "$dir/ctx.txt"
  echo "$status" > "$dir/status"
}

: > "$WORK/namespaces.txt"
for ctx in $CONTEXTS; do
  nss=$(kubectl --context "$ctx" --request-timeout="${API_TIMEOUT}s" get ns -o name | sed 's#namespace/##' | grep '^hive-hosted-' || true)
  if [ -z "$nss" ]; then
    echo "WARN $ctx: no hive-hosted-* namespaces found (context unreachable, or no hives hosted there?)" >&2
  fi
  for ns in $nss; do
    printf '%s %s\n' "$ctx" "$ns" >> "$WORK/namespaces.txt"
    pull "$ctx" "$ns" &
  done
  wait
done

if [ ! -s "$WORK/namespaces.txt" ]; then
  echo "ERROR: no hive-hosted-* namespaces matched on any context ($CONTEXTS); nothing was scraped" >&2
  exit 1
fi

# Repo visibility: one GraphQL call per 60 repos. Only hives that will convert
# and have not withheld repo consent contribute names to the lookup.
# Directory names under tree/evidence/ are spoke-controlled and not seal-checked;
# validate against GitHub's owner/name charset and pass values as GraphQL variables.
: > "$WORK/repos.txt"
while read -r ctx ns; do
  dir="$WORK/$ctx/$ns"
  [ "$(cat "$dir/status" 2>/dev/null || echo unknown)" = ok ] || continue
  [ "$(cat "$dir/meta" 2>/dev/null || echo unknown)" = fetched ] || continue
  [ "$(benchmarks_value repo_consent "$dir/meta.txt")" = false ] && continue
  if [ -d "$dir/tree/evidence" ]; then
    find "$dir/tree/evidence" -mindepth 2 -maxdepth 2 -type d | awk -F/ '{print $(NF-1)"/"$NF}' >> "$WORK/repos.txt"
  fi
done < "$WORK/namespaces.txt"
sort -u "$WORK/repos.txt" -o "$WORK/repos.txt"
: > "$WORK/repos.valid.txt"
while IFS= read -r r; do
  if [[ "$r" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
    printf '%s\n' "$r" >> "$WORK/repos.valid.txt"
  else
    printf 'WARN: skipping invalid repo name from evidence tree: %q\n' "$r" >&2
  fi
done < "$WORK/repos.txt"
: > "$WORK/public-repos.txt"
rm -f "$WORK"/repos.chunk.*
if [ -s "$WORK/repos.valid.txt" ] && command -v gh >/dev/null; then
  split -l 60 "$WORK/repos.valid.txt" "$WORK/repos.chunk."
  for chunk in "$WORK"/repos.chunk.*; do
    params=""
    body=""
    var_args=()
    i=0
    while IFS= read -r r; do
      i=$((i+1))
      [ -n "$params" ] && params+=","
      params+="\$o${i}:String!,\$n${i}:String!"
      body+="r${i}: repository(owner:\$o${i}, name:\$n${i}) { nameWithOwner isPrivate } "
      var_args+=(-f "o${i}=${r%%/*}" -f "n${i}=${r##*/}")
    done < "$chunk"
    q="query($params){ $body }"
    if ! gh api graphql -f query="$q" "${var_args[@]}" 2>"$WORK/visibility.err" | python3 -c 'import json,sys
try:
    d=json.load(sys.stdin)
except ValueError:
    sys.exit(1)
if d.get("errors"):
    sys.exit(1)
for v in (d.get("data") or {}).values():
    if v and v.get("isPrivate") is False: print(v["nameWithOwner"])' >> "$WORK/public-repos.txt"; then
      echo "WARN: repo visibility lookup failed for $(wc -l < "$chunk") repo(s) in $chunk; treating them as private$(reason "$WORK/visibility.err")" >&2
    fi
  done
fi
echo "public repos: $(wc -l < "$WORK/public-repos.txt") of $(wc -l < "$WORK/repos.txt")" >&2

# Convert only the (context, namespace) pairs this run matched and scraped
# cleanly; a missing status file counts as not ok. Stale work-dir leftovers
# from earlier runs are never converted.
while read -r ctx ns; do
  dir="$WORK/$ctx/$ns"
  [ "$(cat "$dir/status" 2>/dev/null || echo unknown)" = ok ] || continue
  # never convert a namespace whose meta capture came back without the hive
  # id: the namespace-suffix fallback would re-key the hive (a new fleet dir
  # and new record ids), so it is left for a re-run instead (#234). Stale
  # record counts from an earlier run must not survive the skip.
  if [ "$(cat "$dir/meta" 2>/dev/null || echo unknown)" != fetched ]; then
    rm -f "$dir/records" "$dir/costed" "$dir/skipped_no_model" "$dir/verify-key"
    continue
  fi
  [ -d "$dir/tree/evidence" ] || continue
  [ "$(find "$dir/tree/evidence" -name '*.json' | head -1)" ] || continue
  hid=$(awk '/^hive_id:/{print $2}' "$dir/meta.txt" 2>/dev/null | head -1); [ -z "$hid" ] && hid=${ns#hive-hosted-}
  ver=$(awk '/^hive /{print $2}' "$dir/meta.txt" 2>/dev/null | head -1); [ -z "$ver" ] && ver=$(sed 's/.*://' "$dir/image.txt" 2>/dev/null)
  runtime=$(awk '/^agent_sandbox:/,0' "$dir/meta.txt" | awk '/runtime:/{print $2}' | head -1); [ -z "$runtime" ] && runtime=none
  case "$(cat "$dir/ctx.txt")" in *lke*) cluster=lke;; *oke*) cluster=oke;; *) cluster=$(cat "$dir/ctx.txt");; esac
  LC=""; [ -f "$dir/launch-cost.json" ] && LC="$dir/launch-cost.json"
  public_repos="$WORK/public-repos.txt"
  if [ "$(benchmarks_value repo_consent "$dir/meta.txt")" = false ]; then
    # A shared allow-list could name a repo another hive allowed. An empty
    # per-hive list makes this owner's opt-out authoritative in every case.
    public_repos="$dir/public-repos.txt"
    : > "$public_repos"
  fi
  hash=$(python3 -c "import hashlib,sys;print(hashlib.sha256(('hivecommons-benchmarks/v1/'+sys.argv[1]).encode()).hexdigest()[:16])" "$hid")
  # Signature verification (#254): the registry at keys/<hive_hash>.pub holds
  # the hive's Ed25519 public key, committed by its owner (keys/README.md).
  # Found → the converter drops any bundle not signed under it. Missing →
  # hash-checked only, named in a WARN so the gap stays visible; with
  # --require-keys the namespace is left unconverted and the run fails, so
  # unverified evidence is withheld rather than published.
  KEY=""
  if [ -f "keys/$hash.pub" ]; then
    KEY="keys/$hash.pub"
    echo registered > "$dir/verify-key"
  else
    echo missing > "$dir/verify-key"
    echo "WARN $ctx/$ns: no keys/$hash.pub in the key registry; this hive's bundles are checked against their seal hash only, not a signature (the owner adds the key with a PR, see keys/README.md)" >&2
    if [ "$REQUIRE_KEYS" = yes ]; then
      rm -f "$dir/records" "$dir/costed" "$dir/skipped_no_model"
      continue
    fi
  fi
  if ! python3 scripts/convert-evidence.py --evidence "$dir/tree/evidence" --hive-id "$hid" --hive-version "$ver" --cluster "$cluster" \
    --sandbox-runtime "$runtime" --public-repos "$public_repos" --out "data/fleet/$hash" ${SINCE:+--since "$SINCE"} \
    ${LC:+--launch-cost "$LC"} ${KEY:+--verify-key "$KEY"} 2>"$dir/convert.err"; then
    cat "$dir/convert.err" >&2
    echo "ERROR $ctx/$ns: convert-evidence.py failed" >&2
    exit 1
  fi
  cat "$dir/convert.err" >&2
  # author+reviewer records that got an attributed cost, from convert-evidence.py's summary line
  grep -o 'costed=[0-9]*+[0-9]*' "$dir/convert.err" | tail -1 | sed 's/^costed=//' > "$dir/costed" || true
  # records the converter had to skip for a missing model (agent author +
  # reviewer halves), from the same summary line: those PRs publish nothing,
  # so the count is the only line that separates data loss from quiet (#247)
  grep -o 'skipped_no_model=[0-9]*+[0-9]*' "$dir/convert.err" | tail -1 | sed 's/^skipped_no_model=//' > "$dir/skipped_no_model" || true
  echo "$(python3 -c 'import glob,json,sys;print(sum(len(json.load(open(p))) for p in glob.glob(sys.argv[1]+"/*.json")))' "data/fleet/$hash")" > "$dir/records"
done < "$WORK/namespaces.txt"

# Summary: make every namespace's outcome visible, so a broken scrape is never
# mistaken for a hive that stopped publishing.
ok_count=0
opted_out_count=0
failed=""
lc_failed=""
meta_failed=""
key_failed=""
while read -r ctx ns; do
  dir="$WORK/$ctx/$ns"
  status=$(cat "$dir/status" 2>/dev/null || echo unknown)
  if [ "$status" = opted-out ]; then
    opted_out_count=$((opted_out_count+1))
    echo "  $ns ($ctx): opted-out (benchmarks.publish=false), records withheld" >&2
  elif [ "$status" = ok ]; then
    ok_count=$((ok_count+1))
    lc=$(cat "$dir/launch-cost" 2>/dev/null || echo unknown)
    [ "$lc" = fetched ] || [ "$lc" = missing ] || lc_failed="$lc_failed $ns($lc)"
    m=$(cat "$dir/meta" 2>/dev/null || echo unknown)
    [ "$m" = fetched ] || meta_failed="$meta_failed $ns($m)"
    k=$(cat "$dir/verify-key" 2>/dev/null || echo unknown)
    # key resolution only runs for namespaces that got as far as converting
    # (meta fetched), and only --require-keys makes a missing key a failure —
    # otherwise the WARN and key=missing in this line are the whole contract
    if [ "$REQUIRE_KEYS" = yes ] && [ "$m" = fetched ] && [ "$k" != registered ]; then
      key_failed="$key_failed $ns($k)"
    fi
    repo_consent=allowed
    [ "$(benchmarks_value repo_consent "$dir/meta.txt")" = false ] && repo_consent=withheld
    echo "  $ns ($ctx): ok, records=$(cat "$dir/records" 2>/dev/null || echo 0), launch-cost=$lc, costed=$(cat "$dir/costed" 2>/dev/null || echo 0), skipped_no_model=$(cat "$dir/skipped_no_model" 2>/dev/null || echo 0+0), meta=$m, key=$k, repo-consent=$repo_consent" >&2
  else
    failed="$failed $ns($status)"
    echo "  $ns ($ctx): $status" >&2
  fi
done < "$WORK/namespaces.txt"
summary="summary: $ok_count of $(wc -l < "$WORK/namespaces.txt") namespaces scraped ok"
[ "$opted_out_count" = 0 ] || summary="$summary, $opted_out_count opted out"
echo "$summary" >&2
if [ -n "$failed" ]; then
  echo "ERROR: scrape incomplete, no evidence from:$failed; fix the namespaces above (see the WARN lines) and re-run before committing - until then the nightly per-hive freshness check (14 days by default) is the only signal that these hives are missing" >&2
  exit 1
fi
if [ -n "$meta_failed" ]; then
  echo "ERROR: meta capture failed for:$meta_failed; their records were not written - without the hive_id from /etc/hive/hive.yaml the hive would be re-keyed to the namespace suffix (a new fleet dir and new record ids, so its history would duplicate on the leaderboard) - fix the namespaces above (see the WARN lines) and re-run before committing" >&2
  exit 1
fi
if [ -n "$key_failed" ]; then
  echo "ERROR: no signing key in the registry for:$key_failed; their records were not written (--require-keys) - a bundle from a hive without a registered key cannot be signature-checked, so its records are withheld rather than published unverified - add the hive's key with a PR (see keys/README.md) and re-run before committing" >&2
  exit 1
fi
if [ -n "$lc_failed" ]; then
  echo "ERROR: launch-cost fetch failed for:$lc_failed; their records were written without attributed cost (cost.basis=unknown), so the published cost figures would silently become fleet-median imputations - fix the namespaces above (see the WARN lines) and re-run before committing" >&2
  exit 1
fi
echo "done; run scripts/build-index.sh to validate (it exits 0 even when it quarantines records that fail the schema - read its output for 'quarantined' lines and fix those records before committing; data/index.json is gitignored and built by CI; do not commit it), then commit with: git add data/fleet (never git add -A or git add .)" >&2
