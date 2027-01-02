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

A removed record comes back if its hive is still sending. The hive sends a pull
request's records again whenever its evidence changes (for example when the pull
request merges), and the hub merges them into the month file by record id.

1. Ask the hive owner to change `hive.yaml`, or Settings → Features →
   Benchmarks. Neither setting changes records the hub already holds.
   - Takedown, or a leak of anything other than a repository or org name:
     `benchmarks.publish: false` (stop publishing).
   - Leak of a repository or org name only: `benchmarks.repo_consent: false` is
     enough (keep publishing without those names).
2. For a leak that cannot wait for the owner, or that affects several hives, ask
   the hub operator to set `HIVE_BENCHMARKS_PUBLISH_DISABLED=1` on the hub and
   restart it. Check that the status endpoint under [Verify](#verify) shows
   `enabled: false`. This stops commits for **every** hive. The hub still accepts
   and stores records, so it does not replace step 1.
   `benchmarks: no new fleet records in 24h` will open if it stays off for a day.
3. Confirm step 1 took effect. Being asked, or having agreed, is not enough: have
   the owner of each affected hive read `benchmarks` in their hive's
   `GET /api/status`, which reports the running configuration. It must show the
   `hive_hash` you are removing, and `publish: false` (or `repo_consent: false`,
   where that is enough). Then wait one hour, because a push that had already
   started can still arrive.
4. If the hive's records arrive through `scripts/backfill-from-cluster.sh`,
   stop that path too. Use a checkout with the backfill consent handling: it
   skips conversion when `benchmarks.publish: false`, so removed record ids are
   not merged back, and emits no repo or org names when
   `benchmarks.repo_consent: false`. The next backfill summary must report
   `opted-out` for a full takedown, or `repo-consent=withheld` for a name-only
   remedy. An older backfill copy ignores both settings: until the operator can
   update it, do not run it against a context containing the affected hive.
   Suspend a scheduled backfill if necessary. Every `data/fleet/` commit since
   2026-11-23 is the hub App's, so no hive's records arrive that way today and
   this step usually has nothing to stop: confirm it for the affected hive with
   `git log -1 --format='%an' -- data/fleet/<hash>` (`hivecommons-hive[bot]`
   means the hub carries it). The script is being retired (see ROADMAP.md,
   "Retire the manual backfill").

Do not edit the hub copy until step 3 is done for every affected hive. For a
backfill-published hive, step 4 must also be done before removing records here.
If the hub is disabled (step 2), you can
[remove from this repository](#remove-from-this-repository) while you wait. If an
owner cannot be reached, the hub must stay disabled.

## Remove from the hub

The hub has no delete endpoint, so this needs the hub operator, with access to
the hub's `/data` volume. Finish [step 3 above](#stop-the-source) first.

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
git fetch origin main
git grep -lF -e '<leaked value or hive_hash>' origin/main -- data/
live=$(mktemp)
curl -sSL --fail -o "$live" https://hivecommons.dev/benchmarks/data/index.json &&
  git merge-base --is-ancestor <removal merge commit> "$(jq -r .source_commit "$live")" &&
  grep -cF -- '<leaked value or hive_hash>' "$live"
curl -s https://hive.hivecommons.dev/api/hub/benchmarks | jq '{enabled, pending_files, last_error, records: .hives["<hive_hash>"], last_contact: .last_contact["<hive_hash>"]}'
```

- `git grep` prints nothing. Do not rely on the live index for this:
  `index.json` holds aggregates, so it never contains `notes`, `agent.name` or
  record ids, and it lists a repository only if the hive worked on it in its
  final 30 days.
- The live index check prints `0`. No output is not a pass: the fetch failed, or
  the served site was not yet built from the removal.
- `records` matches what is left for that hive (`0` after a takedown).
- With `publish: false`, `last_contact` (a UTC date) stays at or before the day
  step 3 was finished. A later date means the hive is still sending: go back to
  [Stop the source](#stop-the-source).
- If the hub was disabled, ask the hub operator to unset
  `HIVE_BENCHMARKS_PUBLISH_DISABLED` and restart it only when both are true:
  1. step 3 is confirmed for every affected hive;
  2. the hub copy, checked again just before the change, is still clean. The hub
     kept storing records while it was disabled.

  Then re-run both checks after the next hourly publish.

The owner must keep the setting. Turning it back on sends every record whose
evidence changed in the meantime. After a leak, turn it back on only once the
cause is fixed.

Tell the affected hive owner what was removed.
