# Runbooks

Operational procedures for the benchmarks site at <https://hivecommons.dev/benchmarks/>.

| Runbook | Use when |
| --- | --- |
| [pages-deploy-failed.md](pages-deploy-failed.md) | The `pages` workflow is red on `main`, the site's "last updated" time is falling behind, a `benchmarks: no new fleet records in 24h`, `benchmarks: records quarantined from the index`, `benchmarks: a hive has not published in 14d`, `benchmarks: live site failed verification`, `benchmarks: live-verify run failed`, `benchmarks: schema/pricing.json has drifted from hive pricing.go`, `benchmarks: the model-id and harness ports have drifted from hive` or `pages: an alert job failed` issue opened, or a bad deploy needs rolling back. |
| [data-takedown.md](data-takedown.md) | A privacy leak is in published data, or a publisher opened a `takedown: <hive_id>` issue. |

The site is static. It has no server or metrics backend. The health signals are
the live `data/index.json`, the `pages` workflow runs, the
`pages: build or deploy failed` issue that a failed scheduled or `main` push run opens,
the `pages: an alert job failed` issue that a scheduled or `main` push run opens
when one of the jobs that open or close these alert issues fails itself,
the `benchmarks: records quarantined from the index` issue that a scheduled or
`main` push run opens when records failed schema validation and were excluded
from the index, the `benchmarks: no new fleet records in 24h` issue that the nightly run opens
when the hub has stopped publishing, the `benchmarks: a hive has not published
in 14d` issue that the nightly run opens when a single hive goes silent while
the fleet stays fresh, the `benchmarks: live site failed verification`
issue that the hourly `live-verify` run opens, the
`benchmarks: live-verify run failed` issue that a failed scheduled `live-verify`
run opens when the monitor itself breaks, the
`benchmarks: schema/pricing.json has drifted from hive pricing.go` issue that the
nightly run opens when `schema/pricing.json` no longer matches hive's price
table, and the `benchmarks: the model-id and harness ports have drifted from
hive` issue that the nightly run opens when the Python ports of hive's Go logic
in `scripts/` no longer match hive's own test tables, or the hive-owned data
contracts they hand-parse — the evidence-bundle fields, the launch-cost store
shape and the cost-ref spelling — no longer match hive's bundle schema and
store writer structs.

## Claims test

`scripts/test_runbook_pages_deploy_failed.py` (part of the scripts unit suite
that CI runs) pins this runbook's checkable claims — the alert issue titles,
which of them get repeat comments on an open issue and which stay silent, which
workflows close them, the schedules, the served-site age threshold, the script
paths — to `pages.yml`, `live-verify.yml` and the files they name. The runbook
has repeatedly stated behaviour the workflows no longer had, and each instance
was found by reading them side by side by hand. When you edit the runbook or
the workflows it describes, extend that test in the same PR.
