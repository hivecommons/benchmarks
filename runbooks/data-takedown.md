# Remove published records (privacy leak or takedown)

## When to use

- A private repository name, a login, prompt or finding text, or anything else
  [SECURITY.md](../SECURITY.md) lists as a privacy leak is in published data.
  Take the report privately. Do not open a public issue for it.
- A publisher opened an issue titled `takedown: <hive_id>` (see
  [GOVERNANCE.md](../GOVERNANCE.md)). `<hive_id>` is the hive hash. Records are
  removed and the site rebuilt within 7 days.

## Do not

- Do not use a `gh run rerun` rollback for this. A re-run builds from the run's
  own commit, so it publishes the removed records again. That applies to every
  run older than the removal, during and after the incident.
- Do not only delete the files here. The hub in hivecommons/hive keeps its own
  copy of each month file (`/data/benchmarks/<hive_hash>/<yyyy-mm>.json`) and
  commits the whole file again the next time a record in that month changes.
- Do not repeat the leaked value in a branch name, commit message, PR title or
  PR description.

Records under `data/` outside `data/fleet/` were added by hand, not by the hub.
For those, skip to [Remove from this repository](#remove-from-this-repository).

## Stop the source

1. Ask the hive owner to set `benchmarks.publish: false` (stop publishing) or
   `benchmarks.repo_consent: false` (keep publishing without repository or org
   names) in `hive.yaml`. Neither setting changes records the hub already holds.
2. For a leak that cannot wait for the owner, or that affects several hives, ask
   the hub operator to set `HIVE_BENCHMARKS_PUBLISH_DISABLED=1` on the hub and
   restart it. This stops commits for **every** hive. The hub still accepts and
   stores records. `benchmarks: no new fleet records in 24h` will open if it
   stays off for a day.

## Remove from the hub

The hub has no delete endpoint, so this needs the hub operator, with access to
the hub's `/data` volume.

In each affected `/data/benchmarks/<hive_hash>/<yyyy-mm>.json`, remove the
affected records. Leave a file with no records as `[]`; do not delete it,
because a file still queued for publishing would then fail on every run.

## Remove from this repository

Find the files, then drop the records. Pick the filter that matches the case:

```sh
grep -rlF -- '<leaked value>' data/   # or: ls data/fleet/<hive_hash>/

# every record naming one repository
jq -c 'map(select(.task.repo != "<owner>/<name>"))' <file> > <file>.new && mv <file>.new <file>
# every record of a hive (takedown)
echo '[]' > <file>

scripts/build-index.sh
```

The filter expects a file holding an array, as `data/fleet/` files do. Edit a
single-record file by hand or delete it.

Open a PR and merge it. The push run of `pages` on `main` rebuilds and deploys
the index. The diff of this PR shows what was removed, and git history keeps it:
[SECURITY.md](../SECURITY.md) covers assessing a history rewrite.

The nightly `Per-hive freshness` step prints repository names in its public run
log. If it printed the leaked name, delete that run's logs:

```sh
gh api -X DELETE repos/hivecommons/benchmarks/actions/runs/<run-id>/logs
```

## Verify

```sh
curl -sL https://hivecommons.dev/benchmarks/data/index.json | grep -cF -- '<leaked value or hive_hash>'
curl -s https://hive.hivecommons.dev/api/hub/benchmarks | jq '{enabled, pending_files, last_error, records: .hives["<hive_hash>"]}'
```

- The first command prints `0`.
- `records` matches what is left for that hive (`0` after a takedown).
- If the publisher was disabled, ask the hub operator to unset
  `HIVE_BENCHMARKS_PUBLISH_DISABLED` only after the hub copy is clean, then
  re-run both checks after the next hourly publish.

Tell the affected hive owner what was removed.
