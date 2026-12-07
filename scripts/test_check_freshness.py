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


if __name__ == "__main__":
    unittest.main()
