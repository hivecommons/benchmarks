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

# Each file is either one record (object) or an array of records. Pre-fix
# exporters (hive < v5.221 dev builds) published cost.basis "" where the
# schema wants "unknown"; the index builder already reads "" as unknown, so
# fold it here too rather than fail the whole deploy on one spoke.
RECORDS=$(jq -s '[ .[] | if type=="array" then .[] else . end
  | if (.cost|type)=="object" and ((.cost.basis // "")=="") then .cost.basis="unknown" else . end ]' "${FILES[@]}")

# A hive re-publishes a record under the same stable id when it changes (e.g.
# a PR opened in one month and merged in the next lands in both month files).
# Same id from the same hive: the latest published_at wins (ties broken on the
# record JSON so the pick is deterministic). Records without a hive_id are left
# alone so the check below still rejects them.
RECORDS=$(printf '%s' "$RECORDS" | jq 'group_by([.id, (.source.hive_id? // "")])
  | map(if (.[0].source.hive_id? // "") == "" then .[] else (sort_by(.published_at // "", tojson) | last) end)')

# Reject duplicate ids (same id from different hives, or without a hive_id).
DUPES=$(printf '%s' "$RECORDS" | jq -r 'group_by(.id) | map(select(length>1) | .[0].id) | .[]')
if [ -n "$DUPES" ]; then
  echo "duplicate record ids:" >&2; echo "$DUPES" >&2; exit 1
fi

if [ "${SKIP_VALIDATE:-0}" != "1" ]; then
  # Suffix-free template outside the repo: BSD/macOS mktemp does not expand a
  # template with a suffix after the X's and would create the literal file.
  TMP=$(mktemp "${TMPDIR:-/tmp}/records.XXXXXX")
  trap 'rm -f "$TMP"' EXIT
  printf '%s' "$RECORDS" | jq '.' > "$TMP"
  if ! command -v python3 >/dev/null || ! python3 -c 'import jsonschema' 2>/dev/null; then
    echo "python3 with jsonschema is required for validation: pip install jsonschema (or set SKIP_VALIDATE=1 to bypass)" >&2
    exit 1
  fi
  python3 scripts/validate.py "$SCHEMA" "$TMP"
fi

python3 scripts/build-index.py data "$OUT"
