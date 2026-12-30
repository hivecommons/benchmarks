import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest

_spec = importlib.util.spec_from_file_location(
    "check_freshness", os.path.join(os.path.dirname(__file__), "check-freshness.py"))
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)

NOW = dt.datetime(2026, 12, 7, 12, 0, 0, tzinfo=dt.timezone.utc)


class CheckTest(unittest.TestCase):
    def test_fresh(self):
        ok, msg = cf.check({"latest_published_at": "2026-12-07T10:00:00Z"}, 24, NOW)
        self.assertTrue(ok)
        self.assertIn("age_h=2.0", msg)

    def test_boundary_is_fresh(self):
        ok, _ = cf.check({"latest_published_at": "2026-12-06T12:00:00Z"}, 24, NOW)
        self.assertTrue(ok)

    def test_stale(self):
        ok, msg = cf.check({"latest_published_at": "2026-12-05T12:00:00Z"}, 24, NOW)
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("stale:"))
        self.assertIn("age_h=48.0", msg)

    def test_missing_is_stale(self):
        for index in ({}, {"latest_published_at": None}):
            ok, msg = cf.check(index, 24, NOW)
            self.assertFalse(ok)
            self.assertIn("no latest_published_at", msg)

    def test_unparseable_is_stale(self):
        ok, msg = cf.check({"latest_published_at": "yesterday"}, 24, NOW)
        self.assertFalse(ok)
        self.assertIn("not a UTC timestamp", msg)

    def test_future_record_does_not_hide_a_stopped_hub(self):
        index = {"latest_published_at": "2099-01-01T00:00:00Z",
                 "hives": [hive("skewed", "2099-01-01T00:00:00Z"), hive("a", "2026-12-05T12:00:00Z"),
                           hive("demo", "2026-12-07T11:00:00Z", synthetic=True)]}
        ok, msg = cf.check(index, 24, NOW)
        self.assertFalse(ok, msg)
        self.assertIn("latest_published_at=2026-12-05T12:00:00Z age_h=48.0", msg)
        self.assertIn("ignored future-dated latest_published_at=2099-01-01T00:00:00Z", msg)

    def test_future_record_leaves_other_hives_fresh(self):
        index = {"latest_published_at": "2099-01-01T00:00:00Z",
                 "hives": [hive("skewed", "2099-01-01T00:00:00Z"), hive("a", "2026-12-07T10:00:00Z")]}
        ok, msg = cf.check(index, 24, NOW)
        self.assertTrue(ok, msg)
        self.assertIn("age_h=2.0", msg)

    def test_only_future_records_is_stale(self):
        ok, msg = cf.check({"latest_published_at": "2099-01-01T00:00:00Z"}, 24, NOW)
        self.assertFalse(ok)
        self.assertIn("no real record with a past timestamp", msg)

    def test_small_clock_skew_is_fresh(self):
        self.assertTrue(cf.check({"latest_published_at": "2026-12-07T13:00:00Z"}, 24, NOW)[0])
        self.assertFalse(cf.check({"latest_published_at": "2026-12-07T13:00:01Z"}, 24, NOW)[0])


def hive(hid, latest, **kw):
    return {"hive_id": hid, "latest_published_at": latest, "synthetic": False, **kw}


class CheckHivesTest(unittest.TestCase):
    # NOW = 2026-12-07T12:00Z; 14d silent; dormant at 90d unless the test names the 30d default

    def test_all_fresh(self):
        index = {"hives": [hive("a", "2026-12-07T10:00:00Z"), hive("b", "2026-11-30T00:00:00Z")]}
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertTrue(ok)
        self.assertTrue(msg.startswith("fresh: 0 of 2 hives"), msg)

    def test_one_silent_hive_fails_while_aggregate_is_fresh(self):
        index = {"latest_published_at": "2026-12-07T10:00:00Z",
                 "hives": [hive("a", "2026-12-07T10:00:00Z"), hive("b", "2026-11-07T12:00:00Z")]}
        self.assertTrue(cf.check(index, 24, NOW)[0])  # the blind spot: the aggregate passes
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("silent: 1 of 2 hives have not published in 14d"), msg)
        self.assertIn("  b latest_published_at=2026-11-07T12:00:00Z age_d=30.0", msg)
        self.assertNotIn("  a ", msg)

    def test_boundaries(self):
        # exactly 14d old is fresh; exactly 90d old is still silent; past 90d is dormant
        index = {"hives": [hive("a", "2026-11-23T12:00:00Z"), hive("b", "2026-09-08T12:00:00Z"),
                           hive("c", "2026-09-08T11:00:00Z")]}
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("silent: 1 of 3"), msg)
        silent, dormant = msg.split("\nsilent:\n")[1].split("\ndormant:\n")
        self.assertIn("  b ", silent)
        self.assertIn("  c ", dormant)

    def test_dormant_listed_but_not_alerted(self):
        index = {"hives": [hive("a", "2026-12-07T10:00:00Z"), hive("old", "2026-07-01T00:00:00Z")]}
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertTrue(ok)
        self.assertIn("dormant, not alerted: 1 out of contact past 90d", msg)
        self.assertIn("dormant:\n  old latest_published_at=2026-07-01T00:00:00Z", msg)

    def test_synthetic_ignored(self):
        ok, msg = cf.check_hives({"hives": [hive("s", "2026-10-01T00:00:00Z", synthetic=True)]}, 14, 90, NOW)
        self.assertTrue(ok)
        self.assertIn("0 of 0 hives", msg)

    def test_silent_line_names_recent_repos(self):
        # index.hives[].repos (build-index.py) gives the owner ask a handle
        # besides the anonymous hash: the repos the hive last worked on
        index = {"hives": [hive("b", "2026-11-07T12:00:00Z", repos=["weavster-dev/weavster"])]}
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertFalse(ok)
        self.assertIn("  b latest_published_at=2026-11-07T12:00:00Z age_d=30.0 repos=weavster-dev/weavster", msg)

    def test_repo_names_capped_at_three(self):
        repos = [f"acme/r{i}" for i in range(1, 6)]
        index = {"hives": [hive("b", "2026-11-07T12:00:00Z", repos=repos)]}
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertFalse(ok)
        self.assertIn("repos=acme/r1, acme/r2, acme/r3 (+2 more)", msg)
        self.assertNotIn("acme/r4", msg)

    def test_dormant_line_names_repos_too(self):
        index = {"hives": [hive("old", "2026-07-01T00:00:00Z", repos=["acme/old"])]}
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertTrue(ok)
        self.assertIn("repos=acme/old", msg)

    def test_hive_without_repos_prints_none(self):
        # a hive that publishes no repo names (repo_consent: false) shows none:
        # only its owner can recognize the hive id
        index = {"hives": [hive("b", "2026-11-07T12:00:00Z")]}
        ok, msg = cf.check_hives(index, 14, 90, NOW)
        self.assertFalse(ok)
        self.assertIn("age_d=30.0", msg)
        self.assertNotIn("repos=", msg)

    def test_missing_or_bad_timestamp_is_silent(self):
        for latest in (None, "yesterday"):
            ok, msg = cf.check_hives({"hives": [hive("a", latest)]}, 14, 90, NOW)
            self.assertFalse(ok)
            self.assertIn("not a UTC timestamp", msg)

    def test_future_record_is_not_a_recent_one(self):
        index = {"hives": [hive("a", "2099-01-01T00:00:00Z")]}
        for contacts, ok_want, section in ((None, False, "silent"),
                                           ({"a": "2026-12-07"}, True, "idle"),
                                           ({"a": "2026-11-08"}, False, "silent"),
                                           ({"a": "2026-10-01"}, True, "dormant")):
            ok, msg = cf.check_hives(index, 14, 30, NOW, contacts)
            self.assertEqual(ok, ok_want, msg)
            self.assertIn(f"\n{section}:\n  a latest_published_at=2099-01-01T00:00:00Z", msg)
            self.assertIn("(future-dated)", msg)

    def test_hive_in_contact_with_hub_is_idle(self):
        # old records, but its exporter reached the hub: nothing new to publish
        index = {"hives": [hive("a", "2026-11-07T12:00:00Z"), hive("old", "2026-07-01T00:00:00Z")]}
        ok, msg = cf.check_hives(index, 14, 90, NOW, {"a": "2026-12-07", "old": "2026-12-06"})
        self.assertTrue(ok, msg)
        self.assertIn("idle, not alerted: 2", msg)
        self.assertIn("idle:\n  a latest_published_at=2026-11-07T12:00:00Z age_d=30.0 last_contact=2026-12-07", msg)
        self.assertNotIn("dormant:", msg)

    def test_old_missing_or_bad_contact_stays_silent(self):
        index = {"hives": [hive("a", "2026-11-07T12:00:00Z")]}
        for contacts in (None, {}, {"b": "2026-12-07"}, {"a": "2026-11-20"}, {"a": "today"}, {"a": None},
                         {"a": "2026-12-08"}, {"a": "9999-12-31"}):  # future: skew or corruption, not contact
            ok, msg = cf.check_hives(index, 14, 90, NOW, contacts)
            self.assertFalse(ok, contacts)
            self.assertIn("silent: 1 of 1", msg)

    def test_default_dormancy_boundaries(self):
        # out of contact 29d and exactly 30d is still silent; 31d is dormant
        index = {"hives": [hive("d29", "2026-11-08T12:00:00Z"), hive("d30", "2026-11-07T12:00:00Z"),
                           hive("d31", "2026-11-06T12:00:00Z")]}
        ok, msg = cf.check_hives(index, cf.DEFAULT_MAX_SILENT_DAYS, cf.DEFAULT_DORMANT_DAYS, NOW)
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("silent: 2 of 3"), msg)
        self.assertIn("dormant, not alerted: 1 out of contact past 30d", msg)
        silent, dormant = msg.split("\nsilent:\n")[1].split("\ndormant:\n")
        self.assertIn("  d29 ", silent)
        self.assertIn("  d30 ", silent)
        self.assertNotIn("  d31 ", silent)
        self.assertIn("  d31 latest_published_at=2026-11-06T12:00:00Z age_d=31.0", dormant)

    def test_only_dormant_hives_pass(self):
        # nobody can act on a hive with no record and no check-in for that long
        index = {"hives": [hive("a", "2026-12-07T10:00:00Z"), hive("gone", "2026-10-26T12:00:00Z")]}
        ok, msg = cf.check_hives(index, cf.DEFAULT_MAX_SILENT_DAYS, cf.DEFAULT_DORMANT_DAYS, NOW, {})
        self.assertTrue(ok, msg)
        self.assertTrue(msg.startswith("fresh: 0 of 2"), msg)
        self.assertIn("dormant:\n  gone ", msg)

    def test_dormancy_clock_runs_from_last_contact(self):
        # records 42d old; a check-in too old to be idle is still contact
        index = {"hives": [hive("a", "2026-10-26T12:00:00Z")]}
        for day, want_silent in (("2026-11-08", True),    # 29.5d out of contact: newly quiet, alert
                                 ("2026-11-07", False),   # 30.5d: dormant
                                 ("2026-10-01", False)):  # contact older than the records
            ok, msg = cf.check_hives(index, cf.DEFAULT_MAX_SILENT_DAYS, cf.DEFAULT_DORMANT_DAYS, NOW, {"a": day})
            self.assertEqual(ok, not want_silent, day)
            self.assertIn("silent:\n" if want_silent else "dormant:\n", msg)
            self.assertIn(f"age_d=42.0 last_contact={day}", msg)
        # a bad or future date is not contact: the clock runs from the records
        for day in ("today", None, "2026-12-08"):
            ok, msg = cf.check_hives(index, cf.DEFAULT_MAX_SILENT_DAYS, cf.DEFAULT_DORMANT_DAYS, NOW, {"a": day})
            self.assertTrue(ok, day)
            self.assertIn("dormant:\n  a ", msg)
            self.assertNotIn("last_contact=", msg)

    def test_hive_returns_from_dormancy(self):
        args = (cf.DEFAULT_MAX_SILENT_DAYS, cf.DEFAULT_DORMANT_DAYS, NOW)
        ok, msg = cf.check_hives({"hives": [hive("a", "2026-10-26T12:00:00Z")]}, *args)
        self.assertTrue(ok)
        self.assertIn("dormant:\n  a ", msg)
        # it checks in again: idle
        ok, msg = cf.check_hives({"hives": [hive("a", "2026-10-26T12:00:00Z")]}, *args, {"a": "2026-12-07"})
        self.assertTrue(ok)
        self.assertIn("idle:\n  a ", msg)
        self.assertNotIn("dormant:", msg)
        # it publishes again: fresh, listed nowhere
        ok, msg = cf.check_hives({"hives": [hive("a", "2026-12-07T10:00:00Z")]}, *args)
        self.assertTrue(ok)
        self.assertEqual(msg, "fresh: 0 of 1 hives have not published in 14d "
                              "(dormant, not alerted: 0 out of contact past 30d; "
                              "idle, not alerted: 0 still in contact with the hub)")
        # and going quiet again after that alerts again
        ok, msg = cf.check_hives({"hives": [hive("a", "2026-11-17T12:00:00Z")]}, *args)
        self.assertFalse(ok)
        self.assertIn("silent:\n  a ", msg)

    def test_no_hives_passes(self):
        # losing every hive is the aggregate check's job
        for index in ({}, {"hives": []}):
            self.assertTrue(cf.check_hives(index, 14, 90, NOW)[0])

    def never(self, contacts, counts=None, hives=None, name=False):
        index = {"hives": [hive("a", "2026-12-07T10:00:00Z")] if hives is None else hives}
        return cf.check_hives(index, cf.DEFAULT_MAX_SILENT_DAYS, cf.DEFAULT_DORMANT_DAYS, NOW,
                              contacts, counts, name_unpublished=name)

    def test_never_published_hive_that_stopped_checking_in_fails(self):
        # #199: not in index.hives[], so nothing else can report it
        ok, msg = self.never({"a": "2026-12-07", "new": "2026-11-20"}, {"a": 3})
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("silent: 0 of 1 hives"), msg)
        self.assertIn("; 1 more known to the hub have never published (1 alerted)", msg)
        self.assertIn("\nnever published: 1 known to the hub, 1 alerted", msg)
        ok, msg = self.never({"a": "2026-12-07", "new": "2026-11-20"}, {"a": 3}, name=True)
        self.assertIn("\nnever published:\n  new hub_records=0 last_contact=2026-11-20", msg)

    def test_never_published_ids_stay_out_of_the_public_log(self):
        # the nightly workflow log is public, and a hive that never published
        # may have opted out: counts only, ids behind a local-run flag
        contacts = {"a": "2026-12-07", "hid1": "2026-11-20"}
        counts = {"a": 3, "hid1": 7, "hid2": 5, "gone": 0}
        ok, msg = self.never(contacts, counts)
        self.assertFalse(ok)
        self.assertIn("never published: 2 known to the hub, 1 alerted", msg)
        self.assertIn("--name-unpublished", msg)
        for hid in ("hid1", "hid2", "gone"):
            self.assertNotIn(hid, msg)
        ok, named = self.never(contacts, counts, name=True)
        self.assertFalse(ok)
        self.assertIn("  hid1 hub_records=7 last_contact=2026-11-20", named)
        self.assertIn("  hid2 hub_records=5 last_contact=unknown", named)
        self.assertNotIn("gone", named)

    def test_never_published_boundaries(self):
        # a last_contact date reads as 00:00Z; NOW is 12:00Z
        for day, want_ok in (("2026-12-07", True), ("2026-11-24", True),     # 13.5d: idle
                             ("2026-11-23", False), ("2026-11-08", False),   # 14.5d, 29.5d
                             ("2026-11-07", True)):                          # 30.5d: past dormancy
            ok, msg = self.never({"new": day})
            self.assertEqual(ok, want_ok, day)
            ok, named = self.never({"new": day}, name=True)
            self.assertIn("never published, not alerted:\n  new " if want_ok else "never published:\n  new ", named)

    def test_hub_records_missing_from_index_fail_even_in_contact(self):
        ok, msg = self.never({"new": "2026-12-07"}, {"new": 5})
        self.assertFalse(ok)
        self.assertIn("never published: 1 known to the hub, 1 alerted", msg)
        self.assertNotIn("hub_records", msg)
        ok, msg = self.never({"new": "2026-12-07"}, {"new": 5}, name=True)
        self.assertIn("never published:\n  new hub_records=5 last_contact=2026-12-07", msg)
        # but a stale entry the hub still lists cannot alert forever
        ok, msg = self.never({"new": "2026-10-01"}, {"new": 5})
        self.assertTrue(ok, msg)
        self.assertIn("never published, not alerted: 1 known to the hub, 0 alerted", msg)
        ok, msg = self.never({"new": "2026-10-01"}, {"new": 5}, name=True)
        self.assertIn("never published, not alerted:\n  new hub_records=5", msg)

    def test_never_published_without_usable_contact_is_listed_only(self):
        for contacts in (None, {}, {"new": "today"}, {"new": "2026-12-09"}):
            ok, msg = self.never(contacts, {"new": 5})
            self.assertTrue(ok, msg)
            self.assertIn("never published, not alerted: 1 known to the hub, 0 alerted", msg)
            ok, msg = self.never(contacts, {"new": 5}, name=True)
            self.assertIn("never published, not alerted:\n  new hub_records=5 last_contact=unknown", msg)

    def test_hive_whose_records_were_taken_down_is_not_never_published(self):
        ok, msg = self.never({"gone": "2026-11-20"}, {"gone": 0})
        self.assertTrue(ok, msg)
        self.assertNotIn("gone", msg)

    def test_indexed_hives_are_not_never_published(self):
        hives = [hive("a", "2026-12-07T10:00:00Z"), hive("s", "2026-12-07T10:00:00Z", synthetic=True)]
        ok, msg = self.never({"a": "2026-12-07", "s": "2026-11-20"}, {"a": 3, "s": 1}, hives)
        self.assertTrue(ok, msg)
        self.assertNotIn("never published", msg)


class MainTest(unittest.TestCase):
    def run_main(self, index, *flags):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "index.json")
            with open(path, "w") as f:
                json.dump(index, f)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cf.main([*flags, path])
            return rc, out.getvalue(), err.getvalue()

    def test_exit_codes(self):
        now = dt.datetime.now(dt.timezone.utc)
        recent = (now - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old = (now - dt.timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rc, out, _ = self.run_main({"latest_published_at": recent})
        self.assertEqual(rc, 0)
        self.assertIn("fresh:", out)
        rc, _, err = self.run_main({"latest_published_at": old})
        self.assertEqual(rc, 1)
        self.assertIn("stale:", err)
        rc, _, _ = self.run_main({"latest_published_at": old}, "--max-age-hours", "48")
        self.assertEqual(rc, 0)

    def test_per_hive_exit_codes(self):
        now = dt.datetime.now(dt.timezone.utc)

        def ts(days):
            return (now - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

        index = {"latest_published_at": ts(0), "hives": [hive("a", ts(0)), hive("b", ts(20))]}
        rc, _, _ = self.run_main(index)  # the aggregate stays fresh
        self.assertEqual(rc, 0)
        rc, _, err = self.run_main(index, "--per-hive")
        self.assertEqual(rc, 1)
        self.assertIn("silent: 1 of 2", err)
        self.assertIn("  b ", err)
        rc, out, _ = self.run_main(index, "--per-hive", "--max-silent-days", "30")
        self.assertEqual(rc, 0)
        self.assertIn("fresh:", out)
        rc, out, _ = self.run_main(index, "--per-hive", "--dormant-days", "15")
        self.assertEqual(rc, 0)
        self.assertIn("dormant:", out)
        # the default: 31d out of contact is dormant, and --dormant-days widens the alert window again
        index = {"latest_published_at": ts(0), "hives": [hive("a", ts(0)), hive("b", ts(31))]}
        rc, out, _ = self.run_main(index, "--per-hive")
        self.assertEqual(rc, 0)
        self.assertIn("dormant:\n  b ", out)
        rc, _, err = self.run_main(index, "--per-hive", "--dormant-days", "90")
        self.assertEqual(rc, 1)
        self.assertIn("silent: 1 of 2", err)

    def test_hub_status_file(self):
        now = dt.datetime.now(dt.timezone.utc)
        old = (now - dt.timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        index = {"hives": [hive("b", old)]}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hub.json")
            rc, _, err = self.run_main(index, "--per-hive", "--hub-status", path)  # fetch failed
            self.assertEqual(rc, 1)
            self.assertIn("::warning::hub status unavailable", err)
            self.assertTrue(err.startswith("silent:"), err)  # the status line stays first
            for body, want in ((json.dumps({"last_contact": {"b": now.strftime("%Y-%m-%d")}}), 0),
                               (json.dumps({"hives": {"b": 3}}), 1),  # hub predates last_contact
                               ("[]", 1), ("<html>", 1), ("", 1)):
                with open(path, "w") as f:
                    f.write(body)
                rc, out, err = self.run_main(index, "--per-hive", "--hub-status", path)
                self.assertEqual(rc, want, body)
                # only a response without a last_contact map is reported as unavailable
                self.assertEqual("hub status unavailable" in out + err, "last_contact" not in body, body)
            quiet = (now - dt.timedelta(days=20)).strftime("%Y-%m-%d")
            for status, want in (({"hives": {"b": 3}, "last_contact": {"b": now.strftime("%Y-%m-%d"), "new": quiet}}, 1),
                                 ({"hives": {"b": 3, "new": 2}, "last_contact": {"b": now.strftime("%Y-%m-%d")}}, 0),
                                 ({"hives": [], "last_contact": {"b": now.strftime("%Y-%m-%d")}}, 0)):
                with open(path, "w") as f:
                    json.dump(status, f)
                rc, out, err = self.run_main(index, "--per-hive", "--hub-status", path)
                self.assertEqual(rc, want, status)
                self.assertEqual("never published" in out + err, "new" in json.dumps(status), status)
                # the workflow log is public: counts only, no hive ids
                self.assertNotIn("new ", out + err, status)
                rc, out, err = self.run_main(index, "--per-hive", "--hub-status", path, "--name-unpublished")
                self.assertEqual(rc, want, status)
                self.assertEqual("  new " in out + err, "new" in json.dumps(status), status)
            rc, _, err = self.run_main(index, "--per-hive")  # not asked for, so nothing to report
            self.assertNotIn("hub status unavailable", err)


if __name__ == "__main__":
    unittest.main()
