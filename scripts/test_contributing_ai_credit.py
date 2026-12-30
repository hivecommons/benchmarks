import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WORKFLOW = (".github", "workflows", "ai-credit-check.yml")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class ContributingAiCreditTest(unittest.TestCase):
    """A red ai-credit check must point at a policy CONTRIBUTING.md states (#237)."""

    def test_contributing_documents_the_ai_credit_check(self):
        text = read("CONTRIBUTING.md")
        # The job name the contributor sees on the red check...
        self.assertIn("No AI credit lines in commits", text)
        # ...and the caller workflow that runs it, so the rule is findable.
        self.assertIn("ai-credit-check.yml", text)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, *WORKFLOW)), os.path.join(*WORKFLOW))

    def test_ai_credit_workflow_still_runs_the_shared_check(self):
        # The doc names the check; the workflow it points at must still call
        # the shared reusable workflow, not have been renamed or emptied.
        workflow = read(*WORKFLOW)
        self.assertIn("reusable-ai-credit-check.yml@", workflow)


if __name__ == "__main__":
    unittest.main()
