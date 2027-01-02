# Methodology (v1)

How records are selected, measured and published. These rules come from the maintainer decisions
on hivecommons/benchmarks#3. Where this file and the site disagree, this file wins; fix the site.
Cost estimation details are in the [README](README.md#methodology-estimated-cost).

## 1. Canonical task kinds and size

The leaderboard covers five task kinds:

| `task.kind` | Work |
|---|---|
| `issue-fix` | An agent opens a PR to resolve an issue. |
| `ci-repair` | An agent repairs a failing CI run. |
| `pr-review` | An agent reviews someone else's PR (role `reviewer`). |
| `dependency-update` | An agent bumps dependencies. |
| `security-fix` | An agent opens a PR that remediates a reported security finding (role `author`). |

* `task.size.bucket` (`xs`, `s`, `m`, `l`, `xl`) is **required for `issue-fix`** records and
  optional for the others, so that issue-fix comparisons can be stratified by size.
* Records of any other kind (`triage`, `release`, `docs`, `refactor`,
  `experiment`, `other`, `unknown`) are **stored but not shown on the leaderboard**.
* The schema still accepts the wider enum; a missing `size.bucket` on an `issue-fix` record keeps
  the record in the data set but excludes it from the leaderboard until it is supplied.

### Promoting a stored kind to the leaderboard

A stored kind is promoted, joining the ranked kinds in the table above, by a pull request that
shows it meets **all** of the following:

1. **Defined work.** The PR adds the kind's row to the table above, saying what work it covers
   and which agent role produces it. Where the kind does not open the PR it is measured on, the
   row also says which metrics apply (as the Known limitations do for `pr-review`). A kind with
   no definition cannot be ranked, so **`unknown` and `other` are never promotable**. They mean
   "not classified", not a kind of work.
2. **Volume.** In each of the **3 most recent complete calendar months**, the kind has at
   least **30 non-synthetic records** (the cost minimum n of §4, so a cell can clear every
   minimum) from at least **3 distinct hives** (`source.hive_id`), so no single hive's
   classifier defines the kind. The PR cites the per-month record and hive counts computed
   from `data/`.
3. **Same change everywhere.** The PR also updates `RANKED_KINDS` in `site/app.js` and the
   tests that pin it. It merges under the same 72 h lazy consensus as a schema change
   (GOVERNANCE.md), because it changes what the default leaderboard shows.

Notes:

* A kind is never demoted for low volume. The minimum n of §4 already shows *insufficient data*
  for thin cells, so the volume rule gates promotion only (`dependency-update`, ranked from v1,
  would not clear it today).
* `unknown` records are an exporter classification gap. Their share varies by hive and by hive
  version, so reducing it is exporter work, not a ranking rule. Nothing in this repository
  relabels records: a record counts under the kind its exporter wrote, and a newer exporter's
  better classification counts from its first export onward. The site shows how many records in
  the current selection are stored but not ranked.

## 2. Metrics

**Primary**

| Metric | Definition |
|---|---|
| Merge rate | records with `outcome.pr_merged` ÷ records with `outcome.pr_opened`. |
| CI green first try | `ci_green_first_try` true ÷ records where CI was captured (nulls excluded). |
| Cost per merged PR | Σ `cost.usd_est` over merged PRs with a cost ÷ merged PRs with a cost. Estimate, never a bill. |
| 14-day revert rate | merged PRs reverted within 14 days ÷ merged PRs with revert data captured (nulls excluded). |

**Secondary**

| Metric | Definition |
|---|---|
| Median time to merge | Median PR open to merge, read from a 12-bucket log-scale histogram, so a bucket midpoint. |
| Human interventions per record | Σ human interventions ÷ records. |
| Retries | Σ retries ÷ records. |

The 14-day revert rate covers only merges whose 14-day window has closed: a PR merged less than 14
days before the index build is left out of both numerator and denominator. A record that says
`reverted_within_14d: false` also counts only when it was published at least 14 days after
`merged_at`, because the exporter writes `false` for "no revert linked yet" and an earlier export
cannot have observed the window; a recorded revert (`true`) counts whenever it was observed.

Rates carry a 95% Wilson score interval and their n.

## 3. Denominators and coverage

* Records without a cost (`cost.basis = unknown`) are excluded from **both** the numerator and the
  denominator of cost per merged PR.
* Cost per merged PR is always displayed with its **coverage**: records with cost ÷ all records in
  the group, so a cheap-looking cell built from a few costed records is visible as such.
* The same rule holds for any metric with nulls: the denominator is the records where the value
  was captured, and n is shown.
* The site's stored-but-not-ranked count attributes `issue-fix` records excluded for a missing
  `task.size.bucket` separately from non-canonical task kinds, so excluded `issue-fix` coverage is
  visible alongside the leaderboard.

## 4. Minimum sample sizes

| Metric | Minimum n | Counted as |
|---|---|---|
| Rate metrics (merge, CI first try, revert) | 10 | denominator of that rate |
| Cost per merged PR | 30 | merged PRs with a cost estimate |

Below the minimum the cell shows **insufficient data**. The rate rule is the same as hive's
outcomebench benchmark.

## 5. Consent for repository names

`task.repo` is published only for **public** repositories: activity on a public repository is
already public. The exporter sets `task.repo_consent: true` for repositories GitHub reports as
public. **Private repositories never appear.** An owner can opt out of being named with
`benchmarks.repo_consent: false`, which anonymises even public repositories. The schema rejects
`task.repo` unless `repo_consent` is true. Everything else is anonymised. Withdrawal is also
possible through the `takedown:` issue process in GOVERNANCE.md.

## 6. Hive identity

A hive is identified by a **stable salted hash** of its id, so trends across months work. The hash
is never reversible from public data. A hive may ask for its salt to be **rotated**; after
rotation its later records appear under a new hash and are not linked to earlier ones.

## 7. Synthetic and replay results

Results that are synthetic or replayed (not from a live hive's real work) are accepted **only with
an explicit `synthetic: true`**. They are never mixed into the default leaderboard and are shown
in a separate view (the site's "Include synthetic" toggle excludes them by default).

## Known limitations

Cross-model differences are observational, not experimental.

* **Task assignment is not random.** Bigger models tend to get harder issues, so raw comparisons
  favour or penalise them for reasons unrelated to model quality. Use size bucket and task kind
  filters.
* **Review agents never open PRs.** `pr-review` records have no merge rate in the author sense and
  must not be ranked against authoring agents.
* **Hives run at different ACMM levels** with different policies, review gates and CI. Filter by
  ACMM level before comparing.
* Costs are list-price estimates (see README); `wall_clock_s` is PR open to merge, not agent runtime.
* Small groups are noisy even above the minimum n; read the interval.
* **Provenance is checked as far as the seal hash, and the signature when the hive's key is
  registered.** `scripts/convert-evidence.py` drops a bundle whose content does not match its
  `hash` (#254), which catches an accidental or careless edit. Anyone who edits a bundle can
  recompute the hash, though, so a matching hash does not prove which hive wrote it. When the
  hive's Ed25519 public key is committed to the [`keys/`](keys/) registry (added by its owner,
  see keys/README.md), `scripts/backfill-from-cluster.sh` passes it to the converter and a
  bundle that is not signed under it is dropped too, so those records are signature-verified
  end to end. That signature check runs only in that backfill script; records the hub commits
  hourly are authenticated by the spoke's heartbeat bearer and rely on the spoke's own seal
  and signature checks rather than `keys/` (see keys/README.md). Hives whose key is not
  registered yet publish hash-checked only; each run's summary says which hives those are
  (`key=missing`), and `--require-keys` withholds their records instead of publishing them
  unverified.
