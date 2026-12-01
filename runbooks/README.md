# Runbooks

Operational procedures for the benchmarks site at <https://hivecommons.dev/benchmarks/>.

| Runbook | Use when |
| --- | --- |
| [pages-deploy-failed.md](pages-deploy-failed.md) | The `pages` workflow is red on `main`, the site's "last updated" time is falling behind, or a bad deploy needs rolling back. |

The site is static. It has no server, alerting or metrics backend. The live
`data/index.json` and the `pages` workflow runs are the only health signals.
