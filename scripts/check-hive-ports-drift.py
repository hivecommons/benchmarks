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

Warn-only by default (exit 0, GitHub ::warning:: lines); pass --fail to exit
1 on drift. Network errors are warnings unless --fail. --fail-on-drift exits
1 on drift, so a scheduled alert does not fire on a transient fetch failure.
It also exits 1 when the check can never succeed as configured (source gone,
test table unreadable): exit 0 there would disable the alert without anyone
noticing.

Differences the ports legitimately carry are listed in KNOWN_RESOLVE_DIFFERENCES,
KNOWN_CANONICAL_DIFFERENCES and KNOWN_NORMALIZE_DIFFERENCES (the style of
scripts/test_normalizers_agree.py):
an unlisted mismatch is drift, a listed difference that no longer differs is
drift, and a listed difference whose value changed is drift, so the lists
cannot rot into a place to hide drift.

Usage: check-hive-ports-drift.py [--fail | --fail-on-drift]
       [--modelfamily-test PATH] [--pricing-test PATH] [--convert PATH]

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


def load_harness_copies():
    """(schema enum set, convert-evidence.py HARNESSES set), the two repo-side
    harness lists this check diffs against hive's."""
    with open(SCHEMA_PATH) as f:
        schema = json.load(f)
    enum = set(schema["properties"]["agent"]["properties"]["harness"]["enum"]) - {"other"}
    spec = importlib.util.spec_from_file_location("check_ports_convert_evidence", CONVERTER_PATH)
    ce = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ce)
    return enum, ce.HARNESSES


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
        harnesses = parse_known_harnesses(source(CONVERT_URL, args.convert))
        enum, converter = load_harness_copies()
        msgs = (compare_resolve(resolve_cases)
                + compare_canonical(canonical_cases)
                + compare_normalize(normalize_cases)
                + compare_harnesses(harnesses, enum, converter))
    except (OSError, ValueError) as e:
        print("::warning::hive ports drift check could not run: %s" % e)
        # 404/410 or unparseable sources need a human; anything else may pass tomorrow.
        permanent = isinstance(e, ValueError) or (
            isinstance(e, urllib.error.HTTPError) and e.code in (404, 410))
        return 1 if args.fail or (args.fail_on_drift and permanent) else 0
    if not msgs:
        print("hive ports match (%d resolver cases, %d canonical cases, %d normalizer cases, %d harnesses)"
              % (len(resolve_cases), len(canonical_cases), len(normalize_cases), len(harnesses)))
        return 0
    for m in msgs:
        print("::warning::hive ports drift: %s" % m)
    print("%d difference(s); port the hive change into scripts/modelid.py, scripts/costlib.py or the "
          "harness lists, or record the divergence in the KNOWN_*_DIFFERENCES list" % len(msgs))
    return 1 if args.fail or args.fail_on_drift else 0


if __name__ == "__main__":
    sys.exit(main())
