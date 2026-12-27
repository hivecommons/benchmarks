import os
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


if __name__ == "__main__":
    unittest.main()
