import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import modelid

_spec = importlib.util.spec_from_file_location(
    "check_hive_ports_drift", os.path.join(os.path.dirname(__file__), "check-hive-ports-drift.py"))
chp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chp)

# Minimized copies of hive's Go test tables. The ornith, fable and flash:high
# rows are the real KNOWN_RESOLVE_DIFFERENCES entries, so this fixture replays
# green; the other rows match the ports.
MODELFAMILY_TEST = '''package modelfamily

import "testing"

func TestResolveFoldsRuntimeSpellings(t *testing.T) {
\tcases := []struct {
\t\tin, provider string
\t\twant         Resolved
\t}{
\t\t{"claude-sonnet-5-5", "anthropic", Resolved{Canonical: "claude-sonnet-5.5", Vendor: "anthropic"}},
\t\t{"openai-codex/gpt-5.6-sol:high", "openai-codex", Resolved{Canonical: "gpt-5.6-sol", Vendor: "openai", Effort: "high"}},
\t\t{"auto", "unknown", Resolved{Canonical: Auto, Vendor: Auto}},
\t\t{"lemonade/ornith-1.5-35b-a3b-gguf-q6_k", "lemonade", Resolved{Canonical: "ornith-1.5-35b-a3b", Vendor: "lemonade"}},
\t}
\tfor _, c := range cases {
\t\tif got := Resolve(c.in, c.provider); got != c.want {
\t\t\tt.Errorf("Resolve(%q,%q)=%+v want %+v", c.in, c.provider, got, c.want)
\t\t}
\t}
}

func TestResolveCLIAliasVendor(t *testing.T) {
\tcases := []struct {
\t\tin   string
\t\twant Resolved
\t}{
\t\t{"fable", Resolved{Canonical: "fable", Vendor: "anthropic"}},
\t\t{"pro", Resolved{Canonical: "pro", Vendor: "google"}},
\t\t{"flash", Resolved{Canonical: "flash", Vendor: "google"}},
\t\t{"flash-lite", Resolved{Canonical: "flash-lite", Vendor: "google"}},
\t\t{"flash:high", Resolved{Canonical: "flash", Vendor: "google", Effort: "high"}},
\t}
\tfor _, c := range cases {
\t\tif got := Resolve(c.in, ""); got != c.want {
\t\t\tt.Errorf("Resolve(%q)=%+v want %+v", c.in, got, c.want)
\t\t}
\t}
}

func TestCanonicalFoldsSpellings(t *testing.T) {
\tcases := map[string]string{
\t\t"claude-opus-5-5":              "claude-opus-5.5",
\t\t"":                             Unknown,
\t\t"gpt-6.2-sol.":                 "gpt-6.2-sol",
\t\t"qwen2.5-0.5b-instruct-gguf":   "qwen2.5-0.5b-instruct",
\t}
\tfor in, want := range cases {
\t\tif got := Canonical(in); got != want {
\t\t\tt.Errorf("Canonical(%q)=%q want %q", in, got, want)
\t\t}
\t}
}
'''

PRICING_TEST = '''package tokens

import "testing"

func TestNormalizeModelID(t *testing.T) {
\tcases := map[string]string{
\t\t"claude-opus-4.6":             "claude-opus-4-6",
\t\t"deepseek/deepseek-chat:free": "deepseek-chat",
\t}
\tfor in, want := range cases {
\t\tif got := normalizeModelID(in); got != want {
\t\t\tt.Errorf("normalizeModelID(%q) = %q, want %q", in, got, want)
\t\t}
\t}
}
'''

CONVERT = '''package benchmarks

var knownHarnesses = map[string]bool{"agy": true, "claude": true, "codex": true}
'''


class ParseTest(unittest.TestCase):
    def test_parse_resolve_cases(self):
        cases = chp.parse_resolve_cases(MODELFAMILY_TEST)
        self.assertEqual(len(cases), 9)
        self.assertEqual(cases[0], ("claude-sonnet-5-5", "anthropic", ("claude-sonnet-5.5", "anthropic", "")))
        self.assertEqual(cases[2], ("auto", "unknown", ("auto", "auto", "")))  # Auto/Unknown constants resolve
        self.assertEqual(cases[4], ("fable", "", ("fable", "anthropic", "")))  # alias table rows carry no provider

    def test_parse_canonical_cases(self):
        cases = chp.parse_canonical_cases(MODELFAMILY_TEST)
        self.assertEqual(len(cases), 4)
        self.assertIn(("gpt-6.2-sol.", "gpt-6.2-sol"), cases)  # the fold only this table pins
        self.assertIn(("", "unknown"), cases)  # Unknown constant resolves

    def test_missing_canonical_table(self):
        with self.assertRaises(ValueError):
            chp.parse_canonical_cases("package modelfamily\n")

    def test_missing_canonical_case_table(self):
        src = "func TestCanonicalFoldsSpellings(t *testing.T) {\n\tx := 1\n}\n"
        with self.assertRaisesRegex(ValueError, "case table not found"):
            chp.parse_canonical_cases(src)

    def test_empty_canonical_case_table(self):
        src = "func TestCanonicalFoldsSpellings(t *testing.T) {\n\tcases := map[string]string{\n\t}\n}\n"
        with self.assertRaisesRegex(ValueError, "no cases parsed"):
            chp.parse_canonical_cases(src)

    def test_unhandled_canonical_constant(self):
        src = ("func TestCanonicalFoldsSpellings(t *testing.T) {\n\tcases := map[string]string{\n"
               "\t\t\"x\": Weird,\n\t}\n}\n")
        with self.assertRaisesRegex(ValueError, "unhandled constant"):
            chp.parse_canonical_cases(src)

    def test_canonical_row_without_trailing_comma_is_kept(self):
        src = ("func TestCanonicalFoldsSpellings(t *testing.T) {\n\tcases := map[string]string{\n"
               "\t\t\"a.\": \"a\"\n\t}\n}\n")
        self.assertEqual(chp.parse_canonical_cases(src), [("a.", "a")])

    def test_unrecognized_canonical_row_is_an_error(self):
        src = ("func TestCanonicalFoldsSpellings(t *testing.T) {\n\tcases := map[string]string{\n"
               "\t\t\"a\": \"b\",\n\t\tConstKey: \"c\",\n\t}\n}\n")
        with self.assertRaisesRegex(ValueError, "unrecognized row"):
            chp.parse_canonical_cases(src)

    def test_missing_resolve_table(self):
        with self.assertRaises(ValueError):
            chp.parse_resolve_cases("package modelfamily\n")

    def test_empty_resolve_table_is_not_a_pass(self):
        # A table that moved or emptied must not replay vacuously green.
        src = MODELFAMILY_TEST.replace(
            '\t\t{"claude-sonnet-5-5", "anthropic", Resolved{Canonical: "claude-sonnet-5.5", Vendor: "anthropic"}},\n'
            '\t\t{"openai-codex/gpt-5.6-sol:high", "openai-codex", Resolved{Canonical: "gpt-5.6-sol", Vendor: "openai", Effort: "high"}},\n'
            '\t\t{"auto", "unknown", Resolved{Canonical: Auto, Vendor: Auto}},\n'
            '\t\t{"lemonade/ornith-1.5-35b-a3b-gguf-q6_k", "lemonade", Resolved{Canonical: "ornith-1.5-35b-a3b", Vendor: "lemonade"}},\n', "")
        with self.assertRaisesRegex(ValueError, "TestResolveFoldsRuntimeSpellings"):
            chp.parse_resolve_cases(src)

    def test_empty_alias_table_is_not_a_pass(self):
        src = MODELFAMILY_TEST.replace(
            '\t\t{"fable", Resolved{Canonical: "fable", Vendor: "anthropic"}},\n'
            '\t\t{"pro", Resolved{Canonical: "pro", Vendor: "google"}},\n'
            '\t\t{"flash", Resolved{Canonical: "flash", Vendor: "google"}},\n'
            '\t\t{"flash-lite", Resolved{Canonical: "flash-lite", Vendor: "google"}},\n'
            '\t\t{"flash:high", Resolved{Canonical: "flash", Vendor: "google", Effort: "high"}},\n', "")
        with self.assertRaisesRegex(ValueError, "TestResolveCLIAliasVendor"):
            chp.parse_resolve_cases(src)

    def test_parse_normalize_cases(self):
        cases = chp.parse_normalize_cases(PRICING_TEST)
        self.assertEqual(cases, [("claude-opus-4.6", "claude-opus-4-6"),
                                 ("deepseek/deepseek-chat:free", "deepseek-chat")])

    def test_missing_normalize_table(self):
        with self.assertRaises(ValueError):
            chp.parse_normalize_cases(MODELFAMILY_TEST)

    def test_missing_normalize_case_table(self):
        src = PRICING_TEST.replace("cases := map[string]string{", "cases := otherTable{")
        with self.assertRaisesRegex(ValueError, "case table not found"):
            chp.parse_normalize_cases(src)

    def test_empty_normalize_case_table(self):
        src = PRICING_TEST.replace(
            '\t\t"claude-opus-4.6":             "claude-opus-4-6",\n'
            '\t\t"deepseek/deepseek-chat:free": "deepseek-chat",\n', "")
        with self.assertRaisesRegex(ValueError, "no cases parsed"):
            chp.parse_normalize_cases(src)

    def test_parse_known_harnesses(self):
        self.assertEqual(chp.parse_known_harnesses(CONVERT), {"agy", "claude", "codex"})

    def test_missing_harness_table(self):
        with self.assertRaises(ValueError):
            chp.parse_known_harnesses("package benchmarks\n")

    def test_empty_harness_table(self):
        with self.assertRaisesRegex(ValueError, "no harnesses parsed"):
            chp.parse_known_harnesses("var knownHarnesses = map[string]bool{}\n")

    def test_unhandled_resolved_constant(self):
        with self.assertRaisesRegex(ValueError, "unhandled constant"):
            chp._resolved("Canonical: BucketClaude")

    def test_unhandled_resolved_field(self):
        with self.assertRaisesRegex(ValueError, "unhandled Resolved field"):
            chp._resolved("Tier: \"high\"")


class CompareResolveTest(unittest.TestCase):
    def test_in_sync_except_known_differences(self):
        # The fixture's known rows differ exactly as listed; the rest match.
        self.assertEqual(chp.compare_resolve(chp.parse_resolve_cases(MODELFAMILY_TEST)), [])

    def test_unlisted_mismatch_is_drift(self):
        cases = [("claude-sonnet-5-5", "anthropic", ("claude-sonnet-6", "anthropic", ""))]
        msgs = "\n".join(chp.compare_resolve(cases))
        self.assertIn("resolve ('claude-sonnet-5-5', 'anthropic')", msgs)
        self.assertIn("port=", msgs)

    def test_stale_known_difference_is_drift(self):
        # A listed difference that no longer differs (fixed on either side)
        # must fail, or the list rots into a place to hide drift.
        got = modelid.resolve("fable", "")
        cases = [("fable", "", got)]
        msgs = "\n".join(chp.compare_resolve(cases))
        self.assertIn("known difference ('fable', '') no longer differs", msgs)

    def test_changed_known_difference_is_drift(self):
        cases = [("fable", "", ("fable", "xai", ""))]
        msgs = "\n".join(chp.compare_resolve(cases))
        self.assertIn("known difference ('fable', '') changed", msgs)
        self.assertIn("update the KNOWN_*_DIFFERENCES list", msgs)


# The one real KNOWN_CANONICAL_DIFFERENCES row the MODELFAMILY_TEST fixture carries.
FIXTURE_CANONICAL_KNOWN = {k: v for k, v in chp.KNOWN_CANONICAL_DIFFERENCES.items()
                           if k == ("qwen2.5-0.5b-instruct-gguf",)}


class CompareCanonicalTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(chp, "KNOWN_CANONICAL_DIFFERENCES", FIXTURE_CANONICAL_KNOWN)
        p.start()
        self.addCleanup(p.stop)

    def test_in_sync_except_known_differences(self):
        self.assertEqual(chp.compare_canonical(chp.parse_canonical_cases(MODELFAMILY_TEST)), [])

    def test_trailing_dot_fold_is_ported(self):
        # The fold only TestCanonicalFoldsSpellings pins: the port must agree,
        # and it must not hide in the known-differences list.
        msgs = chp.compare_canonical([("gpt-6.2-sol.", "gpt-6.2-sol")])
        self.assertFalse([m for m in msgs if "gpt-6.2-sol" in m], msgs)
        self.assertNotIn(("gpt-6.2-sol.",), FIXTURE_CANONICAL_KNOWN)
        self.assertNotIn(("gpt-6.2-sol.",), chp.KNOWN_CANONICAL_DIFFERENCES)

    def test_unlisted_mismatch_is_drift(self):
        msgs = "\n".join(chp.compare_canonical([("gpt-6.2-sol.", "gpt-6.2-sol-x")]))
        self.assertIn("canonical ('gpt-6.2-sol.',)", msgs)

    def test_stale_and_changed_known_differences_are_drift(self):
        gguf = "qwen2.5-0.5b-instruct-gguf"
        msgs = "\n".join(chp.compare_canonical([(gguf, gguf)]))
        self.assertIn("known difference ('%s',) no longer differs" % gguf, msgs)
        msgs = "\n".join(chp.compare_canonical([(gguf, "other")]))
        self.assertIn("known difference ('%s',) changed" % gguf, msgs)


class CompareNormalizeTest(unittest.TestCase):
    def test_in_sync(self):
        self.assertEqual(chp.compare_normalize(chp.parse_normalize_cases(PRICING_TEST)), [])

    def test_unlisted_mismatch_is_drift(self):
        msgs = "\n".join(chp.compare_normalize([("claude-opus-4.6", "claude-opus-4-8")]))
        self.assertIn("normalize ('claude-opus-4.6',)", msgs)

    def test_stale_known_difference_is_drift(self):
        with mock.patch.object(chp, "KNOWN_NORMALIZE_DIFFERENCES",
                               {("claude-opus-4.6",): (("claude-opus-4-9",), ("claude-opus-4-6",))}):
            msgs = "\n".join(chp.compare_normalize(chp.parse_normalize_cases(PRICING_TEST)))
        self.assertIn("known difference ('claude-opus-4.6',) no longer differs", msgs)

    def test_changed_known_difference_is_drift(self):
        with mock.patch.object(chp, "KNOWN_NORMALIZE_DIFFERENCES",
                               {("claude-opus-4.6",): (("claude-opus-4-9",), ("claude-opus-4-6",))}):
            msgs = "\n".join(chp.compare_normalize([("claude-opus-4.6", "claude-opus-4-8")]))
        self.assertIn("known difference ('claude-opus-4.6',) changed", msgs)


class CompareHarnessesTest(unittest.TestCase):
    def test_in_sync(self):
        self.assertEqual(chp.compare_harnesses({"a", "b"}, {"a", "b"}, {"a", "b"}), [])

    def test_each_direction_is_drift(self):
        msgs = "\n".join(chp.compare_harnesses({"a", "new"}, {"a", "old"}, {"a", "z"}))
        self.assertIn("harness 'new' is in hive convert.go but missing from the schema enum", msgs)
        self.assertIn("harness 'old' is in the schema enum but not in hive convert.go", msgs)
        self.assertIn("harness 'new' is in hive convert.go but missing from convert-evidence.py HARNESSES", msgs)
        self.assertIn("harness 'z' is in convert-evidence.py HARNESSES but not in hive convert.go", msgs)


class PortsMatchRepoTest(unittest.TestCase):
    """The real ports against the real repo lists: the harness copies the gate
    diffs (schema enum, converter set) are in sync today, and every entry of
    the known-differences lists replays a real divergence of the ports."""

    def test_harness_copies_in_sync(self):
        enum, converter = chp.load_harness_copies()
        self.assertEqual(enum, converter)
        self.assertIn("claude", enum)

    def test_known_canonical_differences_replay(self):
        for (raw,), ((want,), (got,)) in chp.KNOWN_CANONICAL_DIFFERENCES.items():
            with self.subTest(raw=raw):
                self.assertEqual(modelid.resolve(raw, "")[0], got,
                                 "KNOWN_CANONICAL_DIFFERENCES port side is stale")
                self.assertNotEqual(got, want)

    def test_known_resolve_differences_replay(self):
        for (raw, provider), (want, got) in chp.KNOWN_RESOLVE_DIFFERENCES.items():
            with self.subTest(raw=raw):
                self.assertEqual(modelid.resolve(raw, provider), got,
                                 "KNOWN_RESOLVE_DIFFERENCES port side is stale")
                self.assertNotEqual(modelid.resolve(raw, provider), want)


class FetchGuardTest(unittest.TestCase):
    def test_rejects_non_github_source(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            chp.fetch("https://attacker.example/convert.go")

    def test_rejects_non_https_scheme(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            chp.fetch("http://github.com/hivecommons/hive/blob/v6/convert.go")

    def test_rejects_internal_metadata_host(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            chp.fetch("https://169.254.169.254/latest/meta-data/")

    def test_raw_url_rewrites_blob_urls(self):
        self.assertEqual(chp.raw_url("https://github.com/o/r/blob/v6/p.go"),
                         "https://raw.githubusercontent.com/o/r/v6/p.go")
        self.assertEqual(chp.raw_url("https://raw.githubusercontent.com/o/r/v6/p.go"),
                         "https://raw.githubusercontent.com/o/r/v6/p.go")

    def test_fetch_reads_the_source(self):
        # urlopen is patched on urllib.request itself: the guarded fetch the
        # checker uses now lives in fetchlib (scripts/fetchlib.py, #238).
        with mock.patch("urllib.request.urlopen") as u:
            u.return_value.__enter__.return_value.read.return_value = b"package x"
            self.assertEqual(chp.fetch("https://github.com/o/r/blob/v1/p.go"), "package x")
            self.assertEqual(u.call_args[0][0], "https://raw.githubusercontent.com/o/r/v1/p.go")


class MainTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.mf = os.path.join(d, "modelfamily_test.go")
        self.pt = os.path.join(d, "pricing_test.go")
        self.cv = os.path.join(d, "convert.go")
        for path, text in ((self.mf, MODELFAMILY_TEST), (self.pt, PRICING_TEST), (self.cv, CONVERT)):
            with open(path, "w") as f:
                f.write(text)

    def run_main(self, flags, **paths):
        argv = ["--modelfamily-test", paths.get("mf", self.mf),
                "--pricing-test", paths.get("pt", self.pt),
                "--convert", paths.get("cv", self.cv)] + flags
        out = io.StringIO()
        # The fixture hive sources carry three harnesses and the six known
        # resolver differences; the repo-side harness lists are pinned to
        # match, so the fixture replays green.
        with contextlib.redirect_stdout(out), \
                mock.patch.object(chp, "KNOWN_CANONICAL_DIFFERENCES", FIXTURE_CANONICAL_KNOWN), \
                mock.patch.object(chp, "load_harness_copies",
                                  return_value=({"agy", "claude", "codex"}, {"agy", "claude", "codex"})):
            code = chp.main(argv)
        return code, out.getvalue()

    def test_in_sync_exit_codes_and_summary(self):
        for flags in ([], ["--fail"], ["--fail-on-drift"]):
            with self.subTest(flags=flags):
                code, out = self.run_main(flags)
                self.assertEqual(code, 0)
                self.assertIn("hive ports match (9 resolver cases, 4 canonical cases, 2 normalizer cases, 3 harnesses)", out)

    def test_drift_exit_codes(self):
        # A harness hive has that neither repo list carries: unlisted drift.
        with open(self.cv, "w") as f:
            f.write(CONVERT.replace('"codex": true', '"codex": true, "newthing": true'))
        self.assertEqual(self.run_main([])[0], 0)
        self.assertEqual(self.run_main(["--fail"])[0], 1)
        code, out = self.run_main(["--fail-on-drift"])
        self.assertEqual(code, 1)
        self.assertIn("harness 'newthing' is in hive convert.go but missing", out)

    def test_fail_on_drift_ignores_transient_fetch_failure(self):
        # The nightly alert keys on this exit code: drift must trip it, an
        # unreadable source must not (it stays a ::warning:: line).
        err = urllib.error.HTTPError("u", 503, "x", {}, None)
        with mock.patch.object(chp, "fetch", side_effect=err), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(chp.main(["--fail-on-drift"]), 0)
        self.assertIn("could not run", out.getvalue())

    def test_fail_on_drift_fails_when_check_can_never_run(self):
        # A moved source file or renamed table will not heal by itself; exit 0
        # would leave the nightly alert off for good and close an open issue.
        for code in (404, 410):
            err = urllib.error.HTTPError("u", code, "x", {}, None)
            with self.subTest(code=code), mock.patch.object(chp, "fetch", side_effect=err), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(chp.main(["--fail-on-drift"]), 1)
        empty = os.path.join(os.path.dirname(self.mf), "empty.go")
        with open(empty, "w") as f:
            f.write("package modelfamily\n")
        self.assertEqual(self.run_main(["--fail-on-drift"], mf=empty)[0], 1)
        self.assertEqual(self.run_main([], mf=empty)[0], 0)
        self.assertEqual(self.run_main(["--fail"], mf=empty)[0], 1)

    def test_fail_exits_1_on_transient_fetch_failure(self):
        err = urllib.error.HTTPError("u", 503, "x", {}, None)
        with mock.patch.object(chp, "fetch", side_effect=err), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(chp.main(["--fail"]), 1)

    def test_fetch_path_reads_all_three_sources(self):
        sources = [MODELFAMILY_TEST, PRICING_TEST, CONVERT]

        def fake_fetch(url):
            return sources.pop(0)
        with mock.patch.object(chp, "fetch", side_effect=fake_fetch), \
                mock.patch.object(chp, "KNOWN_CANONICAL_DIFFERENCES", FIXTURE_CANONICAL_KNOWN), \
                mock.patch.object(chp, "load_harness_copies",
                                  return_value=({"agy", "claude", "codex"}, {"agy", "claude", "codex"})), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(chp.main([]), 0)
        self.assertIn("hive ports match", out.getvalue())


if __name__ == "__main__":
    unittest.main()
