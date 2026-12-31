# Contributing

## Getting started

* Issues labelled [`good first issue`](https://github.com/hivecommons/benchmarks/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
  are scoped for a first PR; [`help wanted`](https://github.com/hivecommons/benchmarks/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22)
  issues are open to anyone.
* Have a result to publish? Open a [Submit a result](https://github.com/hivecommons/benchmarks/issues/new?template=submit-result.yml) issue.
  Want a new metric or task kind? Open a [Propose a metric](https://github.com/hivecommons/benchmarks/issues/new?template=propose-metric.yml) issue.
* Not sure where to start, or want to check an approach first? Ask in the
  [Hive Commons Discord](https://hivecommons.dev/discord) or bring it to the biweekly
  [Hive Commons community meeting](https://docs.hivecommons.dev/docs/community/meetings).

## Checks and conventions

* Sign off commits (DCO): `git commit -s`.
* Commit messages must not credit an AI tool: no `Co-authored-by:`, `Assisted-by:` or
  `Generated-by:` trailer naming one, and no footer line that only credits one ("Generated
  with <tool>" and the like). The `ai-credit` job (`No AI credit lines in commits`) fails a
  pull request whose own commits carry such a line, because a squash merge would copy it onto
  `main`, where it can no longer be removed; the check's log names the commit and prints the
  commands that remove the line, so remove it and keep your sign-off. `Co-authored-by:` lines
  for people and the hive's own agent footer are fine. The rules live in the shared reusable
  workflow pinned in [`.github/workflows/ai-credit-check.yml`](.github/workflows/ai-credit-check.yml).
* The hive can ask the [CI rerun request workflow](.github/workflows/ci-rerun-request.yml)
  to retry a completed, unsuccessful pull request run on the current head of an open PR.
  It reruns only failed jobs for failed or timed-out runs, and reruns the whole run if
  GitHub marked it cancelled or stale. The default limit is two reruns per run, so an
  automatic retry after a flaky check is expected. Maintainers can disable the workflow
  by setting the `HIVE_CI_RERUN_REQUEST` repository variable to `off`.
* Data PRs: add files under `data/<org>/<yyyy-mm>/`, run `scripts/build-index.sh`, confirm it
  passes, and tick the privacy checklist in the PR template. Records the build reports as
  quarantined (schema-invalid) are excluded from the index; on a PR the build fails instead
  (`FAIL_ON_QUARANTINE`), so fix them before pushing. Do **not** commit `data/index.json`;
  CI generates it.
* `scripts/build-index.sh` needs `jq` and `python3`, plus `jsonschema` for validation (`pip install --require-hashes -r requirements-ci.txt`, the pinned file CI uses).
  The pinned set needs Python 3.12 or newer (rpds-py's floor; CI runs it on 3.12 only, so use 3.12 to match CI).
* CI also runs three checks you can run locally before pushing:
  `python3 -m unittest discover -s scripts -p 'test_*.py'` (unit tests for the scripts; in CI the
  same suite runs as `python3 -m coverage run --rcfile=.coveragerc -m unittest discover -s scripts -p 'test_*.py'`
  with a 90% coverage floor over `scripts/`, see `.coveragerc`),
  `node --test site/*.test.js` (unit tests for the leaderboard statistics in `site/app.js`, plus a
  boot smoke test that drives the full page render in a stub DOM against an index built by
  `scripts/build-index.py`; in CI the same suite runs on Node 24 as
  `node --test --experimental-test-coverage --test-coverage-include=site/app.js --test-coverage-lines=90 site/*.test.js`
  with a 90% line-coverage floor over `site/app.js`; Node 18+ and python3, no other dependencies) and
  `scripts/check-no-temp-artifacts.sh` (fails if temp or scratch artifacts are committed).
* Previewing `site/` locally: the `schema/pricing.json` links on the page only resolve in the deployed layout, where `.github/workflows/pages.yml` copies `schema/` into `_site/schema/`. Served straight from `site/`, they 404; that is expected.
* `python3 scripts/check-freshness.py` (after `scripts/build-index.sh`) exits 1 when the newest
  real fleet record in `data/index.json` is more than 24 hours old (`--max-age-hours` to change),
  which means the hub has stopped publishing. With `--per-hive` it checks each hive's own newest
  record instead and exits 1 when a hive is silent — more than 14 days without a record and no
  recent hub check-in (`--max-silent-days` to change the 14 days). See
  [runbooks/pages-deploy-failed.md](runbooks/pages-deploy-failed.md). The hourly `live-verify`
  workflow runs the same script against the served `index.json` and opens an issue on failure.
* Repo names appear only for public repos (owners can opt out with `benchmarks.repo_consent: false`).
  Methodology: [METHODOLOGY.md](METHODOLOGY.md).
* Site PRs: keep `site/` dependency-free (no bundler, no framework). Run `node --test site/*.test.js`
  (CI also enforces a 90% line-coverage floor over `site/app.js`),
  then serve the repo root with any static server and open `site/index.html`.
* Schema PRs: change `schema/result.schema.json`, update `data/README.md` and the sample records,
  and explain the hive-side field it maps to (see `docs/INVENTORY.md`).
* If the `pages` workflow is red on `main` or the site stops updating, follow
  [runbooks/pages-deploy-failed.md](runbooks/pages-deploy-failed.md).
* Runbook PRs: the runbook's checkable claims (alert issue titles, repeat-comment
  behaviour, schedules, script paths) are pinned by
  `scripts/test_runbook_pages_deploy_failed.py` in the unit suite above. Changing
  `runbooks/pages-deploy-failed.md` or the `pages`/`live-verify` workflows it
  describes? Extend that test in the same PR, so the runbook cannot drift from
  the code (see [Claims test](runbooks/README.md#claims-test)).
* Be kind; CNCF Code of Conduct applies.
