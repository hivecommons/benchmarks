import os
import re
import unittest

WORKFLOW = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".github", "workflows", "pages.yml",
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


class PagesWorkflowTest(unittest.TestCase):
    """PR builds run PR-head code, so only the deploy job may hold pages/id-token write."""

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

    def assert_no_write(self, body):
        # Any write grant counts, however it is spelled: `pages: write`,
        # `pages: 'write'`, `{pages: write}` or `write-all`.
        text = "\n".join(body)
        self.assertNotIn("id-token", text)
        self.assertNotIn("write", text)

    def test_workflow_permissions_read_only(self):
        perms = self.top_level("permissions:")
        self.assertIn("contents: read", perms)
        self.assert_no_write(perms)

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

    def test_build_job_has_no_write(self):
        self.assert_no_write(self.job_permissions("build"))

    def test_deploy_job_has_pages_and_id_token(self):
        body = self.job_permissions("deploy")
        self.assertIn("id-token: write", body)
        self.assertIn("pages: write", body)

    def test_assemble_site_copies_pricing_schema(self):
        # The published site links to schema/pricing.json, so the Pages build must ship it.
        idx = next(i for i, l in enumerate(self.lines) if l.strip() == "- name: Assemble site")
        base = indent(self.lines[idx])
        run = []
        for nxt in self.lines[idx + 1:]:
            if nxt.strip() and indent(nxt) <= base:
                break
            run.append(nxt.split("#", 1)[0].strip())
        self.assertIn("cp schema/pricing.json _site/schema/", run)

    def test_pull_request_concurrency_group_differs(self):
        conc = self.top_level("concurrency:")
        group = [l for l in conc if l.startswith("group:")]
        self.assertEqual(len(group), 1)
        self.assertIn("pull_request", group[0])
        self.assertIn("pages-pr-", group[0])
        self.assertIn("'pages'", group[0])
        cancel = [l for l in conc if l.startswith("cancel-in-progress:")]
        self.assertEqual(len(cancel), 1)
        self.assertIn("pull_request", cancel[0])

    def test_stale_alert_wired_to_freshness_step(self):
        # The alert hops step id -> build output -> alert-on-stale `if:`. A broken
        # hop evaluates to empty, so the alert would silently never fire.
        build = self.job("build")
        stale = [l for l in build if l.startswith("stale:")]
        self.assertEqual(len(stale), 1, "build must export a stale output")
        m = re.search(r"steps\.([\w-]+)\.outcome == 'failure'", stale[0])
        self.assertIsNotNone(m, stale[0])
        self.assertIn("id: " + m.group(1), build, "stale reads a step id the build job lacks")
        idx = build.index("id: " + m.group(1))
        start = max(i for i in range(idx) if build[i].startswith("- "))
        end = next((i for i in range(idx, len(build)) if build[i].startswith("- ")), len(build))
        step = build[start:end]
        self.assertIn("continue-on-error: true", step, "a stale index must alert, not block the deploy")
        self.assertTrue(any(l.startswith("run:") and "scripts/check-freshness.py" in l for l in step), step)

        alert = self.job("alert-on-stale")
        self.assertIn("needs: build", alert)
        cond = [l for l in alert if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertIn("github.event_name == 'schedule'", cond[0])
        self.assertIn("needs.build.outputs.stale == 'true'", cond[0])
        self.assertEqual(self.job_permissions("alert-on-stale"), ["permissions:", "issues: write"])

    def test_silent_hives_alert_wired_to_per_hive_step(self):
        # Same hops as the stale alert: step id -> build output -> job `if:`.
        build = self.job("build")
        out = [l for l in build if l.startswith("silent_hives:")]
        self.assertEqual(len(out), 1, "build must export a silent_hives output")
        m = re.search(r"steps\.([\w-]+)\.outcome == 'failure'", out[0])
        self.assertIsNotNone(m, out[0])
        self.assertIn("id: " + m.group(1), build, "silent_hives reads a step id the build job lacks")
        idx = build.index("id: " + m.group(1))
        start = max(i for i in range(idx) if build[i].startswith("- "))
        end = next((i for i in range(idx, len(build)) if build[i].startswith("- ")), len(build))
        step = build[start:end]
        self.assertIn("continue-on-error: true", step, "a silent hive must alert, not block the deploy")
        run = [l for l in step if l.startswith("run:")]
        self.assertEqual(len(run), 1)
        self.assertIn("scripts/check-freshness.py --per-hive", run[0])

        alert = self.job("alert-on-silent-hives")
        self.assertIn("needs: build", alert)
        cond = [l for l in alert if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertIn("github.event_name == 'schedule'", cond[0])
        self.assertIn("needs.build.outputs.silent_hives == 'true'", cond[0])
        self.assertEqual(self.job_permissions("alert-on-silent-hives"), ["permissions:", "issues: write"])

    def test_pricing_drift_alert_wired_to_pricing_step(self):
        # Same hops as the stale alert: step id -> build output -> job `if:`.
        build = self.job("build")
        out = [l for l in build if l.startswith("pricing_drift:")]
        self.assertEqual(len(out), 1, "build must export a pricing_drift output")
        m = re.search(r"steps\.([\w-]+)\.outcome == 'failure'", out[0])
        self.assertIsNotNone(m, out[0])
        self.assertIn("id: " + m.group(1), build, "pricing_drift reads a step id the build job lacks")
        idx = build.index("id: " + m.group(1))
        start = max(i for i in range(idx) if build[i].startswith("- "))
        end = next((i for i in range(idx, len(build)) if build[i].startswith("- ")), len(build))
        step = build[start:end]
        self.assertIn("continue-on-error: true", step, "drift must alert, not block the deploy")
        run = [l for l in step if l.startswith("run:")]
        self.assertEqual(len(run), 1)
        self.assertIn("scripts/check-pricing-drift.py", run[0])
        self.assertIn("--fail-on-drift", run[0])
        self.assertIn("github.event_name == 'schedule'", run[0])

        alert = self.job("alert-on-pricing-drift")
        self.assertIn("needs: build", alert)
        cond = [l for l in alert if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertIn("github.event_name == 'schedule'", cond[0])
        self.assertIn("needs.build.outputs.pricing_drift == 'true'", cond[0])
        self.assertEqual(self.job_permissions("alert-on-pricing-drift"), ["permissions:", "issues: write"])

    def test_hive_ports_drift_alert_wired_to_ports_step(self):
        # Same hops as the pricing alert: step id -> build output -> job `if:`.
        build = self.job("build")
        out = [l for l in build if l.startswith("hive_ports_drift:")]
        self.assertEqual(len(out), 1, "build must export a hive_ports_drift output")
        m = re.search(r"steps\.([\w-]+)\.outcome == 'failure'", out[0])
        self.assertIsNotNone(m, out[0])
        self.assertIn("id: " + m.group(1), build, "hive_ports_drift reads a step id the build job lacks")
        idx = build.index("id: " + m.group(1))
        start = max(i for i in range(idx) if build[i].startswith("- "))
        end = next((i for i in range(idx, len(build)) if build[i].startswith("- ")), len(build))
        step = build[start:end]
        self.assertIn("continue-on-error: true", step, "drift must alert, not block the deploy")
        run = [l for l in step if l.startswith("run:")]
        self.assertEqual(len(run), 1)
        self.assertIn("scripts/check-hive-ports-drift.py", run[0])
        self.assertIn("--fail-on-drift", run[0])
        self.assertIn("github.event_name == 'schedule'", run[0])

        alert = self.job("alert-on-hive-ports-drift")
        self.assertIn("needs: build", alert)
        cond = [l for l in alert if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertIn("github.event_name == 'schedule'", cond[0])
        self.assertIn("needs.build.outputs.hive_ports_drift == 'true'", cond[0])
        self.assertEqual(self.job_permissions("alert-on-hive-ports-drift"), ["permissions:", "issues: write"])

    def test_quarantine_alert_wired_to_index_step(self):
        # build-index.sh surfaces the quarantine as the `quarantined` step
        # output; a broken hop (missing step id, renamed output) would make
        # the alert silently never fire while records quietly vanish (#181).
        build = self.job("build")
        out = [l for l in build if l.startswith("quarantined:")]
        self.assertEqual(len(out), 1, "build must export a quarantined output")
        m = re.search(r"steps\.([\w-]+)\.outputs\.quarantined", out[0])
        self.assertIsNotNone(m, out[0])
        self.assertIn("id: " + m.group(1), build, "quarantined reads a step id the build job lacks")
        idx = build.index("id: " + m.group(1))
        start = max(i for i in range(idx) if build[i].startswith("- "))
        end = next((i for i in range(idx, len(build)) if build[i].startswith("- ")), len(build))
        step = build[start:end]
        run = [l for l in step if l.startswith("run:")]
        self.assertEqual(len(run), 1)
        self.assertIn("scripts/build-index.sh", run[0])
        # A pull request run must fail when it quarantines, so a data PR that
        # drops records is red instead of silently incomplete.
        env = [l for l in step if l.startswith("FAIL_ON_QUARANTINE:")]
        self.assertEqual(len(env), 1, env)
        self.assertIn("github.event_name == 'pull_request'", env[0])

        alert = self.job("alert-on-quarantine")
        self.assertIn("needs: build", alert)
        cond = [l for l in alert if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertIn("github.event_name == 'schedule'", cond[0])
        self.assertIn("github.ref == 'refs/heads/main'", cond[0])
        self.assertIn("needs.build.outputs.quarantined != ''", cond[0])
        self.assertEqual(self.job_permissions("alert-on-quarantine"), ["permissions:", "issues: write"])
        # the quarantine list reaches the issue through env, not ${{ }} in run:
        # the lines carry record-controlled text.
        self.assertIn("QUARANTINED: ${{ needs.build.outputs.quarantined }}",
                      "\n".join(alert))

    def test_every_referenced_build_output_is_declared(self):
        # An undeclared job output reads as the empty string, silently (#195).
        declared = {l.split(":", 1)[0] for l in self.job("build") if re.match(r"\w+:", l)}
        used = set(re.findall(r"needs\.build\.outputs\.(\w+)", "\n".join(self.lines)))
        self.assertIn("quarantined_count", used)
        self.assertEqual(sorted(used - declared), [], "needs.build.outputs.* not declared in build outputs")

    def test_recover_quarantine_wired_to_quarantine_output(self):
        self.assertTrue(any(l.startswith("quarantined:") for l in self.job("build")))
        cond = self._recover("recover-quarantine")
        self.assertIn("github.event_name == 'schedule'", cond)
        self.assertIn("github.ref == 'refs/heads/main'", cond)
        self.assertIn("needs.build.result == 'success'", cond)
        self.assertIn("needs.build.outputs.quarantined == ''", cond)
        # The close job finds the issue by exact title, so it must be the title the alert opens.
        opened, closed = ([l for l in self.job(n) if l.startswith("title=")]
                          for n in ("alert-on-quarantine", "recover-quarantine"))
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened, closed)

    def _recover(self, name):
        job = self.job(name)
        self.assertIn("needs: [build, deploy]", job)
        cond = [l for l in job if l.startswith("if:")]
        self.assertEqual(len(cond), 1)
        self.assertEqual(self.job_permissions(name), ["permissions:", "issues: write"])
        return cond[0]

    def test_recover_on_success_wired_to_build_and_deploy(self):
        cond = self._recover("recover-on-success")
        self.assertIn("needs.build.result == 'success'", cond)
        self.assertIn("needs.deploy.result == 'success'", cond)
        self.assertIn("github.event_name == 'schedule'", cond)
        self.assertIn("github.ref == 'refs/heads/main'", cond)

    def test_recover_stale_wired_to_stale_output(self):
        # Must read the same build output alert-on-stale reads, or recovery is silently dead.
        self.assertTrue(any(l.startswith("stale:") for l in self.job("build")))
        cond = self._recover("recover-stale")
        self.assertIn("github.event_name == 'schedule'", cond)
        self.assertIn("needs.build.result == 'success'", cond)
        self.assertIn("needs.build.outputs.stale != 'true'", cond)

    def test_recover_silent_hives_wired_to_silent_hives_output(self):
        self.assertTrue(any(l.startswith("silent_hives:") for l in self.job("build")))
        cond = self._recover("recover-silent-hives")
        self.assertIn("github.event_name == 'schedule'", cond)
        self.assertIn("needs.build.result == 'success'", cond)
        self.assertIn("needs.build.outputs.silent_hives != 'true'", cond)
        # The close job finds the issue by exact title, so it must be the title the alert opens.
        opened, closed = ([l for l in self.job(n) if l.startswith("title=")]
                          for n in ("alert-on-silent-hives", "recover-silent-hives"))
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened, closed)

    def test_recover_pricing_drift_wired_to_drift_output(self):
        self.assertTrue(any(l.startswith("pricing_drift:") for l in self.job("build")))
        cond = self._recover("recover-pricing-drift")
        self.assertIn("github.event_name == 'schedule'", cond)
        self.assertIn("needs.build.result == 'success'", cond)
        self.assertIn("needs.build.outputs.pricing_drift != 'true'", cond)

    def test_recover_hive_ports_drift_wired_to_drift_output(self):
        self.assertTrue(any(l.startswith("hive_ports_drift:") for l in self.job("build")))
        cond = self._recover("recover-hive-ports-drift")
        self.assertIn("github.event_name == 'schedule'", cond)
        self.assertIn("needs.build.result == 'success'", cond)
        self.assertIn("needs.build.outputs.hive_ports_drift != 'true'", cond)
        # The close job finds the issue by exact title, so it must be the title
        # the alert opens.
        opened, closed = ([l for l in self.job(n) if l.startswith("title=")]
                          for n in ("alert-on-hive-ports-drift", "recover-hive-ports-drift"))
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened, closed)

    def test_issue_titles_matched_via_jq_arg(self):
        # The title lives in one shell variable; jq must not hardcode a second copy.
        text = "\n".join(self.lines)
        self.assertNotRegex(text, r"select\(\.title == \"")
