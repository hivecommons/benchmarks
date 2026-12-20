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

## Detect

Four issues can open on their own. Each links the run that opened it:

- `pages: build or deploy failed`: a scheduled or `main` push run of `pages`
  failed (`alert-on-failure`). Go to [Triage](#triage).
- `benchmarks: no new fleet records in 24h`: the nightly scheduled run (`alert-on-stale`) or the hourly
  `live-verify` run found the newest real fleet record more than 24 hours old. The
  site still deployed. This is the `latest_published_at` old case below.
- `benchmarks: live site failed verification`: the hourly `live-verify` workflow
  could not fetch the served `https://hivecommons.dev/benchmarks/data/index.json`,
  found its `generated_at` older than 26h, or found a `source_commit` that is not
  on `main`. The pipeline may be green. Check the custom domain, DNS and
  certificate, the `github-pages` environment, and then go to [Triage](#triage).
- `benchmarks: schema/pricing.json has drifted from hive pricing.go`: the
  nightly scheduled run found `schema/pricing.json` out of step with hive's
  pricing (`alert-on-pricing-drift`). The site still deployed, but costs use
  stale rates until the changed rows are copied over.

Manual and pull request runs open no issue, and push runs never check freshness.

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

Recent workflow runs:

```sh
gh run list --repo hivecommons/benchmarks --workflow pages --limit 10
```

On `push` runs, `cancelled` is normal: the `pages` concurrency group keeps
only the newest pending run. `failure` on `push` or `schedule` is the problem.

## Triage

Open the first failing run (`gh run view <run-id> --repo hivecommons/benchmarks --log-failed`)
and find the failing step. Also find the commit where `main` first went red,
because that commit usually holds the cause.

| Failing step | Usual cause | Next check |
| --- | --- | --- |
| `Build and validate index`, lines `<id>: <path>: <message>` | A record does not match `schema/result.schema.json`, e.g. a new field or value from a newer hive exporter. | Find the file: `grep -rl '<id>' data/`. Check whether the schema or the publisher is wrong. |
| `Build and validate index`, `duplicate record ids:` or `duplicate ids:` | The same record id appears twice and the collapse rule in `data/README.md` (same id and same hive: latest `published_at` wins) does not cover it, e.g. two different `source.hive_id` values or no `hive_id`. | `grep -rl '<id>' data/` and compare `source.hive_id` and `published_at` in each copy. |
| `Build and validate index`, a `jq` parse error | A file under `data/` is not valid JSON. | Run `jq empty` on each file changed since the last green commit: `git diff --name-only <last-green>..main -- data`. |
| `Unit tests` or `Site unit tests` | A code change broke a test. Fleet commits do not touch code, so look at the last non-fleet commit. | Reproduce locally (see below). |
| `Guard against temp artifacts` | A build step left an untracked file in the tree. | The step prints the paths. |
| `deploy` (with `build` green) | GitHub Pages or Actions side, or the `github-pages` environment settings. | Check <https://www.githubstatus.com/>, then re-run the job. |

Reproduce the build locally, the same way CI runs it:

```sh
pip install jsonschema
python3 -m unittest discover -s scripts -p 'test_*.py'
node --test site/app.test.js
scripts/build-index.sh
scripts/check-no-temp-artifacts.sh
```

## Mitigate

Get `main` green again in the smallest step that keeps published data correct:

1. **The builder is wrong** (the data follows the documented rules but the
   scripts reject it): fix `scripts/build-index.sh` and `scripts/build-index.py`
   together, because both re-check the records, and add a test. #65 is an
   example.
2. **One bad record or file from the publisher**: open a PR that reverts the
   fleet commit that introduced it (`git revert <sha>`), and file the
   publisher bug in hivecommons/hive. The hub commits its own copy of that
   month file the next time a record in it changes, so a revert may only
   hold until then. Get the
   publisher fixed in the meantime, or apply option 1 if the record is valid.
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

## Rollback

Use this when a deploy succeeded but the site shows wrong data or a broken
page. Re-running an old run builds and deploys from that run's commit:

```sh
# the last run whose site you know was good
gh run list --repo hivecommons/benchmarks --workflow pages --status success --limit 10
gh run rerun <good-run-id> --repo hivecommons/benchmarks
```

This is temporary. The next push to `main` (at the latest the next hourly
fleet commit) deploys `main` again. Revert the bad change on `main` with a PR
so the fix stays.

## Verify

- The latest `pages` run on `main` is `success` and includes the `deploy` job.
- The live `data/index.json` has `source_commit` equal to the `main` head
  that deployed, and a fresh `generated_at`.
- The "last updated" line on the site matches `latest_published_at`, and the
  hive count and record count look plausible next to the previous deploy.

## After the incident

Close the `pages: build or deploy failed` issue once a deploy succeeds, and
the `benchmarks: no new fleet records in 24h` and `benchmarks: live site failed verification` issues once the live
`latest_published_at` is fresh again, and the
`benchmarks: schema/pricing.json has drifted from hive pricing.go` issue once
the PR that syncs `schema/pricing.json` merges. The workflow closes none of
them, and while one stays open the same failure opens no new issue, so the
next outage goes unreported.

If the site was stale for more than a few hours, or wrong numbers were
published, open an issue with the
[postmortem form](../.github/ISSUE_TEMPLATE/postmortem.yml) that records the timeline, the cause and the
follow-up (e.g. a publisher fix in hivecommons/hive or a new build-index test)
and link it from the fixing PR.
