import contextlib
import importlib.util
import io
import json
import os
import tempfile
import types
import unittest

from jsonschema import Draft202012Validator, FormatChecker

_spec = importlib.util.spec_from_file_location(
    "convert_evidence", os.path.join(os.path.dirname(__file__), "convert-evidence.py"))
ce = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ce)


def result_validator():
    """The schema CI enforces on data/**, so tests can assert an emitted
    record passes it, not just the shapes the converter meant to produce."""
    schema_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "schema", "result.schema.json")
    with open(schema_path) as f:
        return Draft202012Validator(json.load(f), format_checker=FormatChecker())


def bundle(**kw):
    b = {
        "repo": "acme/widgets",
        "number": 7,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
        "head_sha": "aaa",
        "author": {"kind": "agent", "agent": "ci-fixer", "model": "claude-sonnet-5-5", "backend": "claude",
                   "login": "secret-login"},
        "ci": {"status": "success"},
        "merge": {"opened_at": "2026-01-01T00:00:00Z", "at": "2026-01-01T01:00:00Z", "method": "squash"},
        "verdicts": [],
    }
    b.update(kw)
    return b


class HelpersTest(unittest.TestCase):
    def test_hive_hash_stable_and_domain_separated(self):
        self.assertEqual(ce.hive_hash("x"), ce.hive_hash("x"))
        self.assertEqual(len(ce.hive_hash("x")), 16)
        self.assertNotEqual(ce.hive_hash("x"), ce.hive_hash("y"))

    def test_parse_time(self):
        self.assertIsNone(ce.parse_time(""))
        self.assertIsNone(ce.parse_time(None))
        self.assertIsNone(ce.parse_time(ce.ZERO_TIME))
        self.assertIsNone(ce.parse_time("not a time"))
        self.assertEqual(ce.iso(ce.parse_time("2026-01-02T03:04:05Z")), "2026-01-02T03:04:05Z")
        self.assertIsNone(ce.iso(None))

    def test_provider_of(self):
        # provider_of delegates to modelid.resolve (#189): a gateway prefix
        # (openai-codex/, a CLI/routing layer) folds to the family's vendor,
        # matching the vendor dim the index derives from the same table.
        self.assertEqual(ce.provider_of("openai-codex/gpt-6"), "openai")
        self.assertEqual(ce.provider_of("claude-opus-4-6"), "anthropic")
        self.assertEqual(ce.provider_of("GPT-5"), "openai")
        self.assertEqual(ce.provider_of("mystery"), "unknown")
        self.assertEqual(ce.provider_of(None), "unknown")

    def test_harness_and_kind(self):
        self.assertEqual(ce.harness_of("Claude"), "claude")
        self.assertEqual(ce.harness_of("nope"), "other")
        self.assertEqual(ce.harness_of(None), "other")
        self.assertEqual(ce.kind_of("docs-agent"), "docs")
        self.assertEqual(ce.kind_of("renovate-bot"), "dependency-update")
        self.assertEqual(ce.kind_of("zzz"), "unknown")
        self.assertEqual(ce.kind_of(None), "unknown")

    def test_worst_verdict(self):
        vs = [{"verdict": "approve"}, {"verdict": "changes_requested"}, {"verdict": "comment"}]
        self.assertEqual(ce.worst_verdict(vs), "changes_requested")
        self.assertEqual(ce.worst_verdict([{"verdict": "bogus"}]), "none")
        self.assertEqual(ce.worst_verdict([]), "none")

    def test_cost_refs(self):
        latest = {"issue_closures": [{"issue": 3}, {"issue": 4, "repo": "o/other"}, {"issue": "x"}]}
        author, reviewer = ce.cost_refs("acme/widgets", 7, latest)
        self.assertIn(("widgets#7", "issue"), author)
        self.assertIn(("widgets#3", "issue"), author)
        self.assertIn(("o/other#4", "issue"), author)
        self.assertEqual(reviewer[0], ("acme/widgets#7", "pr"))
        self.assertTrue(all(k == "pr" for _, k in reviewer))


class LoadBundlesTest(unittest.TestCase):
    def test_groups_and_counts_bad(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "acme", "widgets", "7")
            os.makedirs(p)
            for name, content in (("a.json", json.dumps(bundle())), ("b.json", json.dumps(bundle(head_sha="bbb"))),
                                  ("c.json", "{not json"), ("d.json", json.dumps({"repo": "acme/widgets"}))):
                with open(os.path.join(p, name), "w") as f:
                    f.write(content)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                groups, bad = ce.load_bundles(d)
            self.assertEqual(bad, 2)
            lines = sorted(err.getvalue().splitlines())
            self.assertEqual(lines, [os.path.join(p, "c.json") + ": invalid JSON",
                                     os.path.join(p, "d.json") + ": missing repo or number"])
            self.assertEqual(len(groups[("acme/widgets", 7)]), 2)


class SealTest(unittest.TestCase):
    """Bundles are checked against their seal before conversion (#254)."""
    TESTDATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata")
    TEST_PUB = "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8"

    def golden(self, name):
        with open(os.path.join(self.TESTDATA, f"evidence-sealed-{name}.json"), encoding="utf-8") as f:
            return f.read()

    def convert(self, files, key=None):
        """Run convert over raw bundle texts {name: text} for PR o/r#7."""
        with tempfile.TemporaryDirectory() as d:
            ev, out = os.path.join(d, "ev"), os.path.join(d, "out")
            p = os.path.join(ev, "o", "r", "7")
            os.makedirs(p)
            for name, text in files.items():
                with open(os.path.join(p, name), "w", encoding="utf-8") as f:
                    f.write(text)
            verify_key = None
            if key is not None:
                verify_key = os.path.join(d, "pub")
                with open(verify_key, "w") as f:
                    f.write(key)
            args = types.SimpleNamespace(evidence=ev, hive_id="hive-1", hive_version=None, cluster=None,
                                         public_repos=None, out=out, since=None, sandbox_runtime="none",
                                         exporter="t", launch_cost=None, verify_key=verify_key)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = ce.convert(args)
            recs = []
            for name in sorted(os.listdir(out)) if os.path.isdir(out) else []:
                with open(os.path.join(out, name)) as f:
                    recs += json.load(f)
            return rc, recs, err.getvalue()

    def test_intact_bundles_convert_and_are_counted(self):
        rc, recs, err = self.convert({"a.json": self.golden("signed"), "b.json": json.dumps(bundle(repo="o/r"))})
        self.assertEqual(rc, 0)
        self.assertEqual({r["agent"]["role"] for r in recs}, {"author", "reviewer"})
        self.assertIn("bundles_bad=0 ", err)
        self.assertIn(" seal=1/1/0 ", err)

    def test_edited_bundle_is_dropped_not_published(self):
        tampered = self.golden("signed").replace('"model": "claude-opus-4-6"', '"model": "claude-fake-9"')
        rc, recs, err = self.convert({"a.json": tampered})
        self.assertEqual(rc, 0)
        self.assertEqual(recs, [])
        self.assertIn("a.json: hash mismatch: bundle content changed after sealing", err)
        self.assertIn("bundles_bad=1 ", err)

    def test_verify_key_keeps_only_bundles_signed_under_it(self):
        rc, recs, err = self.convert({"a.json": self.golden("signed"), "b.json": self.golden("unsigned"),
                                      "c.json": json.dumps(bundle(repo="o/r"))}, key=self.TEST_PUB)
        self.assertEqual(rc, 0)
        self.assertTrue(recs)
        self.assertIn("b.json: not signed, but a verify key was given", err)
        self.assertIn("c.json: not sealed, but a verify key was given", err)
        self.assertIn("bundles_bad=2 ", err)
        self.assertIn(" seal=0/0/1 ", err)

    def test_wrong_verify_key_drops_everything(self):
        other = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
        rc, recs, err = self.convert({"a.json": self.golden("signed")}, key=other)
        self.assertEqual(rc, 0)
        self.assertEqual(recs, [])
        self.assertIn("a.json: signature does not verify under the given key", err)

    def test_unreadable_verify_key_fails_the_run(self):
        rc, recs, err = self.convert({"a.json": self.golden("signed")}, key="nope")
        self.assertEqual(rc, 1)
        self.assertEqual(recs, [])
        self.assertIn("ERROR hive-1: --verify-key:", err)

    def test_non_object_bundle_is_dropped(self):
        rc, recs, err = self.convert({"a.json": "[1, 2]"})
        self.assertEqual(recs, [])
        self.assertIn("a.json: missing repo or number", err)


HIVE = {"hash": "h", "version": "1", "exporter": "t", "cluster": None}

# Fixtures whose union carries every path BUNDLE_FIELDS declares (#275):
# one merged bundle (merge event + quality block), one merged through the
# backfill outcome, one closed through outcome and backfill — the mutually
# exclusive bundle states, so each field is exercised in the state that
# reads it.
FULL_MERGED = bundle(
    policy={"acmm_level": 5},
    human_actions=[{"actor": "a", "kind": "label"}, {"actor": "b", "kind": "comment"}],
    reverted_by=["pr-1"],
    followed_up_by=["pr-2"],
    issue_reopens=[{"issue": 9}],
    issue_closures=[{"issue": 3, "repo": "acme/widgets"}],
    sentinel=[{"rule": "r"}, {"rule": "r"}, {"rule": "r"}],
    merge={"opened_at": "2026-01-01T00:00:00Z", "at": "2026-01-01T02:00:00Z", "method": "rebase"},
    verdicts=[{"verdict": "approve", "confidence": 0.5, "model": "gpt-6", "backend": "codex"}],
)
FULL_OUTCOME_MERGED = bundle(merge=None, outcome={"state": "merged", "merged_at": "2026-01-01T03:00:00Z"})
FULL_BACKFILL_CLOSED = bundle(merge=None, outcome={"state": "closed", "closed_at": "2026-01-01T04:00:00Z"},
                              backfill={"state": "closed", "closed_at": "2026-01-01T05:00:00Z"})


def bundle_paths(b):
    """Dotted paths a fixture bundle carries, in BUNDLE_FIELDS' terms (list
    items flatten to "verdicts[].model"), so the fixtures cannot drift from
    the declared field list check-hive-ports-drift.py pins to hive's schema."""
    out = set()

    def walk(v, path):
        if isinstance(v, dict):
            for k, val in v.items():
                p = "%s.%s" % (path, k) if path else k
                out.add(p)
                walk(val, p)
        elif isinstance(v, list) and v:
            for item in v:
                walk(item, path + "[]")

    walk(b, "")
    return out


class PrRecordBaseTest(unittest.TestCase):
    def base(self, bundles, public=()):
        return ce.pr_record_base("acme/widgets", 7, bundles, HIVE, set(public), "now")

    def test_merged_outcome_and_retries(self):
        _, out, quality, task, source, month = self.base(
            [bundle(), bundle(head_sha="bbb", updated_at="2026-01-03T00:00:00Z", ci={"status": "failure"})])
        self.assertTrue(out["pr_merged"])
        self.assertEqual(out["merge_method"], "squash")
        self.assertEqual(out["retries"], 1)
        self.assertEqual(out["wall_clock_s"], 3600)
        self.assertEqual(out["ci_status_at_merge"], "failure")
        self.assertIs(out["ci_green_first_try"], True)
        self.assertEqual(month, "2026-01")
        self.assertFalse(quality["reverted_within_14d"])

    def test_closed_unmerged(self):
        b = bundle(merge=None, outcome={"state": "closed", "closed_at": "2026-01-01T02:00:00Z"})
        _, out, quality, _, _, _ = self.base([b])
        self.assertFalse(out["pr_merged"])
        self.assertTrue(out["pr_closed_unmerged"])
        self.assertNotIn("merge_method", out)
        self.assertEqual(out["wall_clock_s"], 7200)
        self.assertEqual(quality, {})

    def test_privacy_repo_only_when_public(self):
        _, _, _, task, source, _ = self.base([bundle()])
        self.assertNotIn("repo", task)
        self.assertNotIn("org", source)
        self.assertEqual(task["repo_visibility"], "private")
        _, _, _, task, source, _ = self.base([bundle()], public=["acme/widgets"])
        self.assertEqual(task["repo"], "acme/widgets")
        self.assertEqual(source["org"], "acme")
        self.assertTrue(task["repo_consent"])

    def test_confidence_clamped_and_models_sorted(self):
        vs = [{"verdict": "approve", "confidence": 1.7, "model": "b"},
              {"verdict": "comment", "confidence": 2.0, "model": "a"}]
        _, out, _, _, _, _ = self.base([bundle(verdicts=vs)])
        self.assertEqual(out["review_confidence"], 1.0)
        self.assertEqual(out["reviewer_models"], ["a", "b"])
        self.assertEqual(out["review_verdict"], "comment")

    def test_acmm_level_range(self):
        _, _, q, t, _, _ = self.base([bundle(policy={"acmm_level": 4})])
        self.assertEqual(q["acmm_level"], 4)
        self.assertEqual(t["acmm_level"], 4)
        _, _, q, t, _, _ = self.base([bundle(policy={"acmm_level": 9})])
        self.assertNotIn("acmm_level", q)
        self.assertNotIn("acmm_level", t)

    def test_sentinel_findings_counted(self):
        # The bundle() fixture never sets `sentinel`, so the production line
        # that emits quality.sentinel_findings (7,404 records under data/fleet/
        # carry it) had no reaching test. The value must be the element count
        # of the sentinel list; an empty list is falsy and emits nothing.
        _, _, quality, _, _, _ = self.base([bundle(sentinel=[{"finding": "a"}, {"finding": "b"}])])
        self.assertEqual(quality["sentinel_findings"], 2)
        _, _, quality, _, _, _ = self.base([bundle(sentinel=[])])
        self.assertNotIn("sentinel_findings", quality)

    def test_verdicts_without_numeric_confidence_or_model_omit_optionals(self):
        # Verdicts are present but none carries a numeric confidence or names
        # a model: review_confidence and reviewer_models must be omitted, not
        # computed from nothing.
        vs = [{"verdict": "comment"}, {"verdict": "approve", "confidence": "high"}]
        _, out, _, _, _, _ = self.base([bundle(verdicts=vs)])
        self.assertEqual(out["review_verdict"], "comment")
        self.assertNotIn("review_confidence", out)
        self.assertNotIn("reviewer_models", out)

    def test_no_times_omits_derived_fields(self):
        # No merge/outcome/backfill block and no parseable created_at: the
        # derived times are omitted rather than crashing on round(None).
        # Unit-level counterpart of #251's end-to-end
        # test_bundle_without_times_omits_optional_fields_and_validates,
        # pinning pr_record_base directly without the converter around it.
        _, out, _, _, _, _ = self.base([bundle(merge=None, created_at=None)])
        self.assertNotIn("wall_clock_s", out)
        self.assertNotIn("opened_at", out)
        self.assertNotIn("merged_at", out)


class BundleFieldsTest(unittest.TestCase):
    """BUNDLE_FIELDS is the hand-kept copy of the bundle field-name contract
    (#275). These tests tie the list to fixtures whose values the assertions
    here and in PrRecordBaseTest/ConvertTest prove the converter reads;
    check-hive-ports-drift.py resolves every path against hive's own bundle
    schema, so a field renamed in hive fails the nightly check instead of
    silently skewing records."""

    def base(self, b):
        return ce.pr_record_base("acme/widgets", 7, [b], HIVE, set(), "now")

    def test_fixtures_cover_exactly_the_declared_fields(self):
        covered = set()
        for b in (FULL_MERGED, FULL_OUTCOME_MERGED, FULL_BACKFILL_CLOSED):
            covered |= bundle_paths(b)
        # Every declared path is exercised by a fixture...
        self.assertLessEqual(set(ce.BUNDLE_FIELDS), covered)
        # ...and the fixtures carry nothing undeclared beyond the fields the
        # converter must ignore (login is kept in the base fixture to prove
        # no leaks; the list payloads are presence-only).
        self.assertEqual(covered - set(ce.BUNDLE_FIELDS),
                         {"author.login", "human_actions[].actor", "human_actions[].kind",
                          "issue_reopens[].issue", "sentinel[].rule"})

    def test_merged_bundle_reads_every_quality_field(self):
        _, out, quality, task, _, month = self.base(FULL_MERGED)
        self.assertEqual(out["merge_method"], "rebase")
        self.assertEqual(out["human_interventions"], 2)
        self.assertEqual(out["review_confidence"], 0.5)
        self.assertTrue(quality["reverted_within_14d"])
        self.assertTrue(quality["followed_up_within_14d"])
        self.assertTrue(quality["issue_reopened"])
        self.assertEqual(quality["sentinel_findings"], 3)
        self.assertEqual(quality["acmm_level"], 5)
        self.assertEqual(task["acmm_level"], 5)
        self.assertEqual(month, "2026-01")

    def test_outcome_merged_bundle_reads_the_backfilled_merge(self):
        # No merge event: merged comes from outcome.state, merged_at from
        # outcome.merged_at, and the method is recorded as unrecorded.
        _, out, _, _, _, _ = self.base(FULL_OUTCOME_MERGED)
        self.assertTrue(out["pr_merged"])
        self.assertEqual(out["merged_at"], "2026-01-01T03:00:00Z")
        self.assertEqual(out["merge_method"], "unrecorded")
        self.assertEqual(out["wall_clock_s"], 3 * 3600)

    def test_backfill_closed_bundle_reads_the_backfilled_close(self):
        # Closed through both outcome and backfill: outcome.closed_at wins,
        # and backfill.state alone would close it too.
        _, out, _, _, _, _ = self.base(FULL_BACKFILL_CLOSED)
        self.assertFalse(out["pr_merged"])
        self.assertTrue(out["pr_closed_unmerged"])
        self.assertEqual(out["wall_clock_s"], 4 * 3600)
        _, out, _, _, _, _ = self.base(bundle(merge=None, outcome=None,
                                              backfill={"state": "closed", "closed_at": "2026-01-01T05:00:00Z"}))
        self.assertTrue(out["pr_closed_unmerged"])
        self.assertEqual(out["wall_clock_s"], 5 * 3600)


class ConvertTest(unittest.TestCase):
    def run_convert(self, bundles, **over):
        with tempfile.TemporaryDirectory() as d:
            ev, out = os.path.join(d, "ev"), os.path.join(d, "out")
            for i, b in enumerate(bundles):
                p = os.path.join(ev, *b["repo"].split("/"), str(b["number"]))
                os.makedirs(p, exist_ok=True)
                with open(os.path.join(p, f"{i}.json"), "w") as f:
                    json.dump(b, f)
            args = types.SimpleNamespace(evidence=ev, hive_id="hive-1", hive_version=None, cluster=None,
                                         public_repos=None, out=out, since=None, sandbox_runtime="none",
                                         exporter="t", launch_cost=None, verify_key=None)
            for k, v in over.items():
                setattr(args, k, v)
            rc = ce.convert(args)
            recs = []
            for name in sorted(os.listdir(out)) if os.path.isdir(out) else []:
                with open(os.path.join(out, name)) as f:
                    recs += json.load(f)
            return rc, recs

    def test_unloadable_launch_cost_warns(self):
        with tempfile.TemporaryDirectory() as d:
            bad = os.path.join(d, "launch-cost.json")
            with open(bad, "w") as f:
                f.write("{not json")
            for path, state in ((bad, "unloadable"), (os.path.join(d, "absent.json"), "unloadable"), (None, "none")):
                with self.subTest(path=path):
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        rc, recs = self.run_convert([bundle()], launch_cost=path)
                    self.assertEqual(rc, 0)
                    self.assertEqual(recs[0]["cost"]["basis"], "unknown")
                    self.assertIn(f"launch_cost={state}", err.getvalue())
                    if path:
                        self.assertIn("WARN hive-1: --launch-cost", err.getvalue())
                    else:
                        self.assertNotIn("WARN", err.getvalue())

    def test_loaded_launch_cost_reported(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "launch-cost.json")
            with open(p, "w") as f:
                json.dump({"daily_rollup": [{"by_ref": [{"ref": "widgets#7", "kind": "issue", "share_usd": 2.0,
                                                          "launches": 1}]}]}, f)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc, recs = self.run_convert([bundle()], launch_cost=p)
            self.assertEqual(recs[0]["cost"]["basis"], "tokens_x_pricing")
            self.assertIn("launch_cost=loaded", err.getvalue())
            self.assertNotIn("WARN", err.getvalue())

    def test_author_and_reviewer_records_without_leaks(self):
        vs = [{"verdict": "approve", "model": "gpt-6", "backend": "codex", "confidence": 0.9}]
        rc, recs = self.run_convert([bundle(verdicts=vs)])
        self.assertEqual(rc, 0)
        self.assertEqual({r["agent"]["role"] for r in recs}, {"author", "reviewer"})
        self.assertEqual(len({r["id"] for r in recs}), 2)
        blob = json.dumps(recs)
        self.assertNotIn("secret-login", blob)
        self.assertNotIn("widgets", blob)
        self.assertEqual(recs[0]["source"]["hive_version"], "unknown")
        self.assertEqual(recs[0]["cost"]["basis"], "unknown")

    def test_human_author_without_verdicts_yields_nothing(self):
        rc, recs = self.run_convert([bundle(author={"kind": "human", "login": "x"})])
        self.assertEqual(rc, 0)
        self.assertEqual(recs, [])

    def test_agent_pr_without_model_is_counted_and_warned(self):
        # #247: the schema requires model.name, so an agent author without
        # author.model cannot yield a record — but the skip must be counted
        # (skipped_no_model=A+R) and named in a WARN, so it never reads as
        # nothing to publish.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, recs = self.run_convert([bundle(author={"kind": "agent", "agent": "ci-fixer",
                                                       "backend": "claude"})])
        self.assertEqual(rc, 0)
        self.assertEqual(recs, [])
        self.assertIn("skipped_no_model=1+0", err.getvalue())
        self.assertIn("acme/widgets#7: agent PR without author.model, no author record written",
                      err.getvalue())
        # repo#number only, never bundle contents (#221)
        self.assertNotIn("ci-fixer", err.getvalue())

    def test_model_less_verdicts_are_counted_and_warned(self):
        b = bundle(author={"kind": "human", "login": "x"},
                   verdicts=[{"verdict": "approve", "backend": "codex"}])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, recs = self.run_convert([b])
        self.assertEqual(rc, 0)
        self.assertEqual(recs, [])
        self.assertIn("skipped_no_model=0+1", err.getvalue())
        self.assertIn("acme/widgets#7: review verdicts without any model, no reviewer record written",
                      err.getvalue())

    def test_partial_model_verdicts_still_write_reviewer_record(self):
        # Some verdicts carry a model: a reviewer record exists, so the
        # model-less verdicts are not a drop and must not warn.
        vs = [{"verdict": "approve"}, {"verdict": "comment", "model": "gpt-6", "backend": "codex"}]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, recs = self.run_convert([bundle(author={"kind": "human", "login": "x"}, verdicts=vs)])
        self.assertEqual(rc, 0)
        self.assertEqual([r["agent"]["role"] for r in recs], ["reviewer"])
        self.assertIn("skipped_no_model=0+0", err.getvalue())
        self.assertNotIn("WARN", err.getvalue())

    def test_clean_run_reports_zero_skips_and_no_warn(self):
        vs = [{"verdict": "approve", "model": "gpt-6", "backend": "codex"}]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, recs = self.run_convert([bundle(verdicts=vs)])
        self.assertEqual(rc, 0)
        self.assertEqual(len(recs), 2)
        self.assertIn("skipped_no_model=0+0", err.getvalue())
        self.assertNotIn("WARN", err.getvalue())

    def test_since_skips_old(self):
        _, recs = self.run_convert([bundle()], since="2026-02-01")
        self.assertEqual(recs, [])

    def test_since_run_keeps_older_records_in_month_file(self):
        with tempfile.TemporaryDirectory() as d:
            ev, out = os.path.join(d, "ev"), os.path.join(d, "out")

            def write(b):
                p = os.path.join(ev, *b["repo"].split("/"), str(b["number"]))
                os.makedirs(p, exist_ok=True)
                with open(os.path.join(p, "a.json"), "w") as f:
                    json.dump(b, f)

            def run(since):
                ce.convert(types.SimpleNamespace(
                    evidence=ev, hive_id="hive-1", hive_version=None, cluster=None, public_repos=None,
                    out=out, since=since, sandbox_runtime="none", exporter="t", launch_cost=None, verify_key=None))
                with open(os.path.join(out, "2026-01.json")) as f:
                    return {r["id"]: r for r in json.load(f)}

            write(bundle())
            write(bundle(number=8, updated_at="2026-01-20T00:00:00Z"))
            full = run(None)
            self.assertEqual(len(full), 2)
            write(bundle(number=8, updated_at="2026-01-20T00:00:00Z", ci={"status": "failure"}))
            partial = run("2026-01-10")
            self.assertEqual(set(partial), set(full))
            statuses = sorted(r["outcome"]["ci_status_at_merge"] for r in partial.values())
            self.assertEqual(statuses, ["failure", "success"])

    def _convert_in(self, d):
        ev, out = os.path.join(d, "ev"), os.path.join(d, "out")
        b = bundle()
        p = os.path.join(ev, *b["repo"].split("/"), str(b["number"]))
        os.makedirs(p, exist_ok=True)
        with open(os.path.join(p, "a.json"), "w") as f:
            json.dump(b, f)
        args = types.SimpleNamespace(
            evidence=ev, hive_id="hive-1", hive_version=None, cluster=None, public_repos=None,
            out=out, since=None, sandbox_runtime="none", exporter="t", launch_cost=None, verify_key=None)
        return args, os.path.join(out, "2026-01.json")

    def test_corrupt_month_file_fails_naming_the_file_and_is_left_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            args, path = self._convert_in(d)
            ce.convert(args)
            with open(path) as f:
                good = f.read()
            with open(path, "w") as f:
                f.write(good[: len(good) // 2])
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = ce.convert(args)
            self.assertEqual(rc, 1)
            self.assertIn(path, err.getvalue())
            with open(path) as f:
                self.assertEqual(f.read(), good[: len(good) // 2])

    def test_interrupted_write_keeps_existing_month_file(self):
        with tempfile.TemporaryDirectory() as d:
            args, path = self._convert_in(d)
            ce.convert(args)
            with open(path) as f:
                good = f.read()

            def boom(obj, fp, **kw):
                fp.write("[{")
                raise OSError("disk full")

            orig = ce.json.dump
            ce.json.dump = boom
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(OSError):
                        ce.convert(args)
            finally:
                ce.json.dump = orig
            with open(path) as f:
                self.assertEqual(f.read(), good)
            self.assertEqual(os.listdir(os.path.dirname(path)), ["2026-01.json"])

    def test_ids_deterministic_across_runs(self):
        _, a = self.run_convert([bundle()])
        _, b = self.run_convert([bundle()])
        self.assertEqual([r["id"] for r in a], [r["id"] for r in b])

    def test_sentinel_findings_counted_end_to_end(self):
        # End-to-end counterpart of #251's unit-level
        # PrRecordBaseTest.test_sentinel_findings_counted (#246): a bundle
        # carrying sentinel findings must publish the element count through
        # the full conversion run, not only from pr_record_base.
        rc, recs = self.run_convert([bundle(sentinel=[{"rule": "x"}, {"rule": "y"}])])
        self.assertEqual(rc, 0)
        self.assertEqual([r["quality"]["sentinel_findings"] for r in recs], [2])

    def test_output_validates_against_result_schema(self):
        # The converter's records must pass the same schema CI enforces on
        # data/**, for both private repos (no source.org) and repos listed in
        # --public-repos (source.org published, so repo_consent must be true).
        validator = result_validator()
        vs = [{"verdict": "approve", "model": "gpt-6", "backend": "codex", "confidence": 0.9}]
        with tempfile.TemporaryDirectory() as d:
            public = os.path.join(d, "public-repos.txt")
            with open(public, "w") as f:
                f.write("acme/widgets\n")
            for label, over in (("private", {}), ("public", {"public_repos": public})):
                with self.subTest(repo=label):
                    rc, recs = self.run_convert([bundle(verdicts=vs)], **over)
                    self.assertEqual(rc, 0)
                    self.assertEqual(len(recs), 2)
                    for rec in recs:
                        self.assertEqual(rec["schema_version"], "2")
                        self.assertEqual("org" in rec["source"], label == "public")
                        errors = [f"{'/'.join(map(str, e.path))}: {e.message}" for e in validator.iter_errors(rec)]
                        self.assertEqual(errors, [])

    def test_verdicts_without_model_write_no_reviewer_record(self):
        # A reviewer record needs a verdict naming a model; verdicts without
        # one must publish the author record alone, not a reviewer record
        # built from a missing model.
        rc, recs = self.run_convert([bundle(verdicts=[{"verdict": "approve"}])])
        self.assertEqual(rc, 0)
        self.assertEqual([r["agent"]["role"] for r in recs], ["author"])

    def test_bundle_without_times_omits_optional_fields_and_validates(self):
        # No merge/outcome/backfill timestamps and no created_at: the record
        # must publish without wall_clock_s/opened_at/merged_at rather than
        # crash on round(None), and still pass the real schema.
        validator = result_validator()
        b = bundle(merge=None, outcome={"state": "closed"}, created_at=None, updated_at=None)
        rc, recs = self.run_convert([b])
        self.assertEqual(rc, 0)
        self.assertEqual(len(recs), 1)
        outcome = recs[0]["outcome"]
        self.assertTrue(outcome["pr_closed_unmerged"])
        for field in ("wall_clock_s", "opened_at", "merged_at"):
            self.assertNotIn(field, outcome)
        errors = [f"{'/'.join(map(str, e.path))}: {e.message}" for e in validator.iter_errors(recs[0])]
        self.assertEqual(errors, [])

    def test_empty_quality_block_publishes_record_without_quality_key(self):
        # A bundle whose quality block comes out empty (not merged, no acmm
        # policy, no sentinel findings) must still publish both records, with
        # no `quality` key on either.
        vs = [{"verdict": "approve", "model": "gpt-6", "backend": "codex", "confidence": 0.9}]
        b = bundle(merge=None, outcome={"state": "closed", "closed_at": "2026-01-01T02:00:00Z"}, verdicts=vs)
        rc, recs = self.run_convert([b])
        self.assertEqual(rc, 0)
        self.assertEqual({r["agent"]["role"] for r in recs}, {"author", "reviewer"})
        for rec in recs:
            self.assertNotIn("quality", rec)


if __name__ == "__main__":
    unittest.main()
