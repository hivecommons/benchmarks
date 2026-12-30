"""The GitHub-only fetch gate shared by the drift checkers.

check-pricing-drift.py and check-hive-ports-drift.py both read sources
that are repo content, editable by any PR (including from forks): the
"source" field of schema/pricing.json and the hive Go files named in
this repo. fetch() is the only place that enforces "https and a GitHub
host only" before a network read, so the allowlist is a security gate;
it lives here once (#238) instead of as a byte-identical copy in each
checker, where a change to one copy could leave the other silently
keeping the old policy.

Stdlib only.
"""
import re
import urllib.parse
import urllib.request

ALLOWED_FETCH_HOSTS = {"github.com", "raw.githubusercontent.com"}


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
