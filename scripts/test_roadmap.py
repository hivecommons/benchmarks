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

    def test_roadmap_tracks_in_flight_operations_issues(self):
        text = read("ROADMAP.md")
        for n in (193, 196, 199, 204):
            self.assertIn("#%d" % n, text, n)

    def test_roadmap_documents_producer_path(self):
        # The non-Hive producer path names the minimum record, the validation
        # command and the schema it is built against.
        text = read("ROADMAP.md")
        self.assertIn("A non-Hive producer path", text)
        self.assertIn("schema/result.schema.json", text)
        self.assertIn("scripts/validate.py", text)

    def test_roadmap_states_reported_cost_decision(self):
        text = read("ROADMAP.md")
        self.assertIn("cost.basis = reported", text)
        self.assertIn("fleet_model_median", text)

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
