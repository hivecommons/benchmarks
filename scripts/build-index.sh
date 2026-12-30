#!/usr/bin/env bash
# Validate every record under data/**/*.json (except index.json) against
# schema/result.schema.json, then aggregate them into data/index.json
# (scripts/build-index.py).
#
# Records that fail validation are quarantined, not fatal (#181): validate.py
# lists them and writes their ids, build-index.py --exclude keeps them out of
# data/index.json, and the site deploys the valid remainder — one skewed
# record no longer stops publication for every hive. In CI the quarantine is
# surfaced as the `quarantined` step output ($GITHUB_OUTPUT) for the pages
# workflow's alert-on-quarantine job. Set FAIL_ON_QUARANTINE=1 to fail instead
# (pull request CI does, so a data PR that quarantines is red, not silently
# incomplete). Duplicate record ids and files that are not valid JSON still
# fail the build.
#
# Requires jq. Validation uses python3 + jsonschema (scripts/validate.py;
# `pip install --require-hashes -r requirements-ci.txt`, Python 3.12+).
# Set SKIP_VALIDATE=1 to skip validation.
set -euo pipefail
cd "$(dirname "$0")/.."

SCHEMA=schema/result.schema.json
OUT=data/index.json

# Portable read loop (macOS ships bash 3.2, which has no mapfile).
FILES=()
while IFS= read -r f; do FILES+=("$f"); done < <(find data -name '*.json' ! -name 'index.json' | sort)
if [ "${#FILES[@]}" -eq 0 ]; then
  echo "no data files" >&2
  echo '{"generated_at":"'"$(date -u +%FT%TZ)"'","records":[]}' > "$OUT"
  exit 0
fi

# Always created (empty when validation is skipped) so build-index.py can take
# it unconditionally: macOS bash 3.2 under set -u cannot expand an empty array.
QUARANTINE=$(mktemp "${TMPDIR:-/tmp}/quarantine.XXXXXX")
trap 'rm -f "$QUARANTINE"' EXIT

if [ "${SKIP_VALIDATE:-0}" != "1" ]; then
  if ! command -v python3 >/dev/null || ! python3 -c 'import jsonschema' 2>/dev/null; then
    echo "python3 with jsonschema is required for validation: pip install --require-hashes -r requirements-ci.txt (Python 3.12+; or set SKIP_VALIDATE=1 to bypass)" >&2
    exit 1
  fi
  # Suffix-free template outside the repo: BSD/macOS mktemp does not expand a
  # template with a suffix after the X's and would create the literal file.
  TMP=$(mktemp "${TMPDIR:-/tmp}/records.XXXXXX")
  trap 'rm -f "$TMP" "$QUARANTINE"' EXIT
  # build-index.py decides which records exist (re-publish collapse, duplicate
  # id rejection), so validate exactly the set it will index rather than a
  # second jq rendition of the same rules.
  python3 scripts/build-index.py --records data "$TMP"
  # Pre-fix exporters (hive < v5.221 dev builds) published cost.basis "" where
  # the schema wants "unknown"; the index builder already reads "" as unknown,
  # so fold it here too rather than quarantine the record.
  FOLDED=$(jq '[ .[] | if (.cost|type)=="object" and ((.cost.basis // "")=="") then .cost.basis="unknown" else . end ]' "$TMP")
  printf '%s' "$FOLDED" > "$TMP"
  # Quarantine-and-alert instead of fail-closed: validate.py writes the invalid
  # records to $QUARANTINE and exits 0, so the build continues without them.
  python3 scripts/validate.py "$SCHEMA" "$TMP" --quarantine "$QUARANTINE"
fi

if [ -s "$QUARANTINE" ] && jq -e 'length > 0' "$QUARANTINE" >/dev/null 2>&1; then
  COUNT=$(jq 'length' "$QUARANTINE")
  echo "quarantined $COUNT record(s) that failed schema validation (excluded from $OUT):" >&2
  jq -r '.[] | .id as $i | .errors[] | "\($i): \(.path): \(.message)"' "$QUARANTINE" >&2
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    {
      echo "quarantined_count=$COUNT"
      echo "quarantined<<HIVE_QUARANTINE_EOF"
      # first 500 quarantined records keep the output (and the alert issue that
      # carries it) bounded; the full list is always in this step's log above
      jq -r '.[:500][] | .id as $i | .errors[] | "\($i): \(.path): \(.message)"' "$QUARANTINE"
      if [ "$COUNT" -gt 500 ]; then
        echo "... and $((COUNT - 500)) more quarantined record(s); the full list is in this step's log"
      fi
      echo "HIVE_QUARANTINE_EOF"
    } >> "$GITHUB_OUTPUT"
  fi
  if [ "${FAIL_ON_QUARANTINE:-0}" = "1" ]; then
    echo "FAIL_ON_QUARANTINE=1: failing the build rather than publish without these records" >&2
    exit 1
  fi
fi

python3 scripts/build-index.py data "$OUT" --exclude "$QUARANTINE"
