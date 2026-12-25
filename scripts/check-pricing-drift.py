#!/usr/bin/env python3
"""Compare schema/pricing.json against hive's pkg/tokens/pricing.go.

Fetches pricing.go from the `source` URL in schema/pricing.json (blob URLs are
rewritten to raw), extracts the modelPrices rows and reports model keys and
rates that differ. Warn-only by default (exit 0, GitHub ::warning:: lines);
pass --fail to exit 1 on drift. Network errors are warnings unless --fail.
--fail-on-drift exits 1 on drift, so a scheduled alert does not fire on a
transient fetch failure. It also exits 1 when the check can never succeed as
configured (source gone, price table unreadable): exit 0 there would disable the
alert without anyone noticing.

Usage: check-pricing-drift.py [--fail | --fail-on-drift] [--go-file PATH] [--pricing PATH]

Stdlib only.
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

PRICING_PATH = os.path.join(os.path.dirname(__file__), "..", "schema", "pricing.json")
# schema/pricing.json's "source" field is repo content, editable by any PR
# (including from forks); only ever fetch it from GitHub to avoid SSRF.
ALLOWED_FETCH_HOSTS = {"github.com", "raw.githubusercontent.com"}
FIELDS = {
    "InputPerMTok": "input_per_mtok",
    "OutputPerMTok": "output_per_mtok",
    "CacheReadPerMTok": "cache_read_per_mtok",
    "CacheWritePerMTok": "cache_write_per_mtok",
}
_BLOCK = re.compile(r"\bmodelPrices\s*=\s*map\[string\]ModelPrice\s*\{")
_ROW = re.compile(r'"([^"]+)"\s*:\s*\{([^{}]*)\}')
_FIELD = re.compile(r"(\w+)\s*:\s*([0-9][0-9_]*(?:\.[0-9_]*)?(?:[eE][+-]?\d+)?)")
_COMMENT = re.compile(r"//[^\n]*")


def parse_go_prices(src):
    """Return {model_key: {json_field: float}} from a pricing.go source string."""
    m = _BLOCK.search(src)
    if not m:
        raise ValueError("modelPrices table not found in Go source")
    body = _COMMENT.sub("", src[m.end():])
    out = {}
    for key, fields in _ROW.findall(body):
        row = {}
        for name, val in _FIELD.findall(fields):
            if name in FIELDS:
                row[FIELDS[name]] = float(val.replace("_", ""))
        out[key] = row
    return out


def compare(go_models, json_models):
    """Return a list of human-readable drift messages (empty when in sync)."""
    msgs = []
    for k in sorted(set(go_models) - set(json_models)):
        msgs.append("model %s is in pricing.go but missing from pricing.json" % k)
    for k in sorted(set(json_models) - set(go_models)):
        msgs.append("model %s is in pricing.json but not in pricing.go" % k)
    for k in sorted(set(go_models) & set(json_models)):
        for f in FIELDS.values():
            g, j = go_models[k].get(f), json_models[k].get(f)
            if g is None or j is None or abs(g - j) > 1e-9:
                msgs.append("model %s %s: pricing.go=%s pricing.json=%s" % (k, f, g, j))
    return msgs


def raw_url(url):
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/blob/(.+)$", url)
    return "https://raw.githubusercontent.com/%s/%s" % m.groups() if m else url


def fetch(url):
    url = raw_url(url)
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_FETCH_HOSTS:
        raise ValueError("refusing to fetch non-GitHub source: %s" % url)
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read().decode("utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--fail", action="store_true", help="exit 1 on drift or fetch failure")
    mode.add_argument("--fail-on-drift", action="store_true",
                      help="exit 1 on drift or an unrunnable check; transient fetch failures stay warnings")
    ap.add_argument("--go-file", help="read pricing.go from this path instead of fetching")
    ap.add_argument("--pricing", default=PRICING_PATH)
    args = ap.parse_args(argv)

    with open(args.pricing) as f:
        table = json.load(f)
    try:
        if args.go_file:
            with open(args.go_file) as f:
                src = f.read()
        else:
            src = fetch(table["source"])
        msgs = compare(parse_go_prices(src), table["models"])
    except (OSError, ValueError) as e:
        print("::warning::pricing drift check could not run: %s" % e)
        # 404/410 or unparseable source need a human; anything else may pass tomorrow.
        permanent = isinstance(e, ValueError) or (
            isinstance(e, urllib.error.HTTPError) and e.code in (404, 410))
        return 1 if args.fail or (args.fail_on_drift and permanent) else 0
    if not msgs:
        print("pricing.json matches pricing.go (%d models)" % len(table["models"]))
        return 0
    for m in msgs:
        print("::warning::pricing drift: %s" % m)
    print("%d difference(s); update schema/pricing.json and as_of" % len(msgs))
    return 1 if args.fail or args.fail_on_drift else 0


if __name__ == "__main__":
    sys.exit(main())
