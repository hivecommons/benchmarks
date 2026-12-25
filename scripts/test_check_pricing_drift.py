import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "check_pricing_drift", os.path.join(os.path.dirname(__file__), "check-pricing-drift.py"))
cpd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cpd)

GO = '''package tokens

var modelPrices = map[string]ModelPrice{
	// ---- test rows ----
	// comment with "quoted": {InputPerMTok: 99}
	"claude-test-1": {InputPerMTok: 10.00, OutputPerMTok: 20.00, CacheReadPerMTok: 1.00, CacheWritePerMTok: 5.00},
	"gpt-test": {
		InputPerMTok: 2, OutputPerMTok: 8.50,
		CacheReadPerMTok: 0.5, CacheWritePerMTok: 2,
	},
}
'''


def row(i, o, r, w):
    return {"input_per_mtok": i, "output_per_mtok": o, "cache_read_per_mtok": r, "cache_write_per_mtok": w}


class ParseTest(unittest.TestCase):
    def test_parse(self):
        got = cpd.parse_go_prices(GO)
        self.assertEqual(set(got), {"claude-test-1", "gpt-test"})
        self.assertEqual(got["claude-test-1"], row(10.0, 20.0, 1.0, 5.0))
        self.assertEqual(got["gpt-test"], row(2.0, 8.5, 0.5, 2.0))

    def test_missing_table(self):
        with self.assertRaises(ValueError):
            cpd.parse_go_prices("package tokens\n")


class CompareTest(unittest.TestCase):
    def test_in_sync(self):
        go = cpd.parse_go_prices(GO)
        self.assertEqual(cpd.compare(go, dict(go)), [])

    def test_drift(self):
        go = cpd.parse_go_prices(GO)
        js = {"claude-test-1": row(10.0, 21.0, 1.0, 5.0), "old-model": row(1, 1, 1, 1)}
        msgs = "\n".join(cpd.compare(go, js))
        self.assertIn("gpt-test is in pricing.go but missing", msgs)
        self.assertIn("old-model is in pricing.json but not", msgs)
        self.assertIn("claude-test-1 output_per_mtok", msgs)


class FetchGuardTest(unittest.TestCase):
    def test_rejects_non_github_source(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            cpd.fetch("https://attacker.example/pricing.go")

    def test_rejects_non_https_scheme(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            cpd.fetch("http://github.com/hivecommons/hive/blob/v5/pricing.go")

    def test_rejects_internal_metadata_host(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            cpd.fetch("https://169.254.169.254/latest/meta-data/")


class MainTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.go = os.path.join(d, "pricing.go")
        with open(self.go, "w") as f:
            f.write(GO)
        self.pj = os.path.join(d, "pricing.json")

    def run_main(self, models, fail, go_file=None):
        with open(self.pj, "w") as f:
            json.dump({"source": "unused", "models": models}, f)
        flags = {True: ["--fail"], False: [], "drift": ["--fail-on-drift"]}[fail]
        argv = ["--go-file", go_file or self.go, "--pricing", self.pj] + flags
        with contextlib.redirect_stdout(io.StringIO()):
            return cpd.main(argv)

    def test_exit_codes(self):
        go = cpd.parse_go_prices(GO)
        self.assertEqual(self.run_main(go, True), 0)
        self.assertEqual(self.run_main({}, False), 0)
        self.assertEqual(self.run_main({}, True), 1)

    def test_fail_on_drift_ignores_fetch_failure(self):
        # The nightly alert keys on this exit code: drift must trip it, an
        # unreadable source must not (it stays a ::warning:: line).
        go = cpd.parse_go_prices(GO)
        self.assertEqual(self.run_main(go, "drift"), 0)
        self.assertEqual(self.run_main({}, "drift"), 1)
        missing = os.path.join(os.path.dirname(self.go), "absent.go")
        self.assertEqual(self.run_main(go, "drift", go_file=missing), 0)
        self.assertEqual(self.run_main(go, True, go_file=missing), 1)

    def test_fail_on_drift_fails_when_check_can_never_run(self):
        # A moved source file or renamed table will not heal by itself; exit 0
        # would leave the nightly alert off for good and close an open issue.
        empty = os.path.join(os.path.dirname(self.go), "empty.go")
        with open(empty, "w") as f:
            f.write("package tokens\n")
        go = cpd.parse_go_prices(GO)
        self.assertEqual(self.run_main(go, "drift", go_file=empty), 1)
        self.assertEqual(self.run_main(go, False, go_file=empty), 0)

    def test_fail_on_drift_by_http_status(self):
        with open(self.pj, "w") as f:
            json.dump({"source": "https://github.com/o/r/blob/v1/p.go", "models": {}}, f)
        for code, want in ((404, 1), (410, 1), (429, 0), (503, 0)):
            err = urllib.error.HTTPError("u", code, "x", {}, None)
            with self.subTest(code=code), mock.patch.object(cpd, "fetch", side_effect=err), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cpd.main(["--fail-on-drift", "--pricing", self.pj]), want)


if __name__ == "__main__":
    unittest.main()
