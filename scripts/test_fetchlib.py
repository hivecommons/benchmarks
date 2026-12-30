import unittest
from unittest import mock

from fetchlib import fetch, raw_url


class RawUrlTest(unittest.TestCase):
    def test_rewrites_blob_urls(self):
        self.assertEqual(raw_url("https://github.com/o/r/blob/v6/p.go"),
                         "https://raw.githubusercontent.com/o/r/v6/p.go")

    def test_leaves_raw_urls_alone(self):
        self.assertEqual(raw_url("https://raw.githubusercontent.com/o/r/v6/p.go"),
                         "https://raw.githubusercontent.com/o/r/v6/p.go")


class FetchGuardTest(unittest.TestCase):
    # fetch() is the only place that enforces "https and a GitHub host only"
    # before a network read, so its refusal is pinned here, where the gate
    # lives (#238), and not only through each drift checker that imports it.
    def test_rejects_non_github_source(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            fetch("https://attacker.example/pricing.go")

    def test_rejects_non_https_scheme(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            fetch("http://github.com/hivecommons/hive/blob/v5/pricing.go")

    def test_rejects_internal_metadata_host(self):
        with self.assertRaisesRegex(ValueError, "refusing to fetch"):
            fetch("https://169.254.169.254/latest/meta-data/")

    def test_reads_the_source(self):
        with mock.patch("urllib.request.urlopen") as u:
            u.return_value.__enter__.return_value.read.return_value = b"package x"
            self.assertEqual(fetch("https://github.com/o/r/blob/v1/p.go"), "package x")
            self.assertEqual(u.call_args[0][0], "https://raw.githubusercontent.com/o/r/v1/p.go")


if __name__ == "__main__":
    unittest.main()
