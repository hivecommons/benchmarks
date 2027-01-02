import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("build_index", os.path.join(HERE, "build-index.py"))
bi = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bi)

HOUR = 3600


def record(rid, **over):
    r = {
        "id": rid,
        "published_at": "2026-03-15T00:00:00Z",
        "source": {"org": "acme", "hive_id": "h1"},
        "agent": {"role": "author", "harness": "claude"},
        "model": {"provider": "anthropic", "name": "claude-sonnet-5-5"},
        "task": {"kind": "fix", "repo_consent": True},
        "outcome": {"pr_opened": True, "pr_merged": True},
    }
    for k, v in over.items():
        r[k] = v
    return r


def write(root, name, data):
    os.makedirs(os.path.dirname(os.path.join(root, name)), exist_ok=True)
    with open(os.path.join(root, name), "w") as f:
        json.dump(data, f)


def run_main(root, argv_extra=None):
    out = os.path.join(root, "out.json")
    old = bi.sys.argv
    bi.sys.argv = ["build-index.py", *(argv_extra or []), root, out]
    err = io.StringIO()
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = bi.main()
    finally:
        bi.sys.argv = old
    idx = None
    if os.path.exists(out):
        with open(out) as f:
            idx = json.load(f)
    return rc, idx, err.getvalue()


class BucketTest(unittest.TestCase):
    def test_boundaries(self):
        ubs = bi.WALL_BUCKETS_H
        self.assertEqual(bi.bucket(0), 0)
        for i, ub in enumerate(ubs):
            with self.subTest(upper_bound_h=ub):
                self.assertEqual(bi.bucket(ub * HOUR), i)          # inclusive upper bound
                self.assertEqual(bi.bucket(ub * HOUR + 1), i + 1)  # just above spills to next
        self.assertEqual(bi.bucket(10_000 * HOUR), len(ubs))      # open-ended last bucket
        self.assertEqual(bi.bucket(-5), 0)


class LoadTest(unittest.TestCase):
    def test_load_objects_arrays_recursive_and_skips_index(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "a/one.json", record("1"))
            write(d, "a/b/many.json", [record("2"), record("3")])
            write(d, "index.json", [record("skipme")])
            write(d, "a/index.json", [record("skipme2")])
            write(d, "notes.txt", "ignored")
            ids = sorted(r["id"] for _, r in bi.load(d))
        self.assertEqual(ids, ["1", "2", "3"])

    def test_load_empty_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(bi.load(d), [])

    def test_load_bad_json_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "bad.json"), "w") as f:
                f.write("{")
            with self.assertRaises(ValueError) as cm:
                bi.load(d)
            self.assertIn(os.path.join(d, "bad.json") + ": not valid JSON", str(cm.exception))


class MainTest(unittest.TestCase):
    def test_empty_root(self):
        with tempfile.TemporaryDirectory() as d:
            rc, idx, _ = run_main(d)
        self.assertEqual(rc, 0)
        self.assertEqual((idx["count"], idx["hive_count"], idx["cells"], idx["latest_published_at"]), (0, 0, [], None))

    def test_duplicate_ids_fail_without_writing(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("dup"), record("dup", source={"org": "acme", "hive_id": "h2"})])
            rc, idx, err = run_main(d)
        self.assertEqual(rc, 1)
        self.assertIsNone(idx)
        self.assertIn("duplicate ids", err)

    def test_duplicate_ids_without_hive_id_fail(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("dup", source={"org": "acme"}), record("dup", source={"org": "acme"})])
            rc, idx, err = run_main(d)
        self.assertEqual(rc, 1)
        self.assertIsNone(idx)
        self.assertIn("duplicate ids", err)

    def test_duplicate_ids_report_file_hive_and_publish_time_of_each_copy(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "fleet/a/2026-11.json", [record("dup", published_at="2026-11-01T00:00:00Z", source={"org": "acme", "hive_id": "h1"})])
            # h1's re-publish supersedes its November copy, so this file is the one named
            write(d, "fleet/a/2026-12.json", [record("dup", published_at="2026-12-01T00:00:00Z", source={"org": "acme", "hive_id": "h1"})])
            write(d, "fleet/b/2026-12.json", [record("dup", published_at="2026-12-02T00:00:00Z", source={"org": "acme"}), record("ok")])
            rc, _, err = run_main(d)
            want = ["duplicate ids: 1",
                    f"dup: {os.path.join(d, 'fleet/a/2026-12.json')} (hive_id=h1, published_at=2026-12-01T00:00:00Z)",
                    f"dup: {os.path.join(d, 'fleet/b/2026-12.json')} (hive_id=missing, published_at=2026-12-02T00:00:00Z)"]
        self.assertEqual(rc, 1)
        self.assertEqual(err.splitlines(), want)

    def test_duplicate_ids_report_is_bounded(self):
        n = bi.MAX_DUPLICATES_LISTED + 2
        with tempfile.TemporaryDirectory() as d:
            for hive in ("h1", "h2"):
                write(d, f"{hive}.json", [record(f"r{i}", source={"org": "acme", "hive_id": hive}) for i in range(n)])
            rc, _, err = run_main(d)
        lines = err.splitlines()
        self.assertEqual(rc, 1)
        self.assertEqual(lines[0], f"duplicate ids: {n}")
        self.assertEqual(len(lines), 1 + 2 * bi.MAX_DUPLICATES_LISTED + 1)
        self.assertEqual(lines[-1], "... and 2 more duplicate id(s)")

    def test_republish_from_same_hive_keeps_latest(self):
        with tempfile.TemporaryDirectory() as d:
            # opened in November (unmerged), re-published merged in December
            write(d, "fleet/h/2026-11.json", [record("r1", published_at="2026-11-30T10:00:00Z",
                                                      outcome={"pr_opened": True, "pr_merged": False, "opened_at": "2026-11-29T00:00:00Z"})])
            write(d, "fleet/h/2026-12.json", [record("r1", published_at="2026-12-01T02:00:00Z",
                                                      outcome={"pr_opened": True, "pr_merged": True, "opened_at": "2026-11-29T00:00:00Z",
                                                               "merged_at": "2026-12-01T01:00:00Z"})])
            rc, idx, err = run_main(d)
        self.assertEqual(rc, 0, err)
        self.assertEqual(idx["count"], 1)
        self.assertEqual(sum(c["n"] for c in idx["cells"]), 1)
        self.assertEqual(sum(c["merged"] for c in idx["cells"]), 1)

    def run_records(self, root):
        out = os.path.join(root, "records.json")
        old = bi.sys.argv
        bi.sys.argv = ["build-index.py", "--records", root, out]
        err = io.StringIO()
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = bi.main()
        finally:
            bi.sys.argv = old
        recs = None
        if os.path.exists(out):
            with open(out) as f:
                recs = json.load(f)
        return rc, recs, err.getvalue()

    def test_records_mode_writes_the_set_the_index_uses(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "a/2026-11.json", [record("r1", published_at="2026-11-30T10:00:00Z"), record("r2")])
            write(d, "a/2026-12.json", [record("r1", published_at="2026-12-01T02:00:00Z")])
            rc, recs, err = self.run_records(d)
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted((r["id"], r["published_at"]) for r in recs),
                         [("r1", "2026-12-01T02:00:00Z"), ("r2", "2026-03-15T00:00:00Z")])

    def test_records_mode_rejects_duplicate_ids(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("dup"), record("dup", source={"org": "acme", "hive_id": "h2"})])
            rc, recs, err = self.run_records(d)
        self.assertEqual(rc, 1)
        self.assertIsNone(recs)
        self.assertIn("duplicate ids", err)

    def run_main_argv(self, argv, root):
        out = os.path.join(root, "out.json")
        old = bi.sys.argv
        bi.sys.argv = ["build-index.py"] + argv
        err = io.StringIO()
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = bi.main()
        finally:
            bi.sys.argv = old
        idx = None
        if os.path.exists(out):
            with open(out) as f:
                idx = json.load(f)
        return rc, idx, err.getvalue()

    def quarantine(self, entries):
        """Write a quarantine file OUTSIDE the data root: load() reads every
        *.json under the root, so a quarantine stored inside it would become
        (invalid) records itself."""
        qd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, qd, ignore_errors=True)
        q = os.path.join(qd, "quarantine.json")
        with open(q, "w") as f:
            json.dump(entries, f)
        return q

    def test_excluded_records_are_dropped_from_the_index(self):
        # the quarantine validate.py wrote (#181): the ids it lists must not
        # reach data/index.json, and everything else must
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("keep1"), record("drop1"), record("drop2", source={"org": "acme", "hive_id": "h2"})])
            q = self.quarantine([{"id": "drop1", "errors": [{"path": "<root>", "message": "x"}]},
                                 {"id": "drop2", "errors": [{"path": "<root>", "message": "x"}]}])
            rc, idx, err = self.run_main_argv([d, os.path.join(d, "out.json"), "--exclude", q], d)
        self.assertEqual(rc, 0, err)
        self.assertEqual(idx["count"], 1)
        self.assertEqual([h["hive_id"] for h in idx["hives"]], ["h1"])
        self.assertEqual(sum(c["n"] for c in idx["cells"]), 1)

    def test_exclude_is_position_independent(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("keep1"), record("drop1")])
            q = self.quarantine([{"id": "drop1", "errors": []}])
            rc, idx, err = self.run_main_argv(["--exclude", q, d, os.path.join(d, "out.json")], d)
        self.assertEqual(rc, 0, err)
        self.assertEqual(idx["count"], 1)

    def test_empty_quarantine_file_excludes_nothing(self):
        # build-index.sh passes the file even when validation was skipped
        qd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, qd, ignore_errors=True)
        q = os.path.join(qd, "quarantine.json")
        open(q, "w").close()
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("r1")])
            rc, idx, err = self.run_main_argv([d, os.path.join(d, "out.json"), "--exclude", q], d)
        self.assertEqual(rc, 0, err)
        self.assertEqual(idx["count"], 1)

    def test_missing_quarantine_file_excludes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("r1")])
            rc, idx, err = self.run_main_argv([d, os.path.join(d, "out.json"), "--exclude", os.path.join(d, "nope.json")], d)
        self.assertEqual(rc, 0, err)
        self.assertEqual(idx["count"], 1)

    def test_exclude_still_rejects_duplicate_ids(self):
        # the duplicate check runs before the exclusion, so a quarantine can
        # never paper over a duplicate-id inconsistency
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [record("dup"), record("dup", source={"org": "acme", "hive_id": "h2"})])
            q = self.quarantine([{"id": "dup", "errors": []}])
            rc, idx, err = self.run_main_argv([d, os.path.join(d, "out.json"), "--exclude", q], d)
        self.assertEqual(rc, 1)
        self.assertIsNone(idx)
        self.assertIn("duplicate ids", err)

    def test_exclude_rejects_a_flag_without_a_path(self):
        with tempfile.TemporaryDirectory() as d:
            rc, idx, err = self.run_main_argv([d, "--exclude"], d)
        self.assertEqual(rc, 2)
        self.assertIn("usage:", err)

    def test_exclude_rejects_too_many_positionals(self):
        with tempfile.TemporaryDirectory() as d:
            rc, idx, err = self.run_main_argv([d, "out.json", "extra"], d)
        self.assertEqual(rc, 2)
        self.assertIn("usage:", err)

    def test_synthetic_excluded_from_real_counts(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [
                record("r1", published_at="2026-03-01T00:00:00Z"),
                record("s1", synthetic=True, published_at="2027-01-01T00:00:00Z", source={"org": "acme", "hive_id": "synth"}),
            ])
            _, idx, _ = run_main(d)
        self.assertEqual((idx["count"], idx["synthetic_count"]), (2, 1))
        self.assertEqual(idx["latest_published_at"], "2026-03-01T00:00:00Z")  # synthetic ignored
        self.assertEqual(idx["hive_count"], 1)                                # synthetic hive not counted
        self.assertEqual(idx["attributed_count"], 1)
        # synthetic records stay separate cells (synthetic is part of the key)
        self.assertEqual(sorted(c["synthetic"] for c in idx["cells"]), [False, True])
        self.assertEqual(len(idx["hives"]), 2)
        self.assertEqual(sum(c["n"] for c in idx["cells"] if not c["synthetic"]), 1)

    def test_hives_keep_own_latest_published_at(self):
        # per-hive freshness (check-freshness.py --per-hive) needs each hive's newest record
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [
                record("r1", published_at="2026-03-01T00:00:00Z"),
                record("r2", published_at="2026-03-20T00:00:00Z"),
                record("r3", published_at="2026-01-05T00:00:00Z", source={"org": "acme", "hive_id": "h2"}),
            ])
            _, idx, _ = run_main(d)
        self.assertEqual({h["hive_id"]: h["latest_published_at"] for h in idx["hives"]},
                         {"h1": "2026-03-20T00:00:00Z", "h2": "2026-01-05T00:00:00Z"})
        self.assertTrue(all("_latest" not in h for h in idx["hives"]))

    def test_coverage_attributed_vs_anonymized(self):
        with tempfile.TemporaryDirectory() as d:
            recs = [record("a1"), record("a2"),
                    record("n1", task={"kind": "fix", "repo_consent": False}),
                    record("n2", task={"kind": "fix"}),
                    record("s", synthetic=True)]
            write(d, "x.json", recs)
            _, idx, _ = run_main(d)
        self.assertEqual(idx["attributed_count"], 2)
        self.assertEqual(idx["anonymized_count"], 2)
        self.assertEqual(idx["count"], 5)
        self.assertEqual(idx["attributed_count"] + idx["anonymized_count"] + idx["synthetic_count"], idx["count"])
        hive = [h for h in idx["hives"] if h["hive_id"] == "h1"][0]
        # Observed behavior: per-hive counters do NOT exclude synthetic records
        # (the synthetic record here shares hive h1), unlike the top-level
        # attributed_count. Harmless while synthetic data uses its own hive_id.
        self.assertEqual((hive["records"], hive["attributed"], hive["authored"], hive["reviews"]), (5, 3, 5, 0))

    def test_cell_counts_rates_and_wall_histogram(self):
        with tempfile.TemporaryDirectory() as d:
            recs = [
                record("1", outcome={"pr_opened": True, "pr_merged": True, "ci_green_first_try": True, "wall_clock_s": 0.3 * HOUR, "human_interventions": 2, "retries": 1,
                                    "merged_at": "2026-03-01T00:00:00Z"},
                       quality={"reverted_within_14d": False}),
                record("2", outcome={"pr_opened": True, "pr_merged": False, "ci_green_first_try": False, "wall_clock_s": 5 * HOUR}, quality={"reverted_within_14d": True}),
                record("3", outcome={"pr_opened": False, "pr_merged": True, "wall_clock_s": 1000 * HOUR, "merged_at": "2026-03-01T00:00:00Z"},
                       quality={"reverted_within_14d": True}),
            ]
            write(d, "x.json", recs)
            _, idx, _ = run_main(d)
        self.assertEqual(len(idx["cells"]), 1)
        c = idx["cells"][0]
        self.assertEqual((c["n"], c["opened"], c["merged"]), (3, 2, 2))
        self.assertEqual((c["ci_n"], c["ci_green"]), (2, 1))
        self.assertEqual((c["revert_n"], c["reverted"]), (2, 1))
        self.assertEqual((c["interventions"], c["retries"]), (2, 1))
        # wall clock only counted for merged PRs: 0.3h -> bucket 1, 1000h -> open-ended; unmerged 5h skipped
        self.assertEqual(sum(c["wall"]), 2)
        self.assertEqual(c["wall"][1], 1)
        self.assertEqual(c["wall"][-1], 1)
        self.assertEqual(c["canonical"], "claude-sonnet-5.5")
        self.assertEqual(c["vendor"], "anthropic")

    def test_revert_counts_only_closed_14_day_windows(self):
        now = dt.datetime.now(dt.timezone.utc)

        def merged(rid, days_ago, reverted):
            at = (now - dt.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return record(rid, outcome={"pr_opened": True, "pr_merged": True, "merged_at": at},
                          published_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                          quality={"reverted_within_14d": reverted})

        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [merged("old", 15, False), merged("new-ok", 13, False), merged("new-reverted", 13, True)])
            _, idx, _ = run_main(d)
        self.assertEqual((sum(c["revert_n"] for c in idx["cells"]), sum(c["reverted"] for c in idx["cells"])), (1, 0))

    def test_revert_false_counts_only_when_observed_after_window(self):
        merged_at = "2026-03-01T00:00:00Z"
        out = {"pr_opened": True, "pr_merged": True, "merged_at": merged_at}
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [
                record("at-merge", outcome=out, published_at="2026-03-01T01:00:00Z", quality={"reverted_within_14d": False}),
                record("after-window", outcome=out, published_at="2026-03-16T00:00:00Z", quality={"reverted_within_14d": False}),
                record("early-revert", outcome=out, published_at="2026-03-02T00:00:00Z", quality={"reverted_within_14d": True}),
            ])
            _, idx, _ = run_main(d)
        self.assertEqual((sum(c["revert_n"] for c in idx["cells"]), sum(c["reverted"] for c in idx["cells"])), (2, 1))

    def test_issue_fix_size_bucket_in_cell_grain(self):
        # METHODOLOGY.md §1 (#144): the site ranks an issue-fix record only
        # when it has a task.size.bucket, so the bucket is part of the
        # issue-fix cell grain ("" when absent); other kinds fold size away so
        # their cells never split on it.
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [
                record("s", task={"kind": "issue-fix", "repo_consent": True, "size": {"bucket": "s"}}),
                record("m", task={"kind": "issue-fix", "repo_consent": True, "size": {"bucket": "m"}}),
                record("none", task={"kind": "issue-fix", "repo_consent": True}),
                record("ci", task={"kind": "ci-repair", "repo_consent": True, "size": {"bucket": "l"}}),
            ])
            _, idx, _ = run_main(d)
        self.assertEqual(idx["index_version"], "3")
        self.assertEqual({(c["kind"], c["size"]): c["n"] for c in idx["cells"]},
                         {("issue-fix", "s"): 1, ("issue-fix", "m"): 1, ("issue-fix", ""): 1, ("ci-repair", ""): 1})

    def test_month_fallback_and_acmm(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "x.json", [
                record("m", outcome={"pr_merged": True, "merged_at": "2026-02-28T10:00:00Z", "opened_at": "2026-01-30T00:00:00Z"}),
                record("o", outcome={"opened_at": "2026-01-30T00:00:00Z"}),
                record("p", outcome={}, task={"kind": "fix", "acmm_level": 3}),
                record("q", outcome={}, quality={"acmm_level": 4}),
            ])
            _, idx, _ = run_main(d)
        months = sorted(c["month"] for c in idx["cells"])
        self.assertEqual(months, ["2026-01", "2026-02", "2026-03", "2026-03"])
        self.assertEqual(sorted(c["acmm"] for c in idx["cells"] if c["month"] == "2026-03"), ["3", "4"])

    def test_cost_aggregation_and_min_n_inputs(self):
        # The site applies the display rules (rates need n>=10, cost per merged PR
        # needs >=30 merged PRs with a cost; site/app.js MIN_N / MIN_N_COST, pinned by
        # site/app.test.js). The index must therefore expose the raw counts those rules read.
        with tempfile.TemporaryDirectory() as d:
            recs = []
            for i in range(5):  # >= costlib.MEDIAN_MIN_N attributed PRs, merged, $2 each
                recs.append(record(f"c{i}", cost={"basis": "tokens_x_pricing", "usd_est": 2.0}))
            recs.append(record("unmerged", outcome={"pr_opened": True, "pr_merged": False}, cost={"basis": "tokens_x_pricing", "usd_est": 4.0}))
            recs.append(record("imputed"))                   # no cost -> fleet median 2.0
            recs.append(record("weird", cost={"basis": "bogus"}))  # unknown basis value
            write(d, "x.json", recs)
            _, idx, _ = run_main(d)
        c = idx["cells"][0]
        self.assertEqual(c["n"], 8)
        self.assertEqual(c["cost_basis_n"], {"reported": 0, "tokens_x_pricing": 6, "fleet_model_median": 2, "unknown": 0})
        self.assertEqual((c["cost_n"], c["cost_merged"]), (8, 7))
        self.assertAlmostEqual(c["cost_usd"], 5 * 2.0 + 4.0 + 2 * 2.0)
        self.assertAlmostEqual(c["cost_merged_usd"], 7 * 2.0)
        self.assertEqual(idx["cost"]["basis_n"]["fleet_model_median"], 2)
        med = idx["cost"]["medians"]
        self.assertEqual([(m["model"], m["role"], m["n"], m["how"]) for m in med], [("claude-sonnet-5-5", "author", 6, "model")])

    def test_cost_below_median_min_n_stays_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            recs = [record(f"c{i}", cost={"basis": "tokens_x_pricing", "usd_est": 2.0}) for i in range(4)] + [record("x")]
            write(d, "x.json", recs)
            _, idx, _ = run_main(d)
        c = idx["cells"][0]
        self.assertEqual(c["cost_basis_n"]["unknown"], 1)
        self.assertEqual((c["cost_n"], c["cost_merged"]), (4, 4))
        self.assertEqual(idx["cost"]["medians"], [])

    def test_hives_recent_repos(self):
        # index.hives[].repos feeds the per-hive freshness alert
        # (check-freshness.py --per-hive): the consented repos the hive worked
        # on in its final 30 days, most recent first
        with tempfile.TemporaryDirectory() as d:
            write(d, "acme/2026-03/x.json", [
                record("r1", published_at="2026-03-20T00:00:00Z",
                       task={"kind": "fix", "repo_consent": True, "repo": "acme/recent-a"}),
                record("r2", published_at="2026-03-10T00:00:00Z",
                       task={"kind": "fix", "repo_consent": True, "repo": "acme/recent-b"}),
                record("r3", published_at="2026-01-05T00:00:00Z",  # 74d before the newest record: outside the window
                       task={"kind": "fix", "repo_consent": True, "repo": "acme/stale"}),
                record("r4", published_at="2026-03-18T00:00:00Z",  # anonymized record: no repo, nothing to name
                       task={"kind": "fix", "repo_consent": False}),
            ])
            _, idx, _ = run_main(d)
        h = idx["hives"][0]
        self.assertEqual(h["repos"], ["acme/recent-a", "acme/recent-b"])

    def test_hives_repo_window_uses_each_touch_not_the_first(self):
        # a repo touched both long ago and recently counts once, by its recent date
        with tempfile.TemporaryDirectory() as d:
            write(d, "acme/2026-01/x.json", record("old", published_at="2026-01-02T00:00:00Z",
                                                   task={"kind": "fix", "repo_consent": True, "repo": "acme/back"}))
            write(d, "acme/2026-03/x.json", record("new", published_at="2026-03-20T00:00:00Z",
                                                   task={"kind": "fix", "repo_consent": True, "repo": "acme/back"}))
            _, idx, _ = run_main(d)
        self.assertEqual(idx["hives"][0]["repos"], ["acme/back"])

    def test_hives_no_consented_repos_is_empty_list(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "acme/2026-03/x.json", record("r1", task={"kind": "fix", "repo_consent": False}))
            _, idx, _ = run_main(d)
        self.assertEqual(idx["hives"][0]["repos"], [])

    def test_hive_version_and_cluster_from_latest_record(self):
        with tempfile.TemporaryDirectory() as d:
            # load() reads files in sorted path order, so the older month is seen first
            write(d, "acme/2026-02/x.json", record("old", published_at="2026-02-10T00:00:00Z",
                                                   source={"org": "acme", "hive_id": "h1", "hive_version": "0.9.0", "cluster": "old-cluster"}))
            write(d, "acme/2026-03/x.json", record("new", published_at="2026-03-10T00:00:00Z",
                                                   source={"org": "acme", "hive_id": "h1", "hive_version": "1.2.0", "cluster": "new-cluster"}))
            _, idx, _ = run_main(d)
        self.assertEqual(len(idx["hives"]), 1)
        h = idx["hives"][0]
        self.assertEqual((h["hive_version"], h["cluster"]), ("1.2.0", "new-cluster"))
        self.assertEqual((h["first"], h["last"]), ("2026-02", "2026-03"))
        self.assertNotIn("_latest", h)

    def test_hives_key_registered_from_registry(self):
        # #283: each hive says whether keys/<hive_hash>.pub is committed, so the
        # site can show which hives have registered a signing key.
        with tempfile.TemporaryDirectory() as d:
            data, keys = os.path.join(d, "data"), os.path.join(d, "keys")
            write(data, "acme/2026-03/x.json", record("a", source={"org": "acme", "hive_id": "h1"}))
            write(data, "acme/2026-03/y.json", record("b", source={"org": "acme", "hive_id": "h2"}))
            os.makedirs(os.path.join(keys, "h2.pub.d"))  # a directory is not a key
            for name in ("h1.pub", "README.md", "h2.txt"):
                with open(os.path.join(keys, name), "w") as f:
                    f.write("00" * 32)
            # default: the registry beside the data root
            _, idx, _ = run_main(data)
            self.assertEqual({h["hive_id"]: h["key_registered"] for h in idx["hives"]}, {"h1": True, "h2": False})
            os.remove(os.path.join(data, "out.json"))  # run_main writes inside the root
            # --keys names another registry; a missing one registers nothing
            _, idx, _ = run_main(data, ["--keys", os.path.join(d, "nope")])
            self.assertEqual({h["hive_id"]: h["key_registered"] for h in idx["hives"]}, {"h1": False, "h2": False})

    def test_keys_flag_without_value_is_usage_error(self):
        with tempfile.TemporaryDirectory() as d:
            old = bi.sys.argv
            bi.sys.argv = ["build-index.py", "--keys"]
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(bi.main(), 2)
            finally:
                bi.sys.argv = old

    def test_does_not_touch_live_data(self):
        live = os.path.join(HERE, "..", "data", "index.json")
        before = os.stat(live).st_mtime_ns if os.path.exists(live) else None
        with tempfile.TemporaryDirectory() as d:
            run_main(d)
        after = os.stat(live).st_mtime_ns if os.path.exists(live) else None
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
