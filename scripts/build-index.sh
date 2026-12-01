#!/usr/bin/env bash
# Validate every record under data/**/*.json (except index.json) against
# schema/result.schema.json, then aggregate them into data/index.json
# (scripts/build-index.py).
#
# Requires jq. Validation uses python3 + jsonschema (scripts/validate.py;
# `pip install jsonschema`). Set SKIP_VALIDATE=1 to skip validation.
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

if [ "${SKIP_VALIDATE:-0}" != "1" ]; then
  if ! command -v python3 >/dev/null || ! python3 -c 'import jsonschema' 2>/dev/null; then
    echo "python3 with jsonschema is required for validation: pip install jsonschema (or set SKIP_VALIDATE=1 to bypass)" >&2
    exit 1
  fi
  # Suffix-free template outside the repo: BSD/macOS mktemp does not expand a
  # template with a suffix after the X's and would create the literal file.
  TMP=$(mktemp "${TMPDIR:-/tmp}/records.XXXXXX")
  trap 'rm -f "$TMP"' EXIT
  # build-index.py decides which records exist (re-publish collapse, duplicate
  # id rejection), so validate exactly the set it will index rather than a
  # second jq rendition of the same rules.
  python3 scripts/build-index.py --records data "$TMP"
  # Pre-fix exporters (hive < v5.221 dev builds) published cost.basis "" where
  # the schema wants "unknown"; the index builder already reads "" as unknown,
  # so fold it here too rather than fail the whole deploy on one spoke.
  FOLDED=$(jq '[ .[] | if (.cost|type)=="object" and ((.cost.basis // "")=="") then .cost.basis="unknown" else . end ]' "$TMP")
  printf '%s' "$FOLDED" > "$TMP"
  python3 scripts/validate.py "$SCHEMA" "$TMP"
fi

python3 scripts/build-index.py data "$OUT"
