# Runbooks

Operational procedures for the benchmarks site at <https://hivecommons.dev/benchmarks/>.

| Runbook | Use when |
| --- | --- |
| [pages-deploy-failed.md](pages-deploy-failed.md) | The `pages` workflow is red on `main`, the site's "last updated" time is falling behind, or a bad deploy needs rolling back. |

The site is static. It has no server or metrics backend. The health signals are
the live `data/index.json`, the `pages` workflow runs, and the
`pages: build or deploy failed` issue that a failed scheduled or `main` push run opens.
