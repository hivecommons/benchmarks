import os
import re
import unittest

WORKFLOW = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".github", "workflows", "live-verify.yml",
)


def indent(line):
    return len(line) - len(line.lstrip(" "))


def block(lines, start, header):
    """Return the lines nested under the first line at or after `start` equal to `header` (stripped)."""
    for i in range(start, len(lines)):
        line = lines[i]
        if line.strip() == header and not line.lstrip().startswith("#"):
            base = indent(line)
            body = []
            for nxt in lines[i + 1:]:
                if nxt.strip() and indent(nxt) <= base:
                    break
                body.append(nxt.split("#", 1)[0].strip())
            return i, [b for b in body if b]
    return -1, None


class LiveVerifyWorkflowTest(unittest.TestCase):
    """The monitor must alert on its own failures, not only on the site's."""

    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW, encoding="utf-8") as fh:
            cls.lines = fh.read().splitlines()

    def top_level(self, header):
        top = [l for l in self.lines if l.strip() and indent(l) == 0]
        self.assertIn(header, [l.strip() for l in top])
        return block(self.lines, 0, header)[1]

    def job(self, name):
        self.top_level("jobs:")
        idx, _ = block(self.lines, 0, "jobs:")
        idx, body = block(self.lines, idx, name + ":")
        self.assertIsNotNone(body, name)
        return body

    def job_permissions(self, name):
        """The job's own `permissions` key (inline value or nested block), never its steps."""
        jobs_idx, _ = block(self.lines, 0, "jobs:")
        job_idx, _ = block(self.lines, jobs_idx, name + ":")
        self.assertGreaterEqual(job_idx, 0, name)
        base = indent(self.lines[job_idx])
        key_indent, out, inside = None, [], False
        for line in self.lines[job_idx + 1:]:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if indent(line) <= base:
                break
            if key_indent is None:
                key_indent = indent(line)
            if indent(line) == key_indent:
                inside = line.strip().startswith("permissions")
            if inside:
                out.append(line.split("#", 1)[0].strip())
        return out

    def test_workflow_permissions_read_only(self):
        perms = self.top_level("permissions:")
        self.assertIn("contents: read", perms)
        self.assertNotIn("write", "\n".join(perms))

    def test_verify_holds_no_issue_write(self):
        # The reporting moved to its own job, so the checks run with read-only tokens.
        self.assertEqual(self.job_permissions("verify"), [])

    def test_verify_exports_step_outcomes(self):
        # The report job reads these outputs; a broken hop silently kills every alert.
        verify = self.job("verify")
        for out in ("fetch:", "page:", "recent:", "stale:"):
            exported = [l for l in verify if l.startswith(out)]
            self.assertEqual(len(exported), 1, "verify must export a " + out + " output")
            m = re.search(r"steps\.([\w-]+)\.outcome", exported[0])
            self.assertIsNotNone(m, exported[0])
            self.assertIn("id: " + m.group(1), verify, out + " reads a step id the verify job lacks")

    def test_verify_steps_alert_instead_of_failing(self):
        verify = self.job("verify")
        for step_id in ("fetch", "page", "recent", "stale"):
            idx = verify.index("id: " + step_id)
            start = max(i for i in range(idx) if verify[i].startswith("- "))
            end = next((i for i in range(idx, len(verify)) if verify[i].startswith("- ")), len(verify))
            step = verify[start:end]
            self.assertIn("continue-on-error: true", step,
                          "a verification failure must alert, not fail the run")

    def test_report_wired_to_verify_outputs(self):
        report = self.job("report")
        self.assertIn("needs: verify", report)
        cond = [l for l in report if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertIn("always()", cond[0])
        self.assertIn("failure()", cond[0], "a failed verify job must still reach the report job")
        for out in ("fetch", "page", "recent", "stale"):
            self.assertIn("needs.verify.outputs.%s == 'failure'" % out, cond[0])
            self.assertIn("needs.verify.outputs.%s }}" % out, "\n".join(report),
                          out + " outcome must cross the job boundary via env")
        self.assertEqual(self.job_permissions("report"), ["permissions:", "issues: write"])

    def test_alert_on_failure_wired_to_verify_report_and_recover(self):
        # The monitor's own exit path: a red run must raise an issue (#122).
        # `recover` is a need too (#280): job-level `failure()` sees only the
        # job's direct needs, so a red recover sibling would leave the run red
        # with no issue. always() keeps a skipped sibling from masking a
        # failed one.
        alert = self.job("alert-on-failure")
        self.assertIn("needs: [verify, report, recover]", alert)
        cond = [l for l in alert if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertIn("always()", cond[0],
                      "a skipped sibling must not mask a failed one")
        self.assertIn("contains(needs.*.result, 'failure')", cond[0],
                      "a failed recover sibling must fire the watcher, not "
                      "only a failed verify or report")
        self.assertIn("github.event_name == 'schedule'", cond[0])
        self.assertEqual(self.job_permissions("alert-on-failure"), ["permissions:", "issues: write"])
        self.assertIn("gh issue create", "\n".join(alert))
        self.assertIn("gh issue comment", "\n".join(alert),
                      "a repeat failure must comment on the open issue, not open a duplicate")
        body = [l for l in alert if l.startswith('--body "The live-verify run itself failed')]
        self.assertEqual(len(body), 1)
        for job in ("the report step", "the recover job"):
            self.assertIn(job, body[0], "the issue body must name every watched job (#280)")

    def test_recover_closes_alerts_only_after_passing_checks(self):
        # An alert left open suppresses the next outage's issue.
        recover = self.job("recover")
        text = "\n".join(recover)
        self.assertIn("needs: [verify, report]", recover)
        cond = [l for l in recover if l.startswith("if:")]
        self.assertIn("needs.verify.result == 'success'", cond[0])
        self.assertIn("needs.report.result == 'skipped'", cond[0],
                      "a healthy run skips report and must still recover")
        for out in ("FETCH", "PAGE", "RECENT"):
            self.assertIn('[ "$%s" = "success" ]' % out, text)
        for title in ("live-verify run failed", "live site failed verification"):
            self.assertIn('close_issue "benchmarks: %s"' % title, text)
        self.assertEqual(self.job_permissions("recover"), ["permissions:", "issues: write"])

    def test_issue_titles_matched_via_jq_arg(self):
        # The title lives in one shell variable; jq must not hardcode a second copy.
        text = "\n".join(self.lines)
        self.assertNotRegex(text, r"select\(\.title == \"")

    def test_runbook_covers_stale_alert_during_failed_deploys(self):
        # The stale step reads the served index, so red deploys trip it too and
        # on-call must not be sent to the publisher on the issue body alone.
        with open(os.path.join(os.path.dirname(os.path.dirname(WORKFLOW)), "..",
                               "runbooks", "pages-deploy-failed.md"), encoding="utf-8") as fh:
            detect = fh.read().split("## Detect", 1)[1]
        bullet = detect.split("- `benchmarks: no new fleet records in 24h`", 1)[1].split("\n- ", 1)[0]
        self.assertIn("run: python3 scripts/check-freshness.py live-index.json", self.job("verify"))
        for needed in ("failing deploys raise this issue too", "`pages: build or deploy failed`",
                       "[Triage](#triage)"):
            self.assertIn(needed, " ".join(bullet.split()))


if __name__ == "__main__":
    unittest.main()
