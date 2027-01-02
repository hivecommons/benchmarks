import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class RoadmapTest(unittest.TestCase):
    """#205: the repository's direction is stated in ROADMAP.md and reachable from README.md."""

    def test_readme_links_roadmap(self):
        # A prospective publisher must be able to find the direction from the front door.
        self.assertIn("](ROADMAP.md)", read("README.md"))

    def test_roadmap_records_landed_operations_issues(self):
        text = read("ROADMAP.md")
        for n in (193, 196, 199, 204):
            self.assertIn("#%d" % n, text, n)

    def test_roadmap_records_backfill_retirement(self):
        # #282: the backfill stopgap has a recorded end state, a measurable
        # retirement condition and a scope limit, and the README no longer
        # promises it is needed "until that ships to every hive".
        text = read("ROADMAP.md")
        self.assertIn("### Retire the manual backfill", text)
        self.assertIn("Decision (#282", text)
        self.assertIn("8 consecutive weeks", text)
        self.assertIn("security and correctness fixes", " ".join(text.split()))
        self.assertIn("git log --format='%an' --since=<date> -- data/fleet", text)
        # The 8 weeks count from the last non-App commit (the 2026-11-23
        # duplicate removal), not the hub App's first commit, so they are
        # met on 2027-01-18; 2027-01-06 contradicts the recorded condition.
        self.assertIn("met on 2027-01-18", text)
        self.assertNotIn("2027-01-06", text)
        readme = read("README.md")
        self.assertNotIn("Until that ships to every hive", readme)
        self.assertIn("Retire the manual backfill", readme)
        self.assertIn("since 2026-11-23", " ".join(readme.split()))
        self.assertNotIn("the stopgap until\n  the hub publisher ships",
                         read("runbooks", "pages-deploy-failed.md"))
        # The framing sweep covers data/README.md too: no doc still tells a
        # hive it is covered by the backfill.
        self.assertNotIn("covered by `scripts/backfill-from-cluster.sh`",
                         read("data", "README.md"))
        # ...and the script's own header, which an operator reads first.
        header = read("scripts", "backfill-from-cluster.sh").split("\n\n", 1)[0]
        self.assertNotIn("Stopgap until the hub publisher ships", header)
        self.assertIn("Retire the manual backfill", header)
        # The takedown runbook's backfill step says it is inapplicable today,
        # like its sibling in the pages runbook.
        for doc in (("runbooks", "data-takedown.md"),
                    ("runbooks", "pages-deploy-failed.md")):
            flat = " ".join(read(*doc).split())
            self.assertIn("commit since 2026-11-23 is the hub App's", flat, doc)

    def test_roadmap_documents_producer_path(self):
        # The non-Hive producer path names the minimum record, the validation
        # command and the schema it is built against.
        text = read("ROADMAP.md")
        self.assertIn("A non-Hive producer path", text)
        self.assertIn("schema/result.schema.json", text)
        self.assertIn("scripts/validate.py", text)
        self.assertIn("task.size.bucket", text)

    def test_roadmap_states_reported_cost_decision(self):
        text = read("ROADMAP.md")
        self.assertIn("cost.basis = reported", text)
        self.assertIn("fleet_model_median", text)

    def test_roadmap_records_producer_path_decision(self):
        # #259: pursue-or-wait is decided, not open, and the decision names an
        # owner, a standing agenda item and an event-relative review trigger,
        # so it cannot silently rot back to "documented but passive".
        text = read("ROADMAP.md")
        self.assertIn("Decision (#259", text)
        self.assertIn("pursue", text)
        self.assertIn("Owner: @clubanderson", text)
        self.assertIn("docs.hivecommons.dev/docs/community/meetings", text)
        self.assertIn("fall back to the passive path", text)

    def test_roadmap_ties_reported_cost_to_onboarding(self):
        # The reported-cost end state arrives only through a second producer;
        # the Cost section must keep pointing at the onboarding item for it.
        text = read("ROADMAP.md")
        self.assertIn("only door", text)
        self.assertIn("onboarding item above is how that publisher is sought", text)

    def test_roadmap_records_signing_key_adoption(self):
        # #283: the key registry's adoption path and the condition for turning
        # on --require-keys are written down, not left implicit.
        text = read("ROADMAP.md")
        self.assertIn("### Signing-key adoption", text)
        self.assertIn("Direction (#283)", text)
        self.assertIn("--require-keys", text)
        self.assertIn("last 3 complete months", text)
        self.assertIn("key_registered", text)

    def test_roadmap_rules_things_out(self):
        # The "Not planned" section is what gives a metric proposal a quick answer.
        self.assertIn("## Not planned", read("ROADMAP.md"))

    def test_kind_promotion_criterion_is_written(self):
        # #258: "when does my kind get ranked" has a written answer, and the
        # roadmap points at it instead of listing it as an open decision.
        text = read("METHODOLOGY.md")
        self.assertIn("### Promoting a stored kind to the leaderboard", text)
        self.assertIn("**`unknown` and `other` are never promotable**", text)
        self.assertIn("**30 non-synthetic records**", text)
        self.assertIn("**3 distinct hives**", text)
        self.assertIn("**3 most recent complete calendar months**", text)
        self.assertIn("RANKED_KINDS", text)
        roadmap = read("ROADMAP.md")
        self.assertIn("Promoting a stored kind to the leaderboard", roadmap)
        self.assertNotIn("Next\ndecision: write the rule", roadmap)

    def test_promotion_rule_names_the_real_site_constant(self):
        # The rule tells a promotion PR to edit RANKED_KINDS; keep that true.
        self.assertIn("const RANKED_KINDS = [", read("site", "app.js"))

    def test_promotion_volume_floor_matches_cost_minimum_n(self):
        # The volume floor is defined as §4's cost minimum n; keep the two in step.
        self.assertIn("| Cost per merged PR | 30 |", read("METHODOLOGY.md"))


if __name__ == "__main__":
    unittest.main()
