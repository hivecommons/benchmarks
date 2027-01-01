#!/usr/bin/env python3
"""Compare the Python ports of hive's Go logic against hive's own tests.

scripts/modelid.py (port of hive src/pkg/modelfamily.Resolve),
scripts/costlib.py normalize_model (port of hive src/pkg/tokens/pricing.go
normalizeModelID) and the harness-id lists are hand-maintained copies kept in
step only by discipline (#183). This check fetches hive's own Go test tables
and harness list, replays every case through the ports and reports
mismatches, so a folding rule or family added in hive fails here instead of
silently splitting a model's index row or cost median, or a new harness
stopping the Pages build (#156).

The gate also covers the three data contracts the #183 comparisons miss
(#275), each hand-parsed here with no mechanical tie to the owner until now:

* the evidence-bundle field names convert-evidence.py reads
  (BUNDLE_FIELDS), pinned against hive's own bundle schema
  (src/pkg/evidence/schema/v1.json);
* the launch-cost store's sections and keys (costlib.LAUNCH_STORE_SHAPE),
  pinned against the Go structs that write the store
  (pkg/dashboard/collect/launch_cost*.go, pkg/tokens/launch.go), the way
  check-pricing-drift.py parses pricing.go;
* the cost-ref spelling — how hive's launch log keys spend to PRs —
  replayed from hive's own TestCostRefsSpellBothForms fixture through
  convert-evidence.py's cost_refs, together with the costKind constants
  convert.go stamps the refs with.

Warn-only by default (exit 0, GitHub ::warning:: lines); pass --fail to exit
1 on drift. Network errors are warnings unless --fail. --fail-on-drift exits
1 on drift, so a scheduled alert does not fire on a transient fetch failure.
It also exits 1 when the check can never succeed as configured (source gone,
test table unreadable): exit 0 there would disable the alert without anyone
noticing.

Differences the ports legitimately carry are listed in KNOWN_RESOLVE_DIFFERENCES,
KNOWN_CANONICAL_DIFFERENCES, KNOWN_NORMALIZE_DIFFERENCES,
KNOWN_STORE_DIFFERENCES, KNOWN_BUNDLE_DIFFERENCES and
KNOWN_COST_REF_DIFFERENCES (the style of scripts/test_normalizers_agree.py):
an unlisted mismatch is drift, a listed difference that no longer differs is
drift, and a listed difference whose value changed is drift, so the lists
cannot rot into a place to hide drift.

Usage: check-hive-ports-drift.py [--fail | --fail-on-drift]
       [--modelfamily-test PATH] [--pricing-test PATH] [--convert PATH]
       [--convert-test PATH] [--bundle-schema PATH]
       [--store-collector PATH] [--store-join PATH]
       [--store-rollup PATH] [--store-launch PATH]

Stdlib only.
"""
import argparse
import importlib.util
import json
import os
import re
import sys
import urllib.error

import costlib
import modelid
from fetchlib import fetch, raw_url

SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "..", "schema", "result.schema.json")
CONVERTER_PATH = os.path.join(os.path.dirname(__file__), "convert-evidence.py")
# The hive sources this check reads. Like the "source" field of
# schema/pricing.json they are repo content, editable by any PR; fetch()
# only ever fetches them from GitHub to avoid SSRF (scripts/fetchlib.py,
# shared with the pricing drift check).
HIVE_REPO = "hivecommons/hive"
HIVE_REF = "v6"
MODEL_FAMILY_TEST_URL = "https://github.com/%s/blob/%s/src/pkg/modelfamily/modelfamily_test.go" % (HIVE_REPO, HIVE_REF)
PRICING_TEST_URL = "https://github.com/%s/blob/%s/src/pkg/tokens/pricing_test.go" % (HIVE_REPO, HIVE_REF)
CONVERT_URL = "https://github.com/%s/blob/%s/src/pkg/evidence/benchmarks/convert.go" % (HIVE_REPO, HIVE_REF)
CONVERT_TEST_URL = "https://github.com/%s/blob/%s/src/pkg/evidence/benchmarks/convert_test.go" % (HIVE_REPO, HIVE_REF)
BUNDLE_SCHEMA_URL = "https://github.com/%s/blob/%s/src/pkg/evidence/schema/v1.json" % (HIVE_REPO, HIVE_REF)
# The launch-cost store's writer, by source key (see STORE_STRUCTS).
STORE_SOURCE_URLS = {
    "collector": "https://github.com/%s/blob/%s/src/pkg/dashboard/collect/launch_cost_collector.go" % (HIVE_REPO, HIVE_REF),
    "join": "https://github.com/%s/blob/%s/src/pkg/dashboard/collect/launch_cost.go" % (HIVE_REPO, HIVE_REF),
    "rollup": "https://github.com/%s/blob/%s/src/pkg/dashboard/collect/launch_cost_rollup.go" % (HIVE_REPO, HIVE_REF),
    "launch": "https://github.com/%s/blob/%s/src/pkg/tokens/launch.go" % (HIVE_REPO, HIVE_REF),
}
# CLI flag reading each store source from a path instead of fetching it.
STORE_PATH_ARGS = {"collector": "store_collector", "join": "store_join",
                   "rollup": "store_rollup", "launch": "store_launch"}

# hive's modelfamily tests spell the sentinel ids as constants.
_RESOLVED_CONSTS = {"Auto": "auto", "Unknown": "unknown"}
_ROW_WITH_PROVIDER = re.compile(r'\{"((?:[^"\\]|\\.)*)", "((?:[^"\\]|\\.)*)", Resolved\{([^}]*)\}\}')
_ROW_NO_PROVIDER = re.compile(r'\{"((?:[^"\\]|\\.)*)", Resolved\{([^}]*)\}\}')
_RESOLVED_FIELD = re.compile(r"(\w+):\s*(?:\"((?:[^\"\\]|\\.)*)\"|([A-Za-z]\w*))")
_CANONICAL_CASE = re.compile(r'"((?:[^"\\]|\\.)*)":\s*(?:"((?:[^"\\]|\\.)*)"|([A-Za-z]\w*))\s*,?\s*$')
_NORMALIZE_CASE = re.compile(r'"((?:[^"\\]|\\.)*)":\s*"((?:[^"\\]|\\.)*)"')
_HARNESS_ROW = re.compile(r'"(\w+)":\s*true')


def _go_unescape(s):
    return s.replace('\\"', '"').replace("\\\\", "\\")


def _func_body(src, name):
    m = re.search(r"func %s\(t \*testing\.T\) \{\n(.*?)\n\}\n" % re.escape(name), src, re.S)
    if not m:
        raise ValueError("%s not found in hive test source" % name)
    return m.group(1)


def _resolved(body):
    """(canonical, vendor, effort) from a Resolved{...} literal body."""
    out = {"Canonical": "", "Vendor": "", "Effort": ""}
    for name, lit, ident in _RESOLVED_FIELD.findall(body):
        if name not in out:
            raise ValueError("unhandled Resolved field %r" % name)
        if lit:
            out[name] = _go_unescape(lit)
        elif ident in _RESOLVED_CONSTS:
            out[name] = _RESOLVED_CONSTS[ident]
        else:
            raise ValueError("unhandled constant %r in Resolved literal" % ident)
    return out["Canonical"], out["Vendor"], out["Effort"]


def parse_resolve_cases(src):
    """[(model, provider, (canonical, vendor, effort))] from hive's two
    modelfamily resolver test tables."""
    cases = []
    body = _func_body(src, "TestResolveFoldsRuntimeSpellings")
    for model, provider, fields in _ROW_WITH_PROVIDER.findall(body):
        cases.append((_go_unescape(model), _go_unescape(provider), _resolved(fields)))
    if not cases:
        raise ValueError("no cases parsed from TestResolveFoldsRuntimeSpellings")
    body = _func_body(src, "TestResolveCLIAliasVendor")
    n = len(cases)
    for model, fields in _ROW_NO_PROVIDER.findall(body):
        cases.append((_go_unescape(model), "", _resolved(fields)))
    if len(cases) == n:
        raise ValueError("no cases parsed from TestResolveCLIAliasVendor")
    return cases


def parse_canonical_cases(src):
    """[(model, canonical)] from hive's TestCanonicalFoldsSpellings map
    literal. It pins folds (trailing full stop, quantization suffix) that the
    two Resolve tables do not, so a fold pinned only there cannot be missed."""
    body = _func_body(src, "TestCanonicalFoldsSpellings")
    m = re.search(r"cases := map\[string\]string\{(.*?)\n\t\}", body, re.S)
    if not m:
        raise ValueError("Canonical case table not found")
    cases = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        row = _CANONICAL_CASE.match(line)
        if not row:
            raise ValueError("unrecognized row in Canonical table: %r" % line)
        model, lit, ident = row.groups()
        if ident:
            if ident not in _RESOLVED_CONSTS:
                raise ValueError("unhandled constant %r in Canonical table" % ident)
            want = _RESOLVED_CONSTS[ident]
        else:
            want = _go_unescape(lit)
        cases.append((_go_unescape(model), want))
    if not cases:
        raise ValueError("no cases parsed from TestCanonicalFoldsSpellings")
    return cases


def parse_normalize_cases(src):
    """[(model, want)] from hive's TestNormalizeModelID map literal."""
    body = _func_body(src, "TestNormalizeModelID")
    m = re.search(r"cases := map\[string\]string\{(.*?)\n\t\}", body, re.S)
    if not m:
        raise ValueError("normalizeModelID case table not found")
    cases = [(_go_unescape(a), _go_unescape(b)) for a, b in _NORMALIZE_CASE.findall(m.group(1))]
    if not cases:
        raise ValueError("no cases parsed from TestNormalizeModelID")
    return cases


def parse_known_harnesses(src):
    """The harness ids hive's convert.go accepts, as a set."""
    m = re.search(r"knownHarnesses = map\[string\]bool\{(.*?)\}", src, re.S)
    if not m:
        raise ValueError("knownHarnesses table not found in convert.go")
    harnesses = set(_HARNESS_ROW.findall(m.group(1)))
    if not harnesses:
        raise ValueError("no harnesses parsed from convert.go")
    return harnesses


_COST_KIND = re.compile(r'\bcostKind(Issue|PR)\s*=\s*"([^"]+)"')
_COST_REF_INPUT = re.compile(r'b := &evidence\.Bundle\{Repo: "([^"]+)", Number: (\d+), '
                             r'IssueClosures: \[\]evidence\.IssueClosure\{\{Issue: (\d+)\}\}\}')
_COST_REF_ROW = re.compile(r'\{"([^"]+)", "([^"]+)"\}')


def parse_cost_kinds(src):
    """{"issue": "issue", "pr": "pr"} from convert.go's costKind constants:
    the kinds hive's cost refs are stamped with."""
    kinds = dict((name.lower(), val) for name, val in _COST_KIND.findall(src))
    if "issue" not in kinds or "pr" not in kinds:
        raise ValueError("costKind constants not found in convert.go")
    return kinds


def parse_cost_ref_cases(src):
    """(repo, number, closed_issue, {ref: kind}) from hive's
    TestCostRefsSpellBothForms: the fixture that pins how the launch log
    keys spend to PRs (author kicks: the PR itself and the issues it
    closed, spelled both full and short, kind issue)."""
    body = _func_body(src, "TestCostRefsSpellBothForms")
    m = _COST_REF_INPUT.search(body)
    if not m:
        raise ValueError("cost-ref fixture bundle not found in TestCostRefsSpellBothForms")
    repo, number, issue = m.group(1), int(m.group(2)), int(m.group(3))
    want_line = next((l for l in body.splitlines() if "want := []CostRef{" in l), None)
    if not want_line:
        raise ValueError("cost-ref want table not found in TestCostRefsSpellBothForms")
    want = dict(_COST_REF_ROW.findall(want_line))
    if not want:
        raise ValueError("no cost refs parsed from the want table")
    return repo, number, issue, want


_STRUCT = re.compile(r"type (\w+) struct \{(.*?)\n\}", re.S)
_STRUCT_TAG = re.compile(r'json:"([a-zA-Z0-9_]+)')
_GO_COMMENT = re.compile(r"//[^\n]*")


def parse_go_struct_keys(src, name):
    """The json tag names of one Go struct, as a set. The struct must carry
    at least one tagged field, or the source moved and the check says so."""
    for struct, body in _STRUCT.findall(_GO_COMMENT.sub("", src)):
        if struct == name:
            keys = set(_STRUCT_TAG.findall(body))
            if not keys:
                raise ValueError("no json tags parsed from struct %s" % name)
            return keys
    raise ValueError("struct %s not found in hive store source" % name)


def parse_bundle_paths(schema_src):
    """The dotted property paths of hive's bundle schema (v1.json), arrays
    flattened to "verdicts[].model" and $defs resolved; the field-name
    contract of pkg/evidence.Bundle, kept by hive's own schema tests."""
    root = json.loads(schema_src)
    if not isinstance(root, dict) or "properties" not in root:
        raise ValueError("bundle schema has no properties")
    out = set()

    def walk(node, path, seen=()):
        ref = node.get("$ref")
        if isinstance(ref, str):
            if ref in seen:
                return  # recursive $def: its paths are already collected
            defs = root.get("$defs") or {}
            name = ref.rsplit("/", 1)[-1]
            if name not in defs:
                raise ValueError("bundle schema $ref %r does not resolve" % ref)
            node = defs[name]
            seen = seen + (ref,)
        for k, v in (node.get("properties") or {}).items():
            if not isinstance(v, dict):
                continue
            p = "%s.%s" % (path, k) if path else k
            out.add(p)
            walk(v, p, seen)
            items = v.get("items")
            if isinstance(items, dict):
                walk(items, p + "[]", seen)

    walk(root, "")
    if not out:
        raise ValueError("no property paths parsed from the bundle schema")
    return out


_CONVERTER = None


def load_converter():
    """convert-evidence.py as a module: the repo-side copy of the bundle
    conversion (BUNDLE_FIELDS, cost_refs) this check diffs against hive's.
    Executed once and cached — the module only defines constants and
    functions, and a run needs it twice (the harness list, then the bundle
    and cost-ref contracts)."""
    global _CONVERTER
    if _CONVERTER is None:
        spec = importlib.util.spec_from_file_location("check_ports_convert_evidence", CONVERTER_PATH)
        ce = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ce)
        _CONVERTER = ce
    return _CONVERTER


def load_harness_copies():
    """(schema enum set, convert-evidence.py HARNESSES set), the two repo-side
    harness lists this check diffs against hive's."""
    with open(SCHEMA_PATH) as f:
        schema = json.load(f)
    enum = set(schema["properties"]["agent"]["properties"]["harness"]["enum"]) - {"other"}
    return enum, load_converter().HARNESSES


# (model, provider) -> ((hive canonical, vendor, effort), (port canonical,
# vendor, effort)), with the reason. Every entry must still differ exactly as
# listed, or the check fails; see the module docstring.
KNOWN_RESOLVE_DIFFERENCES = {
    # hive's Resolve folds a trailing quantization/format suffix in Canonical
    # ("-gguf-q6-k", hivecommons/hive#24041); the port predates it and keeps
    # the suffix, which scripts/test_modelid.py pins. Folding it here would
    # re-aggregate already-published rows, so the divergence is listed, not
    # silently drifted, until that re-aggregation is done deliberately.
    ("lemonade/ornith-1.5-35b-a3b-gguf-q6_k", "lemonade"):
        (("ornith-1.5-35b-a3b", "lemonade", ""), ("ornith-1.5-35b-a3b-gguf-q6-k", "lemonade", "")),
    # hive's Resolve maps bare CLI aliases to their vendor (fable -> anthropic,
    # pro/flash -> google); the port leaves the vendor unknown. Canonical and
    # effort agree, so only a row's vendor column can differ.
    ("fable", ""): (("fable", "anthropic", ""), ("fable", "unknown", "")),
    ("pro", ""): (("pro", "google", ""), ("pro", "unknown", "")),
    ("flash", ""): (("flash", "google", ""), ("flash", "unknown", "")),
    ("flash-lite", ""): (("flash-lite", "google", ""), ("flash-lite", "unknown", "")),
    ("flash:high", ""): (("flash", "google", "high"), ("flash", "unknown", "high")),
}

# model -> (hive canonical, port canonical) for TestCanonicalFoldsSpellings,
# compared on the canonical id only. Same rules as KNOWN_RESOLVE_DIFFERENCES.
KNOWN_CANONICAL_DIFFERENCES = {
    # hive's Canonical folds a trailing quantization/format suffix; the port
    # keeps it (same deferred divergence as the ornith entry in
    # KNOWN_RESOLVE_DIFFERENCES: folding re-aggregates published rows).
    ("ornith-1.5-35b-a3b-gguf-q6-k",): (("ornith-1.5-35b-a3b",), ("ornith-1.5-35b-a3b-gguf-q6-k",)),
    ("ornith-1.5-35b-a3b-gguf",): (("ornith-1.5-35b-a3b",), ("ornith-1.5-35b-a3b-gguf",)),
    ("ornith-1.5-35b-a3b-g6-k",): (("ornith-1.5-35b-a3b",), ("ornith-1.5-35b-a3b-g6-k",)),
    ("ornith-1.5-35b-a3b-gguf-q4_k_m",): (("ornith-1.5-35b-a3b",), ("ornith-1.5-35b-a3b-gguf-q4-k-m",)),
    ("ornith-1.5-35b-gguf-q6-k",): (("ornith-1.5-35b",), ("ornith-1.5-35b-gguf-q6-k",)),
    ("qwen2.5-0.5b-instruct-gguf",): (("qwen2.5-0.5b-instruct",), ("qwen2.5-0.5b-instruct-gguf",)),
    ("llama-3.2-3b-instruct-q8_0",): (("llama-3.2-3b-instruct",), ("llama-3.2-3b-instruct-q8-0",)),
    # The port peels any trailing effort label (max, medium) off the id; hive
    # keeps it when it is part of the model's name. Fixing it would
    # re-aggregate published rows, so it is listed, not silently drifted.
    ("gpt-5.1-codex-max",): (("gpt-5.1-codex-max",), ("gpt-5.1-codex",)),
    ("mistral-medium",): (("mistral-medium",), ("mistral",)),
    ("qwen4-max",): (("qwen4-max",), ("qwen4",)),
    # hive's Canonical maps "auto" to unknown; the port's resolve() keeps the
    # auto sentinel (an unpinned model is its own leaderboard bucket).
    ("auto",): (("unknown",), ("auto",)),
}

# normalize_model is in sync with hive's normalizeModelID today; an entry here
# follows the same rules as KNOWN_RESOLVE_DIFFERENCES.
KNOWN_NORMALIZE_DIFFERENCES = {}

# Launch-cost store shape (costlib.LAUNCH_STORE_SHAPE) -> the Go struct that
# writes each section, by store source key (STORE_SOURCE_URLS). Only the
# keys the index reads are compared; extra Go fields are fine.
STORE_STRUCTS = {
    "": ("collector", "persistedLaunchCost"),
    "snapshot": ("join", "LaunchCostResponse"),
    "snapshot.by_launch[]": ("join", "LaunchCostEntry"),
    "daily_rollup[]": ("rollup", "LaunchCostDailyRollup"),
    "daily_rollup[].by_ref[]": ("rollup", "LaunchCostRollupRef"),
    "live_launches{}": ("rollup", "launchCostLiveLaunch"),
    "refs[]": ("launch", "LaunchRef"),
}

# (shape path, repo key) -> the key hive's writer struct spells for it. Every
# entry must still differ exactly as listed, or the check fails; see the
# module docstring. Empty today: costlib reads the store exactly as hive
# writes it.
KNOWN_STORE_DIFFERENCES = {}

# bundle field path -> the path hive's bundle schema spells for it. Same
# rules as KNOWN_RESOLVE_DIFFERENCES. Empty today: convert-evidence.py reads
# the bundle fields exactly as hive's schema names them.
KNOWN_BUNDLE_DIFFERENCES = {}

# (role, ref) -> (hive kind, port kind) for a cost ref the launch log and
# convert-evidence.py spell differently. Same rules as
# KNOWN_RESOLVE_DIFFERENCES. Empty today.
KNOWN_COST_REF_DIFFERENCES = {}


def compare_launch_store(shape, go_keys):
    """Drift messages between costlib's declared store shape and the Go
    structs that write the store. Every key the index reads must still be
    spelled the same in its writer struct; the mapping itself is checked
    both ways so a new shape path cannot sit unpinned. The listed
    differences are folded into the iterated paths and keys (as
    _compare_refs folds its known refs), so an entry whose repo-side path
    or key was removed from the declaration is still flagged as no longer
    differing instead of rotting unseen."""
    msgs = []
    for path in sorted(set(shape) | set(STORE_STRUCTS) | {p for (p, _k) in KNOWN_STORE_DIFFERENCES}):
        if path not in STORE_STRUCTS or path not in shape:
            if path in shape:
                msgs.append("store shape path %r has no Go struct mapped in STORE_STRUCTS" % path)
            if path in STORE_STRUCTS:
                msgs.append("STORE_STRUCTS maps %r but costlib.LAUNCH_STORE_SHAPE does not declare it" % path)
            msgs.extend("store known difference (%r, %r) no longer differs; drop it from the "
                        "KNOWN_*_DIFFERENCES list" % (path, key)
                        for key in sorted(k for (p, k) in KNOWN_STORE_DIFFERENCES if p == path))
            continue
        _, struct = STORE_STRUCTS[path]
        tags = go_keys[path]
        for key in sorted(set(shape[path]) | {k for (p, k) in KNOWN_STORE_DIFFERENCES if p == path}):
            listed = KNOWN_STORE_DIFFERENCES.get((path, key))
            if key not in shape[path]:
                # Only a listed key lands here: its repo-side declaration was
                # removed, so the recorded difference no longer exists.
                msgs.append("store known difference (%r, %r) no longer differs; drop it from the "
                            "KNOWN_*_DIFFERENCES list" % (path, key))
                continue
            hive_key = listed if listed is not None else key
            if hive_key == key:
                if listed is not None:
                    msgs.append("store known difference (%r, %r) no longer differs; drop it from the "
                                "KNOWN_*_DIFFERENCES list" % (path, key))
                elif key not in tags:
                    msgs.append("store key %r at %r is missing from hive's %s; hive renamed it — port the "
                                "rename into scripts/costlib.py or record the divergence" % (key, path, struct))
            elif hive_key not in tags:
                msgs.append("store known difference (%r, %r) changed: hive no longer spells it %r in %s; "
                            "update the KNOWN_*_DIFFERENCES list" % (path, key, hive_key, struct))
    return msgs


def compare_bundle_fields(fields, paths):
    """Drift messages between convert-evidence.py's declared bundle fields
    and hive's bundle schema: a field hive renamed must fail here instead
    of silently skewing records by publication path. The listed
    differences are folded into the iterated fields (as _compare_refs folds
    its known refs), so an entry whose repo-side field was removed from
    the declaration is still flagged as no longer differing."""
    msgs = []
    for field in sorted(set(fields) | set(KNOWN_BUNDLE_DIFFERENCES)):
        listed = KNOWN_BUNDLE_DIFFERENCES.get(field)
        if field not in fields:
            # Only a listed field lands here: its repo-side declaration was
            # removed, so the recorded difference no longer exists.
            msgs.append("bundle known difference %r no longer differs; drop it from the "
                        "KNOWN_*_DIFFERENCES list" % field)
            continue
        hive_path = listed if listed is not None else field
        if hive_path == field:
            if listed is not None:
                msgs.append("bundle known difference %r no longer differs; drop it from the "
                            "KNOWN_*_DIFFERENCES list" % field)
            elif field not in paths:
                msgs.append("bundle field %r is not in hive's bundle schema; hive renamed it — port the "
                            "rename into scripts/convert-evidence.py or record the divergence" % field)
        elif hive_path not in paths:
            msgs.append("bundle known difference %r changed: hive's schema no longer has %r; update the "
                        "KNOWN_*_DIFFERENCES list" % (field, hive_path))
    return msgs


def _compare_refs(role, hive, got):
    """Drift messages for one role's {ref: kind} against hive's, three-way
    against KNOWN_COST_REF_DIFFERENCES like _compare_cases."""
    msgs = []
    refs = set(hive) | set(got) | {r for (ro, r) in KNOWN_COST_REF_DIFFERENCES if ro == role}
    for ref in sorted(refs):
        h, g = hive.get(ref), got.get(ref)
        listed = KNOWN_COST_REF_DIFFERENCES.get((role, ref))
        if h == g:
            if listed is not None:
                msgs.append("cost ref known difference ('%s', %r) no longer differs; drop it from the "
                            "KNOWN_*_DIFFERENCES list" % (role, ref))
            continue
        if listed is None:
            msgs.append("cost ref %s %r: hive kind=%r port kind=%r" % (role, ref, h, g))
        elif listed != (h, g):
            msgs.append("cost ref known difference ('%s', %r) changed: listed=%r now=%r; update the "
                        "KNOWN_*_DIFFERENCES list" % (role, ref, listed, (h, g)))
    return msgs


def compare_cost_refs(case, kinds, cost_refs):
    """Drift messages between hive's TestCostRefsSpellBothForms fixture and
    convert-evidence.py's cost_refs: the launch-log ref spelling and kinds
    (author: PR + closed issues as issue refs, both spellings; reviewer:
    the PR as a pr ref)."""
    repo, number, issue, want = case
    author, reviewer = cost_refs(repo, number, {"issue_closures": [{"issue": issue}]})
    got_author = dict((ref, kind) for ref, kind in author)
    got_reviewer = dict((ref, kind) for ref, kind in reviewer)
    want_reviewer = dict((ref, kinds["pr"]) for ref in want if ref.endswith("#%d" % number))
    return (_compare_refs("author", want, got_author)
            + _compare_refs("reviewer", want_reviewer, got_reviewer))


def _compare_cases(kind, cases, run, known):
    """Drift messages for one replayed table: unlisted mismatches, stale and
    changed list entries. `run(case) -> tuple` replays one case; each case is
    (key..., want) and `run` gets the whole case."""
    msgs = []
    observed = {}
    for case in cases:
        want, got = case[-1], tuple(run(case))
        if got != want:
            observed[case[:-1]] = (want, got)
    for key in sorted(set(observed) - set(known)):
        want, got = observed[key]
        msgs.append("%s %r: hive=%r port=%r" % (kind, key, want, got))
    for key in sorted(set(known) - set(observed)):
        msgs.append("%s known difference %r no longer differs; drop it from the KNOWN_*_DIFFERENCES list" % (kind, key))
    for key in sorted(set(known) & set(observed)):
        if observed[key] != known[key]:
            msgs.append("%s known difference %r changed: listed=%r now=%r; update the KNOWN_*_DIFFERENCES list"
                        % (kind, key, known[key], observed[key]))
    return msgs


def compare_resolve(cases):
    return _compare_cases("resolve", cases, lambda c: modelid.resolve(c[0], c[1]), KNOWN_RESOLVE_DIFFERENCES)


def compare_canonical(cases):
    cases = [(model, (want,)) for model, want in cases]
    return _compare_cases("canonical", cases, lambda c: (modelid.resolve(c[0], "")[0],),
                          KNOWN_CANONICAL_DIFFERENCES)


def compare_normalize(cases):
    cases = [(model, (want,)) for model, want in cases]
    return _compare_cases("normalize", cases, lambda c: (costlib.normalize_model(c[0]),), KNOWN_NORMALIZE_DIFFERENCES)


def compare_harnesses(known, enum, converter):
    """Drift messages between hive's harness list and the repo's two copies.
    scripts/test_harnesses_agree.py pins the remaining copies (its
    HIVE_HARNESSES, the site labels) to the schema enum, so every hand-kept
    list is transitively pinned to hive's."""
    msgs = []
    for h in sorted(known - enum):
        msgs.append("harness %r is in hive convert.go but missing from the schema enum" % h)
    for h in sorted(enum - known):
        msgs.append("harness %r is in the schema enum but not in hive convert.go" % h)
    for h in sorted(known - converter):
        msgs.append("harness %r is in hive convert.go but missing from convert-evidence.py HARNESSES" % h)
    for h in sorted(converter - known):
        msgs.append("harness %r is in convert-evidence.py HARNESSES but not in hive convert.go" % h)
    return msgs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--fail", action="store_true", help="exit 1 on drift or fetch failure")
    mode.add_argument("--fail-on-drift", action="store_true",
                      help="exit 1 on drift or an unrunnable check; transient fetch failures stay warnings")
    ap.add_argument("--modelfamily-test", help="read modelfamily_test.go from this path instead of fetching")
    ap.add_argument("--pricing-test", help="read pricing_test.go from this path instead of fetching")
    ap.add_argument("--convert", help="read convert.go from this path instead of fetching")
    ap.add_argument("--convert-test", help="read convert_test.go from this path instead of fetching")
    ap.add_argument("--bundle-schema", help="read the evidence bundle schema (v1.json) from this path instead of fetching")
    for key, arg in sorted(STORE_PATH_ARGS.items()):
        ap.add_argument("--" + arg.replace("_", "-"),
                        help="read the launch-cost store %s source from this path instead of fetching" % key)
    args = ap.parse_args(argv)

    def source(url, path):
        if path:
            with open(path) as f:
                return f.read()
        return fetch(url)

    try:
        modelfamily_src = source(MODEL_FAMILY_TEST_URL, args.modelfamily_test)
        resolve_cases = parse_resolve_cases(modelfamily_src)
        canonical_cases = parse_canonical_cases(modelfamily_src)
        normalize_cases = parse_normalize_cases(source(PRICING_TEST_URL, args.pricing_test))
        convert_src = source(CONVERT_URL, args.convert)
        harnesses = parse_known_harnesses(convert_src)
        cost_kinds = parse_cost_kinds(convert_src)
        cost_ref_case = parse_cost_ref_cases(source(CONVERT_TEST_URL, args.convert_test))
        bundle_paths = parse_bundle_paths(source(BUNDLE_SCHEMA_URL, args.bundle_schema))
        store_srcs = dict((key, source(url, getattr(args, STORE_PATH_ARGS[key])))
                          for key, url in STORE_SOURCE_URLS.items())
        go_keys = dict((path, parse_go_struct_keys(store_srcs[src_key], struct))
                       for path, (src_key, struct) in STORE_STRUCTS.items())
        enum, converter = load_harness_copies()
        ce = load_converter()
        msgs = (compare_resolve(resolve_cases)
                + compare_canonical(canonical_cases)
                + compare_normalize(normalize_cases)
                + compare_harnesses(harnesses, enum, converter)
                + compare_launch_store(costlib.LAUNCH_STORE_SHAPE, go_keys)
                + compare_bundle_fields(ce.BUNDLE_FIELDS, bundle_paths)
                + compare_cost_refs(cost_ref_case, cost_kinds, ce.cost_refs))
    except (OSError, ValueError) as e:
        print("::warning::hive ports drift check could not run: %s" % e)
        # 404/410 or unparseable sources need a human; anything else may pass tomorrow.
        permanent = isinstance(e, ValueError) or (
            isinstance(e, urllib.error.HTTPError) and e.code in (404, 410))
        return 1 if args.fail or (args.fail_on_drift and permanent) else 0
    if not msgs:
        print("hive ports match (%d resolver cases, %d canonical cases, %d normalizer cases, %d harnesses, "
              "%d store keys, %d bundle fields, %d cost refs)"
              % (len(resolve_cases), len(canonical_cases), len(normalize_cases), len(harnesses),
                 sum(len(keys) for keys in costlib.LAUNCH_STORE_SHAPE.values()),
                 len(ce.BUNDLE_FIELDS), len(cost_ref_case[3])))
        return 0
    for m in msgs:
        print("::warning::hive ports drift: %s" % m)
    print("%d difference(s); port the hive change into scripts/modelid.py, scripts/costlib.py, "
          "scripts/convert-evidence.py or the harness lists, or record the divergence in the "
          "KNOWN_*_DIFFERENCES list" % len(msgs))
    return 1 if args.fail or args.fail_on_drift else 0


if __name__ == "__main__":
    sys.exit(main())
