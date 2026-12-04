import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DISCORD = "https://hivecommons.dev/discord"
MEETING = "https://docs.hivecommons.dev/docs/community/meetings"


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class CommunityLinksTest(unittest.TestCase):
    """Newcomers find starter issues and a place to ask from CONTRIBUTING and the issue chooser."""

    def test_contributing_points_at_starter_labels(self):
        text = read("CONTRIBUTING.md")
        self.assertIn("label%3A%22good+first+issue%22", text)
        self.assertIn("label%3A%22help+wanted%22", text)

    def test_contributing_links_issue_forms(self):
        text = read("CONTRIBUTING.md")
        for form in ("submit-result.yml", "propose-metric.yml"):
            self.assertIn("issues/new?template=" + form, text)
            self.assertTrue(os.path.isfile(os.path.join(ROOT, ".github", "ISSUE_TEMPLATE", form)), form)

    def test_contributing_links_discord_and_meeting(self):
        text = read("CONTRIBUTING.md")
        self.assertIn(DISCORD, text)
        self.assertIn(MEETING, text)

    def test_issue_chooser_links_discord_and_meeting(self):
        text = read(".github", "ISSUE_TEMPLATE", "config.yml")
        self.assertIn("url: " + DISCORD, text)
        self.assertIn("url: " + MEETING, text)

    def test_runbook_links_postmortem_form(self):
        form = os.path.join(ROOT, ".github", "ISSUE_TEMPLATE", "postmortem.yml")
        self.assertTrue(os.path.isfile(form))
        self.assertIn("ISSUE_TEMPLATE/postmortem.yml", read("runbooks", "pages-deploy-failed.md"))


if __name__ == "__main__":
    unittest.main()
