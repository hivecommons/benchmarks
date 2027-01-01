import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import costlib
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

const (
	costKindIssue = "issue"
	costKindPR    = "pr"
)
'''

# TestCostRefsSpellBothForms, minimized: the fixture that pins how the
# launch log keys spend to PRs. Its want table replays green through
# convert-evidence.py's cost_refs.
CONVERT_TEST = '''package benchmarks

import "testing"

func TestCostRefsSpellBothForms(t *testing.T) {
	b := &evidence.Bundle{Repo: "o/r", Number: 5, IssueClosures: []evidence.IssueClosure{{Issue: 3}}}
	got := authorCostRefs(b)
	want := []CostRef{{"o/r#5", "issue"}, {"r#5", "issue"}, {"o/r#3", "issue"}, {"r#3", "issue"}}
	if len(got) != len(want) {
		t.Fatalf("refs %v", got)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("ref %d = %v want %v", i, got[i], want[i])
		}
	}
}
'''

# Minimized hive bundle schema (src/pkg/evidence/schema/v1.json): every
# path convert-evidence.py's BUNDLE_FIELDS declares, plus author.login,
# which the converter must ignore. $defs exercise the ref resolution.
def _obj(props):
    return {"type": "object", "properties": props}


def _str():
    return {"type": "string"}


BUNDLE_SCHEMA = _obj({
    "repo": _str(), "number": {"type": "integer"}, "created_at": _str(), "updated_at": _str(),
    "head_sha": _str(),
    "author": _obj({"kind": _str(), "model": _str(), "agent": _str(), "backend": _str(), "login": _str()}),
    "ci": _obj({"status": _str()}),
    "merge": _obj({"opened_at": _str(), "at": _str(), "method": _str()}),
    "outcome": _obj({"state": _str(), "merged_at": _str(), "closed_at": _str()}),
    "backfill": _obj({"state": _str(), "closed_at": _str()}),
    "verdicts": {"type": "array", "items": {"$ref": "#/$defs/verdict"}},
    "human_actions": {"type": "array"},
    "reverted_by": {"type": "array"},
    "followed_up_by": {"type": "array"},
    "issue_reopens": {"type": "array"},
    "issue_closures": {"type": "array", "items": {"$ref": "#/$defs/issue_closure"}},
    "policy": _obj({"acmm_level": {"type": "integer"}}),
    "sentinel": {"type": "array"},
})
BUNDLE_SCHEMA["$defs"] = {
    "verdict": _obj({"verdict": _str(), "confidence": {"type": "number"}, "model": _str(), "backend": _str()}),
    "issue_closure": _obj({"repo": _str(), "issue": {"type": "integer"}}),
}

# Minimized hive launch-cost store writer sources: the structs
# costlib.LAUNCH_STORE_SHAPE is pinned against, each carrying the declared
# keys plus fields the index does not read (which must not be drift).
LAUNCH_COLLECTOR = '''package collect

type persistedLaunchCost struct {
	Snapshot     LaunchCostResponse              `json:"snapshot"`
	CollectedAt  time.Time                       `json:"collected_at"`
	DailyRollup  []LaunchCostDailyRollup         `json:"daily_rollup,omitempty"`
	LiveLaunches map[string]launchCostLiveLaunch `json:"live_launches,omitempty"`
}
'''

LAUNCH_JOIN = '''package collect

type LaunchCostResponse struct {
	Ready          bool              `json:"ready"`
	ByLaunch       []LaunchCostEntry `json:"by_launch"`
	PriceTableDate string            `json:"price_table_date"`
}

type LaunchCostEntry struct {
	Agent       string             `json:"agent"`
	Refs        []tokens.LaunchRef `json:"refs"`
	Input       int64              `json:"input"`
	Output      int64              `json:"output"`
	CacheRead   int64              `json:"cache_read"`
	CacheCreate int64              `json:"cache_create"`
}
'''

LAUNCH_ROLLUP = '''package collect

type LaunchCostDailyRollup struct {
	Day   string                `json:"day"`
	ByRef []LaunchCostRollupRef `json:"by_ref"`
}

type LaunchCostRollupRef struct {
	Ref      string  `json:"ref"`
	Kind     string  `json:"kind"`
	Launches int     `json:"launches"`
	ShareUSD float64 `json:"share_usd"`
}

type launchCostLiveLaunch struct {
	Day      string             `json:"day"`
	Refs     []tokens.LaunchRef `json:"refs"`
	ShareUSD float64            `json:"share_usd"`
}
'''

LAUNCH_LOG = '''package tokens

type LaunchRef struct {
	Ref     string `json:"ref"`
	Kind    string `json:"kind"`
	Repo    string `json:"repo,omitempty"`
	Number  int    `json:"number,omitempty"`
	HeadSHA string `json:"head_sha,omitempty"`
}
'''


def store_keys(**over):
    """{path: Go struct tags} from the fixture writer sources, matching the
    shape STORE_STRUCTS maps; a kwarg replaces one source's text."""
    srcs = {"collector": LAUNCH_COLLECTOR, "join": LAUNCH_JOIN,
            "rollup": LAUNCH_ROLLUP, "launch": LAUNCH_LOG}
    srcs.update(over)
    return dict((path, chp.parse_go_struct_keys(srcs[src], struct))
                for path, (src, struct) in chp.STORE_STRUCTS.items())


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

    def test_parse_cost_kinds(self):
        self.assertEqual(chp.parse_cost_kinds(CONVERT), {"issue": "issue", "pr": "pr"})

    def test_missing_cost_kinds(self):
        with self.assertRaisesRegex(ValueError, "costKind constants not found"):
            chp.parse_cost_kinds("package benchmarks\n")

    def test_parse_cost_ref_cases(self):
        repo, number, issue, want = chp.parse_cost_ref_cases(CONVERT_TEST)
        self.assertEqual((repo, number, issue), ("o/r", 5, 3))
        self.assertEqual(want, {"o/r#5": "issue", "r#5": "issue", "o/r#3": "issue", "r#3": "issue"})

    def test_missing_cost_ref_fixture(self):
        with self.assertRaisesRegex(ValueError, "TestCostRefsSpellBothForms"):
            chp.parse_cost_ref_cases("package benchmarks\n")

    def test_cost_ref_fixture_bundle_not_found(self):
        # The function moved or its bundle literal changed shape: the parser
        # must say so, not replay a stale table.
        src = CONVERT_TEST.replace(
            '\tb := &evidence.Bundle{Repo: "o/r", Number: 5, IssueClosures: []evidence.IssueClosure{{Issue: 3}}}\n', "")
        with self.assertRaisesRegex(ValueError, "cost-ref fixture bundle not found"):
            chp.parse_cost_ref_cases(src)

    def test_missing_cost_ref_want_table(self):
        src = CONVERT_TEST.replace(
            '\twant := []CostRef{{"o/r#5", "issue"}, {"r#5", "issue"}, {"o/r#3", "issue"}, {"r#3", "issue"}}\n', "")
        with self.assertRaisesRegex(ValueError, "want table not found"):
            chp.parse_cost_ref_cases(src)

    def test_empty_cost_ref_want_table(self):
        src = CONVERT_TEST.replace(
            '\twant := []CostRef{{"o/r#5", "issue"}, {"r#5", "issue"}, {"o/r#3", "issue"}, {"r#3", "issue"}}\n',
            '\twant := []CostRef{}\n')
        with self.assertRaisesRegex(ValueError, "no cost refs parsed"):
            chp.parse_cost_ref_cases(src)

    def test_parse_go_struct_keys_ignores_comments(self):
        src = 'package x\n\ntype S struct {\n\t// json:"decoy" is a comment\n\tA string `json:"a"`\n}\n'
        self.assertEqual(chp.parse_go_struct_keys(src, "S"), {"a"})

    def test_missing_struct(self):
        with self.assertRaisesRegex(ValueError, "struct S not found"):
            chp.parse_go_struct_keys("package x\n", "S")

    def test_struct_without_tags(self):
        src = "package x\n\ntype S struct {\n\tA string\n}\n"
        with self.assertRaisesRegex(ValueError, "no json tags parsed"):
            chp.parse_go_struct_keys(src, "S")

    def test_parse_bundle_paths(self):
        paths = chp.parse_bundle_paths(json.dumps(BUNDLE_SCHEMA))
        for want in ("repo", "author.model", "merge.opened_at", "verdicts[].verdict",
                     "verdicts[].confidence", "issue_closures[].repo", "policy.acmm_level",
                     "backfill.closed_at"):
            self.assertIn(want, paths)

    def test_bundle_schema_without_properties(self):
        with self.assertRaisesRegex(ValueError, "no properties"):
            chp.parse_bundle_paths("{}")

    def test_bundle_schema_with_dangling_ref(self):
        bad = dict(BUNDLE_SCHEMA)
        bad["$defs"] = {}
        with self.assertRaisesRegex(ValueError, "does not resolve"):
            chp.parse_bundle_paths(json.dumps(bad))

    def test_bundle_schema_recursive_ref_terminates(self):
        schema = _obj({"a": {"type": "array", "items": {"$ref": "#/$defs/recursive"}}})
        schema["$defs"] = {"recursive": _obj({"child": {"$ref": "#/$defs/recursive"}, "leaf": _str()})}
        paths = chp.parse_bundle_paths(json.dumps(schema))
        self.assertIn("a[].leaf", paths)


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


class CompareLaunchStoreTest(unittest.TestCase):
    def test_in_sync_with_extra_go_fields(self):
        # The fixture writer structs carry fields the index does not read
        # (collected_at, day, head_sha...); only the declared keys matter.
        self.assertEqual(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys()), [])

    def test_renamed_key_is_drift(self):
        src = LAUNCH_ROLLUP.replace('ShareUSD float64 `json:"share_usd"`', 'ShareUSD float64 `json:"share"`')
        msgs = "\n".join(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys(rollup=src)))
        self.assertIn("store key 'share_usd' at 'daily_rollup[].by_ref[]' is missing from hive's "
                      "LaunchCostRollupRef", msgs)

    def test_unmapped_shape_path_is_drift(self):
        shape = dict(costlib.LAUNCH_STORE_SHAPE, extra_path=("ref",))
        msgs = "\n".join(chp.compare_launch_store(shape, store_keys()))
        self.assertIn("store shape path 'extra_path' has no Go struct mapped in STORE_STRUCTS", msgs)

    def test_mapping_without_shape_entry_is_drift(self):
        # A STORE_STRUCTS row whose shape path costlib stopped declaring
        # would silently stop being pinned.
        with mock.patch.dict(chp.STORE_STRUCTS, {"gone": ("rollup", "LaunchCostDailyRollup")}):
            msgs = "\n".join(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys()))
        self.assertIn("STORE_STRUCTS maps 'gone' but costlib.LAUNCH_STORE_SHAPE does not declare it", msgs)

    def test_stale_known_difference_is_drift(self):
        # A listed divergence that no longer differs must fail, or the list
        # rots into a place to hide drift.
        with mock.patch.object(chp, "KNOWN_STORE_DIFFERENCES",
                               {("daily_rollup[].by_ref[]", "share_usd"): "share_usd"}):
            msgs = "\n".join(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys()))
        self.assertIn("store known difference ('daily_rollup[].by_ref[]', 'share_usd') no longer differs", msgs)

    def test_stale_known_difference_for_undeclared_key_is_drift(self):
        # A listed divergence whose repo-side key was removed from
        # LAUNCH_STORE_SHAPE no longer differs either; the listed keys are
        # folded into the iterated universe so it cannot rot unseen.
        with mock.patch.object(chp, "KNOWN_STORE_DIFFERENCES",
                               {("daily_rollup[].by_ref[]", "gone_key"): "share"}):
            msgs = "\n".join(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys()))
        self.assertIn("store known difference ('daily_rollup[].by_ref[]', 'gone_key') no longer differs", msgs)

    def test_stale_known_difference_for_undeclared_path_is_drift(self):
        # Same for a whole path costlib stopped declaring.
        with mock.patch.object(chp, "KNOWN_STORE_DIFFERENCES", {("gone_path", "ref"): "ref"}):
            msgs = "\n".join(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys()))
        self.assertIn("store known difference ('gone_path', 'ref') no longer differs", msgs)

    def test_listed_difference_holds(self):
        src = LAUNCH_ROLLUP.replace('ShareUSD float64 `json:"share_usd"`', 'ShareUSD float64 `json:"share"`')
        with mock.patch.object(chp, "KNOWN_STORE_DIFFERENCES",
                               {("daily_rollup[].by_ref[]", "share_usd"): "share"}):
            self.assertEqual(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys(rollup=src)), [])

    def test_changed_known_difference_is_drift(self):
        src = LAUNCH_ROLLUP.replace('ShareUSD float64 `json:"share_usd"`', 'ShareUSD float64 `json:"other"`')
        with mock.patch.object(chp, "KNOWN_STORE_DIFFERENCES",
                               {("daily_rollup[].by_ref[]", "share_usd"): "share"}):
            msgs = "\n".join(chp.compare_launch_store(costlib.LAUNCH_STORE_SHAPE, store_keys(rollup=src)))
        self.assertIn("store known difference ('daily_rollup[].by_ref[]', 'share_usd') changed", msgs)
        self.assertIn("update the KNOWN_*_DIFFERENCES list", msgs)


class CompareBundleFieldsTest(unittest.TestCase):
    def test_in_sync(self):
        paths = chp.parse_bundle_paths(json.dumps(BUNDLE_SCHEMA))
        self.assertEqual(chp.compare_bundle_fields(chp.load_converter().BUNDLE_FIELDS, paths), [])

    def test_renamed_field_is_drift(self):
        schema = json.loads(json.dumps(BUNDLE_SCHEMA))
        del schema["properties"]["merge"]["properties"]["opened_at"]
        paths = chp.parse_bundle_paths(json.dumps(schema))
        msgs = "\n".join(chp.compare_bundle_fields(chp.load_converter().BUNDLE_FIELDS, paths))
        self.assertIn("bundle field 'merge.opened_at' is not in hive's bundle schema", msgs)

    def test_stale_known_difference_is_drift(self):
        paths = chp.parse_bundle_paths(json.dumps(BUNDLE_SCHEMA))
        with mock.patch.object(chp, "KNOWN_BUNDLE_DIFFERENCES", {"merge.at": "merge.at"}):
            msgs = "\n".join(chp.compare_bundle_fields(chp.load_converter().BUNDLE_FIELDS, paths))
        self.assertIn("bundle known difference 'merge.at' no longer differs", msgs)

    def test_stale_known_difference_for_undeclared_field_is_drift(self):
        # A listed divergence whose repo-side field was removed from
        # BUNDLE_FIELDS no longer differs either; the listed fields are
        # folded into the iterated universe so it cannot rot unseen.
        paths = chp.parse_bundle_paths(json.dumps(BUNDLE_SCHEMA))
        with mock.patch.object(chp, "KNOWN_BUNDLE_DIFFERENCES", {"merge.gone": "merge.at"}):
            msgs = "\n".join(chp.compare_bundle_fields(chp.load_converter().BUNDLE_FIELDS, paths))
        self.assertIn("bundle known difference 'merge.gone' no longer differs", msgs)

    def test_listed_difference_holds_and_changed_fails(self):
        # hive renames merge.at to merge.merged_time and the port has not
        # caught up: the divergence is listed and holds; a listed path hive
        # no longer spells is drift.
        schema = json.loads(json.dumps(BUNDLE_SCHEMA))
        props = schema["properties"]["merge"]["properties"]
        props["merged_time"] = props.pop("at")
        renamed = chp.parse_bundle_paths(json.dumps(schema))
        with mock.patch.object(chp, "KNOWN_BUNDLE_DIFFERENCES", {"merge.at": "merge.merged_time"}):
            self.assertEqual(chp.compare_bundle_fields(chp.load_converter().BUNDLE_FIELDS, renamed), [])
        with mock.patch.object(chp, "KNOWN_BUNDLE_DIFFERENCES", {"merge.at": "merge.gone"}):
            msgs = "\n".join(chp.compare_bundle_fields(chp.load_converter().BUNDLE_FIELDS, renamed))
        self.assertIn("bundle known difference 'merge.at' changed", msgs)


class CompareCostRefsTest(unittest.TestCase):
    CASE = chp.parse_cost_ref_cases(CONVERT_TEST)
    KINDS = {"issue": "issue", "pr": "pr"}
    # hive stops spelling the short form: the port still emits it.
    NO_SHORT = ("o/r", 5, 3, {"o/r#5": "issue", "o/r#3": "issue"})

    def test_in_sync(self):
        ce = chp.load_converter()
        self.assertEqual(chp.compare_cost_refs(self.CASE, self.KINDS, ce.cost_refs), [])

    def test_kind_drift_is_drift(self):
        # hive renames a kind value: the fixture table follows, the port
        # does not.
        ce = chp.load_converter()
        case = ("o/r", 5, 3, {"o/r#5": "task", "r#5": "task", "o/r#3": "task", "r#3": "task"})
        msgs = "\n".join(chp.compare_cost_refs(case, {"issue": "task", "pr": "pull"}, ce.cost_refs))
        self.assertIn("cost ref author 'o/r#5': hive kind='task' port kind='issue'", msgs)
        self.assertIn("cost ref reviewer 'o/r#5': hive kind='pull' port kind='pr'", msgs)

    def test_spelling_drift_is_drift(self):
        ce = chp.load_converter()
        msgs = "\n".join(chp.compare_cost_refs(self.NO_SHORT, self.KINDS, ce.cost_refs))
        self.assertIn("cost ref author 'r#5': hive kind=None port kind='issue'", msgs)
        self.assertIn("cost ref author 'r#3': hive kind=None port kind='issue'", msgs)

    def test_stale_known_difference_is_drift(self):
        ce = chp.load_converter()
        with mock.patch.object(chp, "KNOWN_COST_REF_DIFFERENCES",
                               {("author", "r#5"): ("issue", "issue")}):
            msgs = "\n".join(chp.compare_cost_refs(self.CASE, self.KINDS, ce.cost_refs))
        self.assertIn("cost ref known difference ('author', 'r#5') no longer differs", msgs)

    def test_changed_known_difference_is_drift(self):
        ce = chp.load_converter()
        with mock.patch.object(chp, "KNOWN_COST_REF_DIFFERENCES",
                               {("author", "r#5"): ("task", "issue")}):
            msgs = "\n".join(chp.compare_cost_refs(self.NO_SHORT, self.KINDS, ce.cost_refs))
        self.assertIn("cost ref known difference ('author', 'r#5') changed", msgs)
        self.assertIn("update the KNOWN_*_DIFFERENCES list", msgs)

    def test_listed_difference_holds(self):
        # Every diverging ref is listed exactly as it differs: silent.
        ce = chp.load_converter()
        with mock.patch.object(chp, "KNOWN_COST_REF_DIFFERENCES",
                               {("author", "r#5"): (None, "issue"), ("author", "r#3"): (None, "issue"),
                                ("reviewer", "r#5"): (None, "pr")}):
            self.assertEqual(chp.compare_cost_refs(self.NO_SHORT, self.KINDS, ce.cost_refs), [])


class PortsMatchRepoTest(unittest.TestCase):
    """The real ports against the real repo lists: the harness copies the gate
    diffs (schema enum, converter set) are in sync today, and every entry of
    the known-differences lists replays a real divergence of the ports."""

    def test_harness_copies_in_sync(self):
        enum, converter = chp.load_harness_copies()
        self.assertEqual(enum, converter)
        self.assertIn("claude", enum)

    def test_load_converter_runs_the_script_once(self):
        # main() needs the module twice (the harness list, then the bundle
        # and cost-ref contracts); the load is cached, so repeated calls
        # return the same module instead of re-executing the script.
        with mock.patch.object(chp, "_CONVERTER", None):
            self.assertIs(chp.load_converter(), chp.load_converter())

    def test_store_shape_is_fully_mapped(self):
        # Every section costlib declares has a Go struct to be pinned against,
        # and no mapping points at a section costlib stopped declaring.
        self.assertEqual(set(costlib.LAUNCH_STORE_SHAPE), set(chp.STORE_STRUCTS))

    def test_bundle_fields_are_covered_by_the_fixture_schema(self):
        # The BUNDLE_SCHEMA fixture above must carry every path the real
        # converter declares, or the MainTest replays below would pass
        # vacuously — and BUNDLE_FIELDS must name real bundle paths only.
        paths = chp.parse_bundle_paths(json.dumps(BUNDLE_SCHEMA))
        fields = chp.load_converter().BUNDLE_FIELDS
        self.assertLessEqual(set(fields), paths)
        self.assertEqual(len(fields), len(set(fields)))
        self.assertIn("merge.opened_at", fields)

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
        self.ct = os.path.join(d, "convert_test.go")
        self.bs = os.path.join(d, "v1.json")
        self.sc = os.path.join(d, "launch_cost_collector.go")
        self.sj = os.path.join(d, "launch_cost.go")
        self.sr = os.path.join(d, "launch_cost_rollup.go")
        self.sl = os.path.join(d, "launch.go")
        for path, text in ((self.mf, MODELFAMILY_TEST), (self.pt, PRICING_TEST), (self.cv, CONVERT),
                           (self.ct, CONVERT_TEST), (self.bs, json.dumps(BUNDLE_SCHEMA)),
                           (self.sc, LAUNCH_COLLECTOR), (self.sj, LAUNCH_JOIN),
                           (self.sr, LAUNCH_ROLLUP), (self.sl, LAUNCH_LOG)):
            with open(path, "w") as f:
                f.write(text)

    def run_main(self, flags, **paths):
        argv = ["--modelfamily-test", paths.get("mf", self.mf),
                "--pricing-test", paths.get("pt", self.pt),
                "--convert", paths.get("cv", self.cv),
                "--convert-test", paths.get("ct", self.ct),
                "--bundle-schema", paths.get("bs", self.bs),
                "--store-collector", paths.get("sc", self.sc),
                "--store-join", paths.get("sj", self.sj),
                "--store-rollup", paths.get("sr", self.sr),
                "--store-launch", paths.get("sl", self.sl)] + flags
        out = io.StringIO()
        # The fixture hive sources carry three harnesses and the six known
        # resolver differences; the repo-side harness lists are pinned to
        # match, so the fixture replays green. load_converter is not mocked:
        # the real convert-evidence.py's BUNDLE_FIELDS and cost_refs replay
        # against the fixture schema and cost-ref table.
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
                self.assertIn("hive ports match (9 resolver cases, 4 canonical cases, 2 normalizer cases, "
                              "3 harnesses, 19 store keys, 38 bundle fields, 4 cost refs)", out)

    def test_drift_exit_codes(self):
        # A harness hive has that neither repo list carries: unlisted drift.
        with open(self.cv, "w") as f:
            f.write(CONVERT.replace('"codex": true', '"codex": true, "newthing": true'))
        self.assertEqual(self.run_main([])[0], 0)
        self.assertEqual(self.run_main(["--fail"])[0], 1)
        code, out = self.run_main(["--fail-on-drift"])
        self.assertEqual(code, 1)
        self.assertIn("harness 'newthing' is in hive convert.go but missing", out)

    def test_store_key_drift_exit_codes(self):
        # A launch-cost store key hive renamed: unlisted drift, same shape as
        # the harness case (#275).
        with open(self.sr, "w") as f:
            f.write(LAUNCH_ROLLUP.replace('ShareUSD float64 `json:"share_usd"`', 'ShareUSD float64 `json:"share"`'))
        self.assertEqual(self.run_main([])[0], 0)
        code, out = self.run_main(["--fail-on-drift"])
        self.assertEqual(code, 1)
        self.assertIn("store key 'share_usd' at 'daily_rollup[].by_ref[]' is missing from hive's "
                      "LaunchCostRollupRef", out)

    def test_bundle_field_drift_exit_codes(self):
        # A bundle field hive renamed: unlisted drift (#275).
        schema = json.loads(json.dumps(BUNDLE_SCHEMA))
        del schema["properties"]["verdicts"]["items"]["$ref"]
        schema["properties"]["verdicts"]["items"] = {"type": "object", "properties": {
            "verdict": {"type": "string"}, "model": {"type": "string"}, "backend": {"type": "string"}}}
        with open(self.bs, "w") as f:
            json.dump(schema, f)
        code, out = self.run_main(["--fail-on-drift"])
        self.assertEqual(code, 1)
        self.assertIn("bundle field 'verdicts[].confidence' is not in hive's bundle schema", out)

    def test_cost_ref_drift_exit_codes(self):
        # A cost-ref spelling hive changed: unlisted drift (#275).
        with open(self.ct, "w") as f:
            f.write(CONVERT_TEST.replace('{"r#5", "issue"}', '{"r#5", "task"}'))
        code, out = self.run_main(["--fail-on-drift"])
        self.assertEqual(code, 1)
        self.assertIn("cost ref author 'r#5': hive kind='task' port kind='issue'", out)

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
        # A store source gone the same way: the whole check must say so, not
        # skip the store comparison.
        code, out = self.run_main([], sr="nonexistent.go")
        self.assertEqual(code, 0)
        self.assertIn("could not run", out)
        self.assertEqual(self.run_main(["--fail"], sr="nonexistent.go")[0], 1)

    def test_fail_exits_1_on_transient_fetch_failure(self):
        err = urllib.error.HTTPError("u", 503, "x", {}, None)
        with mock.patch.object(chp, "fetch", side_effect=err), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(chp.main(["--fail"]), 1)

    def test_fetch_path_reads_all_sources(self):
        sources = [MODELFAMILY_TEST, PRICING_TEST, CONVERT, CONVERT_TEST, json.dumps(BUNDLE_SCHEMA),
                   LAUNCH_COLLECTOR, LAUNCH_JOIN, LAUNCH_ROLLUP, LAUNCH_LOG]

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
