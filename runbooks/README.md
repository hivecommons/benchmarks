# Runbooks

Operational procedures for the benchmarks site at <https://hivecommons.dev/benchmarks/>.

| Runbook | Use when |
| --- | --- |
| [pages-deploy-failed.md](pages-deploy-failed.md) | The `pages` workflow is red on `main`, the site's "last updated" time is falling behind, a `benchmarks: no new fleet records in 24h`, `benchmarks: a hive has not published in 14d`, `benchmarks: live site failed verification`, `benchmarks: live-verify run failed` or `benchmarks: schema/pricing.json has drifted from hive pricing.go` issue opened, or a bad deploy needs rolling back. |

The site is static. It has no server or metrics backend. The health signals are
the live `data/index.json`, the `pages` workflow runs, the
`pages: build or deploy failed` issue that a failed scheduled or `main` push run opens,
the `benchmarks: no new fleet records in 24h` issue that the nightly run opens
when the hub has stopped publishing, the `benchmarks: a hive has not published
in 14d` issue that the nightly run opens when a single hive goes silent while
the fleet stays fresh, the `benchmarks: live site failed verification`
issue that the hourly `live-verify` run opens, the
`benchmarks: live-verify run failed` issue that a failed scheduled `live-verify`
run opens when the monitor itself breaks, and the
`benchmarks: schema/pricing.json has drifted from hive pricing.go` issue that the
nightly run opens when `schema/pricing.json` no longer matches hive's price table.
