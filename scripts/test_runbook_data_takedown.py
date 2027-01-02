import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as fh:
        return fh.read()


class RunbookDataTakedownTest(unittest.TestCase):
    """Pins the takedown runbook to the files in this repository it relies on."""

    def setUp(self):
        self.runbook = read("runbooks", "data-takedown.md")
        self.flat = " ".join(self.runbook.split())

    def test_takedown_promise_matches_governance(self):
        governance = read("GOVERNANCE.md")
        self.assertIn("`takedown: <hive_id>`", governance)
        self.assertIn("within 7 days", governance)
        self.assertIn("`takedown: <hive_id>`", self.runbook)
        self.assertIn("within 7 days", self.flat)

    def test_rollback_sends_leaks_to_the_takedown_runbook(self):
        rollback = read("runbooks", "pages-deploy-failed.md").split("## Rollback", 1)[1].split("\n## ", 1)[0]
        self.assertIn("(data-takedown.md)", rollback)
        self.assertIn("Do not use a `gh run rerun` rollback", self.flat)

    def test_index_and_readme_entries_exist(self):
        self.assertIn("(data-takedown.md)", read("runbooks", "README.md"))
        self.assertTrue(os.path.isfile(os.path.join(REPO, "scripts", "build-index.sh")))
        self.assertIn("scripts/build-index.sh", self.runbook)

    def test_opt_out_keys_match_the_readme(self):
        readme = read("README.md")
        for key in ("benchmarks.publish: false", "benchmarks.repo_consent: false"):
            self.assertIn(key, readme)
            self.assertIn(key, self.runbook)

    def test_source_is_confirmed_stopped_before_the_hub_copy_is_edited(self):
        stop = self.flat.index("Confirm step 1 took effect")
        self.assertLess(stop, self.flat.index("## Remove from the hub"))
        self.assertIn("Do not edit the hub copy until step 3 is done", self.flat)
        self.assertIn("If an owner cannot be reached, the hub must stay disabled", self.flat)

    def test_backfill_path_is_stopped_and_honours_both_owner_opt_outs(self):
        stop = self.flat.split("## Stop the source", 1)[1].split("## Remove from the hub", 1)[0]
        self.assertIn("scripts/backfill-from-cluster.sh", stop)
        self.assertIn("benchmarks.publish: false", stop)
        self.assertIn("benchmarks.repo_consent: false", stop)
        self.assertIn("opted-out", stop)
        self.assertIn("repo-consent=withheld", stop)
        self.assertIn("do not run it against a context containing the affected hive", stop)
        self.assertIn("step 4 must also be done before removing records", stop)

    def test_hub_is_re_enabled_only_after_the_source_is_confirmed(self):
        verify = self.flat.split("## Verify", 1)[1]
        self.assertIn("only when both are true: 1. step 3 is confirmed for every affected hive", verify)
        self.assertIn("2. the hub copy, checked again just before the change, is still clean", verify)

    def test_verify_does_not_pass_on_the_live_index_alone(self):
        verify = self.flat.split("## Verify", 1)[1]
        self.assertIn("origin/main -- data/", verify)
        self.assertIn("curl -sSL --fail", verify)
        self.assertIn("git merge-base --is-ancestor", verify)
        self.assertIn("No output is not a pass", verify)

    def test_live_index_omits_fields_a_leak_can_sit_in(self):
        record = json.loads(read("data", "sample", "hivecommons-2026-11-synthetic.json"))
        record = record[0] if isinstance(record, list) else record
        record["id"] = "leak-marker-id"
        record["notes"] = "leak-marker-notes"
        record["agent"]["name"] = "leak-marker-agent"
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "r.json"), "w", encoding="utf-8") as fh:
                json.dump(record, fh)
            out = os.path.join(tmp, "index.json")
            subprocess.run([sys.executable, os.path.join(REPO, "scripts", "build-index.py"), tmp, out],
                           check=True, capture_output=True)
            with open(out, encoding="utf-8") as fh:
                index = fh.read()
        self.assertNotIn("leak-marker", index)


if __name__ == "__main__":
    unittest.main()
