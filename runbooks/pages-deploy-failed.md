# Pages deploy failed or the leaderboard is stale

## User impact

GitHub Pages keeps serving the **last successful deployment**. When the
`pages` workflow fails on `main`, the site stays up but stops updating. New
fleet records, which the hub commits hourly under `data/fleet/`, do not reach
the leaderboard. The only visible symptom is the "last updated" line under the
title. While `main` is red, every hourly fleet commit and the nightly
scheduled rebuild fails too, so the data falls further behind until the cause
is fixed.

A deploy that passed CI but publishes wrong numbers is a different case. It is
covered under [Rollback](#rollback).

Records that fail schema validation no longer fail the build at all: they are
quarantined — excluded from `data/index.json`, listed in the build log and in
the `benchmarks: records quarantined from the index` issue — and the site
deploys the valid remainder (#181). For record-level problems, publication now
stops only for duplicate record ids, a file under `data/` that is not valid
JSON, or a failing record with no usable `id` (see the Triage table). A pull
request run fails when it quarantines (`FAIL_ON_QUARANTINE`), so a data PR
that introduces an invalid record is red rather than silently incomplete.

## Detect

Nine issues can open on their own. Each links the run that opened it:

- `pages: build or deploy failed`: a scheduled or `main` push run of `pages`
  failed in its `build` or `deploy` job (`alert-on-failure`; a run that fails
  in an alert or recover job instead opens `pages: an alert job failed`, the
  next bullet). Go to [Triage](#triage).
- `pages: an alert job failed`: a scheduled or `main` push run of `pages`
  failed in one of the jobs that open or close the issues on this page — an
  `alert-on-*` or `recover-*` job — through a `gh` API error, an
  `issues: write` permissions regression or a `jq` change
  (`alert-on-alert-failure`). While that job is red its alerts open or close
  no issue: the nightly-only ones (stale fleet records, silent hives, pricing
  drift, hive-ports drift) can then wait up to 24h, and an issue left open
  suppresses the next alert of its class. Nothing watches the watcher itself:
  if `alert-on-alert-failure` is the job that failed, the run is red with no
  issue open (the same regress limit #122 accepted for `live-verify`), so a
  red scheduled or `main` push run with no matching issue is this case too.
  Open the linked run
  (`gh run view <run-id> --repo hivecommons/benchmarks --log-failed`), fix the
  failing job, and check the site and the open issues by hand per
  [Detect](#detect) until the run is green again.
- `benchmarks: records quarantined from the index`: a scheduled or `main` push
  run of `pages` found records under `data/` that do not match
  `schema/result.schema.json` and excluded them from `data/index.json`
  (`alert-on-quarantine`). The site deployed with the valid remainder; the
  issue lists each quarantined record as `<id>: <path>: <message>` — the
  message names the schema constraint that failed, never the record's value
  (#221), so read the record itself in `data/` by id. A repeat
  run comments the current list on the open issue. Pull request runs fail
  instead of quarantining. Go to [Triage](#triage).
- `benchmarks: no new fleet records in 24h`: the nightly scheduled run (`alert-on-stale`) or an hourly or
  manually dispatched `live-verify` run found the newest real fleet record more than 24 hours old.
  The hourly run reads the served index, so failing deploys raise this issue too,
  even though its body says the hub stopped publishing. If
  `pages: build or deploy failed`, `benchmarks: records quarantined from the
  index` (the newest records may be the quarantined ones) or
  `benchmarks: live site failed verification`
  is also open, or `source_commit` in the check below is behind `main` with an old
  `generated_at`, go to [Triage](#triage). Otherwise this is the
  `latest_published_at` old case below.
- `benchmarks: a hive has not published in 14d`: the nightly scheduled run
  found at least one real hive whose own newest record is more than 14 days
  old and that has been out of contact (no record, no check-in with the hub)
  for no more than 30 days, while the fleet as a whole may still be fresh (`alert-on-silent-hives`). The
  run's `Per-hive freshness` step lists the silent hive ids and ages. This is the
  one hive silent case below. The same issue opens for a hive the hub knows
  that has never had a record in the index: the step counts them under
  `never published:` but withholds their ids, because a hive that never
  published may have opted out and never agreed to appear in this
  repository's public run log. That is the one hive never published case
  below, which names them in a local run.
- `benchmarks: live site failed verification`: an hourly or manually dispatched
  `live-verify` run could not fetch the served `https://hivecommons.dev/benchmarks/data/index.json`,
  found its `generated_at` older than 26h, found a `source_commit` that is not
  on `main`, or could not fetch the served page itself
  (`https://hivecommons.dev/benchmarks/` or its `app.js`) or fetched a page that
  is not the leaderboard. The pipeline may be green. Check the custom domain, DNS and
  certificate, the `github-pages` environment, and then go to [Triage](#triage).
- `benchmarks: schema/pricing.json has drifted from hive pricing.go`: the
  nightly scheduled run found `schema/pricing.json` out of step with hive's
  pricing (`alert-on-pricing-drift`). The site still deployed, but costs use
  stale rates until the changed rows are copied over. Go to
  [Sync the price table](#sync-the-price-table).
- `benchmarks: the model-id and harness ports have drifted from hive`: the
  nightly scheduled run found the Python ports of hive's Go logic —
  `scripts/modelid.py`, `scripts/costlib.py` and the harness-id lists — or
  the hand-parsed hive data contracts — the evidence-bundle fields, the
  launch-cost store shape and the cost-ref spelling in
  `scripts/convert-evidence.py` and `scripts/costlib.py` — out
  of step with hive's own test tables, bundle schema and store writer
  (`alert-on-hive-ports-drift`). The site
  still deployed, but a changed folding rule can split or fold a model's rows
  wrong, a harness new in hive is missing here, and a renamed bundle field or
  store key silently skews or degrades the published records until the ports
  are synced. Go to [Re-sync the hive ports](#re-sync-the-hive-ports).
- `benchmarks: live-verify run failed`: a scheduled `live-verify` run failed
  outside its `continue-on-error` verification steps — the checkout, the
  `report` step that opens the issues above, or the `recover` job that closes
  them (`alert-on-failure`; scheduled
  runs only). If the checkout or `report` failed, the monitor is dark, so the
  issues above are not being opened either: check the site manually with the
  curl below. If only `recover` failed, the site verified, but an issue above
  may be left open: close it by hand once the site checks pass. Then open the
  linked run
  (`gh run view <run-id> --repo hivecommons/benchmarks --log-failed`) and fix
  the failing step.

In the `pages` workflow, manual and pull request runs open no issue, and
push runs never check freshness. `live-verify` is different: it also has a
`workflow_dispatch` trigger, and its `report` and `recover` jobs are not
gated on the event, so a manually dispatched run opens the same issues as a
scheduled one and, when it passes, closes the same ones a scheduled pass
closes. An issue pointing at a `workflow_dispatch` run is a teammate's
manual check, not a misfired schedule. Only the monitor's own failure alert
(`alert-on-failure`) is schedule-only.

The README promises that the site lags the fleet by at most about two hours.
Check that promise against the live index:

```sh
curl -sL https://hivecommons.dev/benchmarks/data/index.json \
  | jq '{generated_at, latest_published_at, source_commit, count}'
git ls-remote https://github.com/hivecommons/benchmarks refs/heads/main
```

- `source_commit` behind `main`, and `generated_at` more than about two hours
  old: deploys are failing. Go to [Triage](#triage).
- `generated_at` recent but `latest_published_at` old: the site is deploying
  but no new records are arriving. The publisher is the hub in
  hivecommons/hive, not this repository. Check for recent `🌱 fleet:` commits
  on `main`, and file the problem in hivecommons/hive if they have stopped.
  `scripts/check-freshness.py` makes the same check against a locally built
  index and exits 1 when the newest real record is more than 24 hours old:
  `scripts/build-index.sh && python3 scripts/check-freshness.py`.
  `published_at` comes from each spoke's own clock, so a time more than an hour
  ahead is ignored: the check prints `ignored future-dated
  latest_published_at=...` and judges the other hives. `--per-hive` marks that
  hive `(future-dated)` and does not count the record as recent. The site's
  "last updated" line still shows the future time; fix the clock on that hive's
  host.
- One hive silent: `latest_published_at` is fresh, but one hive's own
  `hives[].latest_published_at` is old, so its leaderboard rows are frozen at
  its last month. List them with
  `scripts/build-index.sh && python3 scripts/check-freshness.py --per-hive
  --hub-status /tmp/hub-status.json`, after saving the hub's status there
  as the nightly run does (`curl -fsSL
  https://hive.hivecommons.dev/api/hub/benchmarks > /tmp/hub-status.json`)
  (exits 1 when a hive is silent: its newest record is more than 14 days old
  and it has been out of contact, with no record and no check-in with the
  hub, for no more than 30 days. A hive out of contact for more than 30 days
  is listed as dormant and does not fail: the alert covers the window in
  which a broken export can still be told from a wind-down, and stops once
  there is nothing left to act on. `--dormant-days` changes the 30 days; the
  default is `DEFAULT_DORMANT_DAYS` in the script. `--max-silent-days`
  changes the 14 days; the default is `DEFAULT_MAX_SILENT_DAYS` in the
  script. A dormant hive that
  publishes or checks in again is fresh or idle again on the next run).
  Silent does not mean stopped. A hive publishes a record only when an agent
  opened or reviewed a PR, so a hive that is running but advisory-only,
  paused or out of model quota also goes quiet. With the hub's status a hive
  that contacted the hub within the same 14 days (`last_contact`) is
  listed as idle instead, however old its newest record is: contact, not
  record age, ends the alert. An older `last_contact` does not make a hive
  idle, but the 30-day dormancy clock runs from it when it is newer than the
  hive's newest record. `last_contact` arrived with
  hivecommons/hive#26659 (merged 2026-12-24): a spoke with nothing new to
  publish still checks in with the hub, and only a spoke running a build
  with that change sends one, so a healthy hive on an older build is
  reported silent until it upgrades. If the
  output has a `::warning::hub status unavailable` line, the status fetch
  failed or the response had no `last_contact`, so no hive could be listed
  as idle: fetch the status again and re-run before treating the listed
  hives as silent. A hive
  or hub too old to report `last_contact` shows as silent too, so check the
  hive itself (`/api/status`) before calling it a wind-down:
  `benchmarks.publish: true`, no `benchmarks.last_error` and zero records
  from `/api/benchmarks/export?since=<watermark_at>` mean idle.
  Rule out a local cause first: if the silent hive's records arrive through
  the manual backfill (`scripts/backfill-from-cluster.sh`, a recovery path
  being retired, see ROADMAP.md) rather than its own spoke publisher, a failed
  scrape on the operator's machine looks identical to a silent hive. The
  backfill script records a per-namespace outcome, prints a summary, and exits nonzero
  in six cases. A namespace with `benchmarks.publish: false` instead reports
  `opted-out` and succeeds without converting or changing existing records;
  `benchmarks.repo_consent: false` reports `repo-consent=withheld`. The failure
  cases are: no hive-hosted-* namespace matched at all; a namespace
  matched but produced no evidence; `convert-evidence.py` failed for a
  namespace; the meta capture failed for a namespace that scraped ok (its
  records were not written, because without the hive id from
  `/etc/hive/hive.yaml` the hive would be re-keyed to its namespace and its
  history would duplicate on the leaderboard); the launch-cost fetch
  failed for a namespace that scraped ok; or, with `--require-keys`, no
  signing key was in the registry for a namespace that scraped ok (its
  records were withheld rather than published unverified — add the hive's
  key, see `keys/README.md`, and re-run). In the launch-cost case the hive's
  records were still written, but without
  attributed cost, so committing them would silently publish fleet-median
  cost imputations — the exit does not mean nothing was scraped. Each
  record's `source.cluster` comes from the kube context, which the script
  passes to `convert-evidence.py` as `--cluster`: `lke` when the context
  name contains `lke`, `oke` when it contains `oke`, otherwise the raw
  context name. A hand-run `convert-evidence.py` without `--cluster`
  writes records with no `source.cluster`, so pass the same label when re-converting
  a saved evidence tree. That
  contract holds only where the script's kubectl calls are bounded (#233):
  the API calls carry `--request-timeout` and the execs run under
  `timeout(1)`, so a pod that is Running but wedged fails its namespace
  instead of hanging the run. Stock macOS has no `timeout(1)`, so there the
  execs run unbounded and a wedged pod can still hang the whole run with
  no outcome recorded — the only signals are the script's startup WARN
  (`WARN: timeout(1) not found; kubectl execs run unbounded`) and its
  prerequisite comment; install a `timeout(1)` (e.g. coreutils) or run the
  script from Linux to restore the bounds. They are 30s for the API calls,
  300s for the evidence tar and 60s for the launch-cost and meta execs,
  and each is env-overridable for a slow link: `BACKFILL_API_TIMEOUT`,
  `BACKFILL_EXEC_TIMEOUT` and `BACKFILL_FETCH_TIMEOUT`. A call that
  exceeds its bound fails like any other — the evidence tar through the
  `exec-failed` outcome, the launch-cost and meta captures through their
  own `failed` outcomes — so on a slow link a namespace the bounds failed
  reads in the summary like a broken pod: raise that bound for the run
  before blaming the hive. Re-run it
  and read its summary before investigating the hive itself. Every
  `data/fleet/` commit since 2026-11-23 is the hub App's, so no hive's records
  arrive through the backfill today. To check one hive, look at the author of
  its newest record commit, `git log -1 --format='%an' -- data/fleet/<hash>`:
  `hivecommons-hive[bot]` means the hub carries it. A person's name earlier in
  the history may just be one of the three non-App commits: the 2026-11-11
  import, the 2026-11-11 cost commit or the 2026-11-23 duplicate removal.
  The data cannot say why a hive
  went quiet, but it narrows the cause before you ask. The `--per-hive` output
  names each silent hive's recently worked
  repos (from its consented records), which gives an org member a handle
  besides the anonymous hash and a second signal: repos that went quiet at
  the same time as the records — or an org or repo that no longer exists —
  mean the agent work stopped (an idle hive or a wind-down), while agents
  still merging in those repos with no records arriving points at a broken
  export. A hive whose
  records all carry `repo_consent: false` has no `source.org` and no repo
  names to address, so only its owner can recognize the hive id — and if no
  owner replies, that hive's row of a silent-hives issue ends by dormancy
  (see [After the incident](#after-the-incident)). Do not
  read anything into the silent hive's last `source.hive_version`: it is
  stamped only when a record is published, so it freezes for an idle hive that
  upgrades daily just as it does for a dead one. The running version is in the
  hive's own `/api/version`. One
  silent-failure mode is already known: before hivecommons/hive#18887
  (2026-11-18), the spoke publisher wedged permanently on a hub 413 (batch
  capped by record count, the identical batch retried forever) and surfaced
  no error anywhere but the spoke's own `/api/status` (`benchmarks.last_error`);
  the fix reaches a spoke only with its next image update, so a wedged hive
  recovers by upgrading its hub. Ask the owner whether the hive was wound
  down or opted out (`benchmarks.publish: false`), and point a hive that
  should still be publishing at that check. If it should still be publishing
  and upgrading does not clear it, its hub spoke or exporter is broken: file
  that in hivecommons/hive with the hive id and its last `published_at`.
- One hive never published: the index lists only hives with a record, so a
  hive whose export broke before its first one has no row to go stale. The
  `--per-hive --hub-status` command above compares the hub's `hives` (record
  counts) and `last_contact` with the index and counts each hive the index
  lacks. The nightly run's step log, and the command as written above, print
  the count only: a hive that never published may have opted out, so it never
  agreed to appear in this repository, and its id is kept out of the public
  run log. To see which hives they are, re-run the same command locally with
  `--name-unpublished`, after saving the hub's status as above:
  `python3 scripts/check-freshness.py --per-hive --hub-status
  /tmp/hub-status.json --name-unpublished`. That output, and the sections
  below, are for the maintainer's machine, not for a PR or an issue. Under
  `never published:` (exits 1) the hub heard from the hive within
  the last 30 days, and `hub_records` says where to look:
  - `hub_records` above 0: the hub accepted records the index does not have.
    A hive's first batch takes up to about two hours to arrive, so re-run
    first. Then check whether
    `benchmarks: records quarantined from the index` lists its records, and
    whether the hub publishes (`last_error`, `pending_files` and `enabled` in
    the saved status).
  - `hub_records=0`: the hive checked in, then went more than 14 days without
    a check-in or a record. Its export broke, it was wound down, or it opted
    out. Ask the owner and check its `/api/status` as for a silent hive.

  Under `never published, not alerted:` are hives still checking in with
  nothing to publish yet (idle), out of contact for more than 30 days, or with
  `last_contact=unknown`. A hive the hub counts at 0 records in `hives` had
  its records removed ([data-takedown.md](data-takedown.md)) and is not
  listed. The check cannot see a spoke that never got a single batch accepted:
  the hub's status does not name it, so check a new hive's own `/api/status`
  (`benchmarks.last_error`) when it is onboarded.

Recent workflow runs:

```sh
gh run list --repo hivecommons/benchmarks --workflow pages --limit 10
```

On `push` runs, `cancelled` is normal: the `pages` concurrency group keeps
only the newest pending run. `failure` on `push` or `schedule` is the problem.
The exception is a run you re-ran for a [Rollback](#rollback): `cancelled` there
means the rollback did not deploy.

## Triage

Open the first failing run (`gh run view <run-id> --repo hivecommons/benchmarks --log-failed`)
and find the failing step. Also find the commit where `main` first went red,
because that commit usually holds the cause.

| Failing step | Usual cause | Next check |
| --- | --- | --- |
| Quarantine: `benchmarks: records quarantined from the index`, or `Build and validate index` on a pull request run, lines `<id>: <path>: <message>` | A record does not match `schema/result.schema.json`, e.g. a new field or value from a newer hive exporter. On `main` the build quarantined it and deployed the rest; on a PR it failed the check. The message names the failed constraint only — the record's value stays out of the log and the issue (#221). | Find the file: `grep -rl '<id>' data/`, and read the record there to see the value that failed. Check whether the schema or the publisher is wrong, then use Mitigate option 1 or 3; the quarantine clears on the next build once the records validate. |
| `Build and validate index`, a record with no usable `id` (`?: <path>: <message>`, then `cannot be quarantined`) | The record fails validation and has no `id` to exclude it by, so the build fails rather than publish it unvalidated. | `grep -rl` for the record's other fields. Fix the publisher; a revert of the fleet commit holds no better here than anywhere else, so fix it at the source. |
| `Build and validate index`, `duplicate ids: <count>`, then lines `<id>: <file> (hive_id=…, published_at=…)` | The same record id appears twice and the collapse rule in `data/README.md` (same id and same hive: latest `published_at` wins) does not cover it, e.g. two different `source.hive_id` values or no `hive_id`. | The log lists every copy of each duplicate id (first 500 ids) with its file, `source.hive_id` and `published_at` (`missing` when the record has none): compare them to see which hive or file produced the collision. |
| `Build and validate index`, a traceback ending `<file>: not valid JSON` | That file under `data/` is not valid JSON. | Run `jq empty <file>`, then fix it at the publisher or revert the commit that added it. |
| The dependency install (`Run pip install --quiet --require-hashes -r requirements-ci.txt`, the unnamed step before `Unit tests`), `THESE PACKAGES DO NOT MATCH THE HASHES` | A hash in `requirements-ci.txt` no longer matches what PyPI serves for the pinned version: a PyPI artifact was replaced (possible tampering — the supply-chain event the pinning exists to catch), or a Dependabot bump edited a version pin without regenerating the full `--hash` set for every file of the new version. | Do not re-pin or bypass on the spot. Compare the failing hash against that version's file digests on pypi.org and its release history: a re-uploaded artifact is a supply-chain incident to investigate (do not install the mismatched package), not a CI flake. Re-pin only from verified PyPI digests, regenerating the whole hash set for the package (`pip download <pkg>==<version> --no-deps` then `pip hash` on each wheel, or `pip-compile --generate-hashes`) and keeping `--require-hashes` in place — never drop the flag to unblock the deploy. A Dependabot bump that fails here is a bad bump: close it rather than merging it. |
| `Unit tests` or `Site unit tests` | A code change broke a test, or dropped `scripts/` below the 90% coverage floor or `site/app.js` below the 90% line-coverage floor (the step log names the missing lines). Fleet commits do not touch code, so look at the last non-fleet commit. | Reproduce locally (see below). |
| `Guard against temp artifacts` | A build step left an untracked file in the tree. | The step prints the paths. |
| `Pricing drift check` (`::warning::` lines; the step never fails the run) | hive changed `pkg/tokens/pricing.go` and `schema/pricing.json` was not synced. On nightly runs this opens the pricing-drift issue. | `python3 scripts/check-pricing-drift.py` lists the changed rows. Go to [Sync the price table](#sync-the-price-table). |
| `Hive ports drift check` (`::warning::` lines; the step never fails the run) | hive changed its model-id resolver, model normalizer, harness list, evidence-bundle fields, launch-cost store shape or cost-ref spelling and the Python ports in `scripts/` were not synced. On nightly runs this opens the hive-ports-drift issue. | `python3 scripts/check-hive-ports-drift.py` lists the mismatching cases. Go to [Re-sync the hive ports](#re-sync-the-hive-ports). |
| `deploy` (with `build` green) | GitHub Pages or Actions side, or the `github-pages` environment settings. | Check <https://www.githubstatus.com/>, then re-run the job. |

Reproduce the build locally, the same way CI runs it (CI uses Python 3.12; the pinned
requirements need 3.12 or newer):

```sh
pip install --require-hashes -r requirements-ci.txt
python3 -m coverage run --rcfile=.coveragerc -m unittest discover -s scripts -p 'test_*.py'
python3 -m coverage combine --rcfile=.coveragerc
python3 -m coverage report --rcfile=.coveragerc --fail-under=90
node --test --experimental-test-coverage --test-coverage-include=site/app.js --test-coverage-lines=90 site/*.test.js
scripts/build-index.sh
scripts/check-no-temp-artifacts.sh
```

## Mitigate

Get `main` green again in the smallest step that keeps published data correct:

1. **The builder is wrong** (the data follows the documented rules but the
   scripts reject it): fix `scripts/build-index.sh` and `scripts/build-index.py`
   together, because both re-check the records, and add a test. #65 is an
   example. Fold the record in the builder only when the record is valid and
   the builder misreads it (the `cost.basis` `""` → `unknown` fold in
   `scripts/build-index.sh` is the example); anything else belongs in the
   schema (option 3) or the publisher, and is quarantined until then.
2. **One bad record or file from the publisher**: on `main` the build already
   quarantined it — excluded it from `data/index.json`, deployed the valid
   remainder and opened `benchmarks: records quarantined from the index`, so
   `main` is green and the site is up. Fix the publisher or the schema
   (options 1 and 3); the quarantine clears on the next build once the
   records validate, and the issue closes on the first run that quarantines
   nothing. Reverting the fleet commit no longer keeps `main` green (the hub
   re-commits its own copy of that month file the next time a record in it
   changes, so a revert may only hold until then); it remains the move for a
   file that is not valid JSON, which still fails the build, and for a record
   that passes validation but must not be published — for privacy, follow
   [data-takedown.md](data-takedown.md), because a re-run can publish a
   reverted record again.
3. **The schema is too strict** for a field the publisher legitimately sends:
   update `schema/result.schema.json`, `data/README.md` and the sample records
   in one PR (see CONTRIBUTING.md).

Do not edit `data/fleet/**` records by hand to get past validation. The hub's
next commit of that file overwrites the edit, and the edit hides the real
problem.

After the fix merges, the push run on `main` deploys. If no push is pending,
start a run manually:

```sh
gh workflow run pages --repo hivecommons/benchmarks --ref main
```

### Sync the price table

Use this for the `benchmarks: schema/pricing.json has drifted from hive pricing.go`
issue. The site is up; only the cost figures use old rates.

1. List the differences: `python3 scripts/check-pricing-drift.py`. It fetches
   the `pricing.go` named in the `source` field of `schema/pricing.json` and
   prints each row that was added, removed or changed. If it prints
   `pricing drift check could not run` instead, the issue is not about rates:
   the `source` file moved (HTTP 404 or 410) or its `modelPrices` table can no
   longer be read. Fix `source`, or the parser in the script.
2. Copy the changed rows from that `source` file into `schema/pricing.json`
   (keys are normalized model ids, see its `$comment`), and set `as_of` to the
   date of the hive change.
3. Pin the corrected rows in `PinnedPriceTableTest` in
   `scripts/test_costlib.py`, so a later edit cannot silently revert them.
4. Check: `python3 scripts/check-pricing-drift.py --fail` exits 0, and
   `python3 -m unittest discover -s scripts -p 'test_*.py'` passes.
5. Open one PR with both files; #79 and #98 are examples. Close the issue when
   it merges (see [After the incident](#after-the-incident)).

### Re-sync the hive ports

Use this for the `benchmarks: the model-id and harness ports have drifted
from hive` issue. The site is up; only the ports of hive's Go logic and the
hive-owned data contracts this repository hand-parses are stale.

1. List the differences: `python3 scripts/check-hive-ports-drift.py`. It
   fetches hive's own Go test tables (`modelfamily_test.go`,
   `pricing_test.go`), harness list and cost-kind constants (`convert.go`),
   cost-ref spelling fixture (`convert_test.go`), evidence-bundle field
   schema (`src/pkg/evidence/schema/v1.json`) and launch-cost store writer
   structs (`pkg/dashboard/collect/launch_cost*.go`, `pkg/tokens/launch.go`),
   replays every case through `scripts/modelid.py`, `scripts/costlib.py` and
   `scripts/convert-evidence.py`, and diffs the harness ids against
   `schema/result.schema.json` and `scripts/convert-evidence.py`. If it
   prints `hive ports drift check could not run` instead, the issue is not
   about the ports: a source file moved (HTTP 404 or 410) or its test tables
   can no longer be parsed. Fix the URL or the parser in the script.
2. For a harness difference, add the new harness id to the schema enum, the
   `HARNESSES` set in `scripts/convert-evidence.py`, `HIVE_HARNESSES` in
   `scripts/test_harnesses_agree.py` and `HARNESS_LABELS` in `site/app.js`;
   that test pins all four lists to each other.
3. For a model-id difference, port the changed folding or vendor rule into
   `scripts/modelid.py` or `scripts/costlib.py` and pin the case in
   `scripts/test_modelid.py` or `scripts/test_costlib.py`. Where the port
   legitimately diverges, record the case in `KNOWN_RESOLVE_DIFFERENCES`,
   `KNOWN_CANONICAL_DIFFERENCES` or `KNOWN_NORMALIZE_DIFFERENCES` in `scripts/check-hive-ports-drift.py`
   instead, with the reason, as the existing entries do.
4. For an evidence-bundle field difference, port the renamed field into
   `scripts/convert-evidence.py` and its `BUNDLE_FIELDS` list, and pin it in
   `scripts/test_convert_evidence.py` (the fixtures there carry exactly the
   declared paths). For a launch-cost store difference, port the renamed
   section or key into `scripts/costlib.py` and its `LAUNCH_STORE_SHAPE`
   table, and pin it in `scripts/test_costlib.py`. For a cost-ref spelling
   or kind difference, port it into `cost_refs` in
   `scripts/convert-evidence.py` and pin it in `scripts/test_convert_evidence.py`.
   Where a divergence is deliberate, record it in `KNOWN_BUNDLE_DIFFERENCES`,
   `KNOWN_STORE_DIFFERENCES` or `KNOWN_COST_REF_DIFFERENCES` in
   `scripts/check-hive-ports-drift.py` instead, with the reason, as the
   existing entries do — the lists fail the check the moment a recorded
   divergence no longer holds.
5. Check: `python3 scripts/check-hive-ports-drift.py --fail` exits 0, and
   `python3 -m unittest discover -s scripts -p 'test_*.py'` passes.
6. Open one PR; close the issue when it merges (see
   [After the incident](#after-the-incident)).

## Rollback

Use this when a deploy succeeded but the site shows wrong data or a broken
page. If the data must not be public (a privacy leak or a takedown), follow
[data-takedown.md](data-takedown.md) instead: a re-run can publish it again.
Re-running an old run builds and deploys from that run's commit. Pick a
`push` run: a `pull_request` run never deploys, so re-running it changes nothing
on the site, and re-running a `schedule` run repeats the nightly freshness and
pricing checks on the old commit, which can open alerts that are not true now.

```sh
# the last run whose site you know was good
gh run list --repo hivecommons/benchmarks --workflow pages --branch main --event push --status success --limit 10
gh run rerun <good-run-id> --repo hivecommons/benchmarks
```

The re-run may never start. While another `pages` run is in progress it waits
as the pending run of the `pages` concurrency group, and the next push to
`main` cancels it. Fleet commits often land seconds apart, so do not assume it
deployed. Wait for it to finish:

```sh
gh run watch <good-run-id> --repo hivecommons/benchmarks --exit-status
```

If it ends `cancelled`, issue the same `gh run rerun` again and watch it again.
Keep the run id: a cancelled re-run no longer shows up in the
`--status success` list above.

When it ends `success`, check that the site serves the good commit. The two
values must be equal:

```sh
gh run view <good-run-id> --repo hivecommons/benchmarks --json headSha --jq .headSha
curl -sL https://hivecommons.dev/benchmarks/data/index.json | jq -r .source_commit
```

The rollback is in place only then. `source_commit` is the good run's commit
here, not the `main` head. If it is a newer commit, a later push has already
deployed over the rollback.

This is temporary. The next push to `main` (at the latest the next hourly
fleet commit) deploys `main` again. Revert the bad change on `main` with a PR
so the fix stays.

## Verify

- The latest `pages` run on `main` is `success` and includes the `deploy` job.
- The live `data/index.json` has `source_commit` equal to the `main` head
  that deployed, and a fresh `generated_at`. After a rollback it equals the
  good run's commit instead (see [Rollback](#rollback)).
- The "last updated" line on the site matches `latest_published_at`, and the
  hive count and record count look plausible next to the previous deploy.
- `benchmarks: records quarantined from the index` is closed, or open with a
  quarantine list you are already working through: a count drop next to the
  previous deploy with that issue open is the quarantine, not lost data.

## After the incident

The `pages` workflow closes seven of the alert issues, with a comment
linking the recovering run:

- `pages: build or deploy failed` closes when a scheduled or `main` push run
  builds and deploys successfully.
- `benchmarks: records quarantined from the index` closes when a scheduled or
  `main` push run quarantines nothing: every record under `data/` validated.
- `benchmarks: no new fleet records in 24h` closes when a nightly scheduled run
  finds the newest fleet record fresh again.
- `benchmarks: schema/pricing.json has drifted from hive pricing.go` closes when
  a nightly scheduled run finds no drift.
- `benchmarks: the model-id and harness ports have drifted from hive` closes
  when a nightly scheduled run finds the ports back in step with hive's Go.
- `benchmarks: a hive has not published in 14d` closes when a nightly scheduled
  run finds no silent hive: each one is publishing again, idle but in contact
  with the hub, or dormant after more than 30 days with no record and no
  check-in (`--dormant-days`), and no never-published hive is alerted. Dormancy is the check's own wind-down determination, and
  where a consent-opted-out hive that is not in contact with the hub ends up,
  because it publishes no org or repo name its owner could be addressed by.
- `pages: an alert job failed` closes when a nightly scheduled run completes
  with `build`, `deploy` and every alert and recover job green — succeeded or
  legitimately skipped, never cancelled (`recover-alert-failure`). A `main`
  push run cannot close it: the nightly-only alert jobs are skipped there,
  not proven healthy, so a push-run close would hide a persistent nightly
  failure behind repeated "Recovered" comments.

While one of the `pages` workflow's alert issues or `benchmarks: live-verify
run failed` is open, a repeat failure comments its run URL on the existing
issue instead of opening a duplicate, so check the comments for a second,
different outage. The quarantine issue comments the current quarantine list,
not just the run URL, so its newest comment is the up-to-date set of excluded
records. Two cases get no repeat comments: the silent-hives issue
(read the newest nightly run's `Per-hive freshness` step, which lists the
silent hives and counts the never-published ones without naming them) and the
issues `live-verify` opens for the served site (read the newest `live-verify`
run).

The hourly `live-verify` workflow (a manually dispatched run behaves the
same) closes its own two: `benchmarks: live-verify run failed`
once a run completes again, and `benchmarks: live site failed verification` once
the served index and page pass. Close an issue by hand if you need it cleared
before its recovery run (the stale and pricing issues close on the next nightly
run). A stale open issue suppresses new alerts of its class.

Closing the silent-hives issue by hand does not hold while any hive is still
silent, even if every owner confirmed a wind-down: the check cannot
see that confirmation, so the next nightly run opens a new issue. Record the
confirmation on the open issue and let the workflow close it.

If the site was stale for more than a few hours, or wrong numbers were
published, open an issue with the
[postmortem form](../.github/ISSUE_TEMPLATE/postmortem.yml) that records the timeline, the cause and the
follow-up (e.g. a publisher fix in hivecommons/hive or a new build-index test)
and link it from the fixing PR.
