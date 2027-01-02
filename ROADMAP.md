# Roadmap

Where this repository goes next. It sets no dates. It exists so a prospective
publisher can tell whether the schema is stable enough to build an exporter
against, and so a metric or feature proposal gets a quick answer. What is
measured and how is in [METHODOLOGY.md](METHODOLOGY.md); how to publish is in
[CONTRIBUTING.md](CONTRIBUTING.md).

## Now: operations

The site and the pipeline work; what is in flight is operations and CI hygiene.
Landed: the CI PyPI build dependencies are pinned (#193, #196), hives the hub
knows about that never published a record are surfaced (#199, #204), and the
pricing-drift alert runbook link (#198) landed in #203.

### Retire the manual backfill

`scripts/backfill-from-cluster.sh` (with its converter
`scripts/convert-evidence.py`) was the stopgap until the hub publisher
(hivecommons/hive#17716) shipped. It has shipped: the hub App
(`hivecommons-hive[bot]`) made its first `data/fleet/` commit on 2026-11-11,
and the only commits by anyone else since then are three: the manual import
and the cost commit of that same day, and one hand-removed duplicate record on
2026-11-23 — the last commit by anyone other than the hub App. So the answer to "how many hives
still depend on the backfill" is **zero** of the 29 hives that ever
published, and it is checkable by anyone:

    git log --format='%an' --since=<date> -- data/fleet | sort | uniq -c

Decision (#282, 2027-01-02): **retire it**, not keep it as a second operated
ingestion path.

- **Retirement condition:** 8 consecutive weeks with no commit to
  `data/fleet/` by anyone other than the hub App (the command above), and no
  open issue that needs a hive re-published from its cluster. The last commit
  by anyone other than the hub App was on 2026-11-23, so the 8 weeks count
  from there and the condition is met on 2027-01-18. The pull request that
  then deletes the script, its tests and the runbook sections that describe
  it is the last piece of work on it.
- **Until then:** changes to the script are limited to security and
  correctness fixes. Timeouts, new flags, new summary fields and the like are
  not taken; an issue asking for one is closed with a pointer here.
- **If a hive needs it again** (a spoke that cannot reach the hub), reopen
  this item with the hive's hash and restart the 8-week clock, rather than
  hardening the script in place.

## Next

### A non-Hive producer path

The only publishers so far are Hive spokes — at the time of decision, every
one of the 39,316 fleet records had `source.exporter = hive` (29 anonymous
hashes) and not one carried a billed cost figure — while the README invites
Project Bluefin and one-off contributors without saying what they must
implement.

Decision (#259, 2026-12-31): **pursue** — actively onboard one Project
Bluefin producer rather than wait for one to ask. The path below needs no new
code in this repository, a second producer is also the only door through
which `cost.basis = reported` (see Cost) can arrive, and the README's
co-maintainer invitation to Project Bluefin is only real if a Bluefin
producer participates. The path is the one the sample records already use:

1. Emit records conforming to
   [`schema/result.schema.json`](schema/result.schema.json). The minimum record
   is the schema's required set: `schema_version`, `id`, `published_at`,
   `source`, `agent.name` with `agent.harness`, `model.provider` with
   `model.name`, `sandbox_runtime`, `task.kind`, `outcome.pr_opened`. To reach
   the leaderboard on `task.kind = "issue-fix"`, also include
   `task.size.bucket` (`xs`–`xl`): the field is optional in the schema so
   bucketless records still validate and are stored, but
   [METHODOLOGY.md](METHODOLOGY.md) §1 excludes `issue-fix` records without a
   size bucket from the leaderboard. Mint a
   stable anonymous `source.hive_id` (the salted-hash scheme in
   GOVERNANCE.md §5, salted with your own producer id) so your months link,
   state your producer's version in `source.hive_version`, and name your
   exporter in `source.exporter`.
2. Validate before pushing:
   `python3 scripts/validate.py schema/result.schema.json <records.json>`
   (fail-closed), then `scripts/build-index.sh`.
3. Publish by PR to `data/<org>/<yyyy-mm>/` or through the
   [Submit a result](https://github.com/hivecommons/benchmarks/issues/new?template=submit-result.yml)
   issue.

Schema stability promise: within a `schema_version`, changes are additive
only. Anything breaking bumps `schema_version` under GOVERNANCE.md's 72 h lazy
consensus and must keep `scripts/build-index.sh` passing on existing data, and
old versions stay accepted (version `1` records still validate today). Build
your exporter against that.

Onboarding is owned and reviewable, not passive:

- **Owner: @clubanderson** (sole maintainer per GOVERNANCE.md; take it over
  in a PR if you are the producer being onboarded).
- **Standing agenda item:** onboarding a Project Bluefin producer is raised at
  each biweekly [Hive Commons community
  meeting](https://docs.hivecommons.dev/docs/community/meetings) until a
  second producer lands. The item closes when one real Bluefin record — not a
  `data/sample/` synthetic — passes the path above end-to-end. The documented
  minimum record was re-verified against `scripts/validate.py` (fail-closed)
  with a producer-minted salted `source.hive_id`, a producer version in
  `source.hive_version` and a named `source.exporter`; what remains is
  Bluefin's own data.
- **Review trigger:** this page sets no dates, so the review is
  event-relative — if two consecutive biweekly community meetings pass with
  no Bluefin producer engaged, fall back to the passive path: keep the door
  open, record that the site is Hive-only for now, and revisit when a
  publisher asks.

### Signing-key adoption

Signature verification of evidence bundles (#254, #255, #256) shipped with an
empty registry: at the time of #283, [`keys/`](keys/) held no hive key, none of
the 29 hashes under `data/fleet/` had registered one, and the only consumer of
the registry was the backfill stopgap (`scripts/backfill-from-cluster.sh`).
`scripts/build-index.py` now reads the registry too, but only to report each
hive's `key_registered` status; the backfill remains the only path that checks
signatures against it. The hub path that writes every hourly commit
authenticates the spoke by its heartbeat bearer and takes the spoke's own seal
and signature checks on trust; it never reads `keys/`.

Direction (#283): **drive adoption of what exists** before building more.

1. Each publishing hive's owner commits `keys/<hive_hash>.pub` by the PR
   process in [keys/README.md](keys/README.md). Keys are attested by the
   owner, never fetched by automation.
2. The site's "Contributing hives" table shows each hive's key status
   (`signing key`: registered / not registered, from the `key_registered`
   field `scripts/build-index.py` writes per hive), so a reader can see who has
   registered without reading a backfill run's log. A registered key says a key
   is on file; it does not mean the hub re-verified that hive's records.
3. `--require-keys` stays off by default in backfill runs until **every hive
   that published a record in the last 3 complete months has registered a
   key**; until then it would withhold every hive's records. Turning it on is a
   pull request that shows the condition holds.

Verifying registered keys on the primary path — a benchmarks-side re-check of
published months, or hub-side signature verification at ingest — is the
continuation once keys exist; it is not scheduled, and nothing in the hub path
changes until it is.

### Cost: `reported` stays, estimates stay labelled

`cost.basis = reported` (a billed figure the harness or gateway returned,
e.g. OpenRouter or LiteLLM) is already in the schema and is the intended end
state for cost per record; nothing on the hive side will synthesise one. It
arrives when a publisher whose gateway returns billed figures exports records
— the onboarding item above is how that publisher is sought, not waited for.
Until then every dollar on the site is a list-price estimate, each cost figure
keeps its attributed-vs-imputed coverage share, and the `fleet_model_median`
imputation covers unattributed PRs. The cost leaderboard becomes bill-based
only through this door, not by re-estimating.

### Volume gates on ranked cells

Cells below the minimum n (10 for rates, 30 for cost) stay *insufficient data*
until real fleet volume clears them; nothing backfills them. The rule for
promoting a stored-but-unranked task kind (e.g. `triage`, `docs`) to the
leaderboard is now written down in [METHODOLOGY.md](METHODOLOGY.md) §1,
"Promoting a stored kind to the leaderboard" (#258): defined work, at least 30
records from at least 3 hives in each of the last 3 complete months, and never
`unknown` or `other`. A kind gets ranked by a pull request that meets that
rule, not by asking.

## Not planned

So proposals get a quick answer:

- **A benchmark runner or new telemetry.** This repository publishes what
  hives already collect and stays zero-infra: JSON in git, a `jq`/`python3`
  index build, static Pages.
- **Experimental (randomised-assignment) model comparisons.** The data is
  observational; METHODOLOGY.md's caveats are permanent, not a gap to close.
- **Duration-based cost estimates.** `wall_clock_s` is PR open→merge, not
  agent runtime; no estimate will be derived from it.
- **Synthetic or replay records on the default leaderboard.** They stay behind
  the site's separate toggle ([METHODOLOGY.md](METHODOLOGY.md) §7).
- **De-anonymisation.** No logins, prompts, transcripts, finding text or
  private repo names, ever (GOVERNANCE.md); hive identity stays a salted hash.

## Changing this page

Update it in the pull request that finishes or reorders an item.
