import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNBOOK = os.path.join(REPO, "runbooks", "pages-deploy-failed.md")
RUNBOOKS_README = os.path.join(REPO, "runbooks", "README.md")
PAGES = os.path.join(REPO, ".github", "workflows", "pages.yml")
LIVE_VERIFY = os.path.join(REPO, ".github", "workflows", "live-verify.yml")


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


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


def job_body(lines, name):
    jobs_idx, _ = block(lines, 0, "jobs:")
    _, body = block(lines, jobs_idx, name + ":")
    return body


def job_names(lines):
    jobs_idx, _ = block(lines, 0, "jobs:")
    return [l.strip()[:-1] for l in lines[jobs_idx + 1:]
            if l.strip() and indent(l) == 2 and l.strip().endswith(":")]


def alert_titles(lines):
    """Issue titles a workflow opens or looks up by exact title."""
    text = "\n".join(lines)
    titles = set(re.findall(r'title="([^"]+)"', text))
    titles |= set(re.findall(r'open_issue "([^"]+)"', text))
    return titles


class RunbookPagesDeployFailedTest(unittest.TestCase):
    """The runbook's checkable claims are pinned to the workflows it describes.

    Every drift in this runbook so far was found by reading it against the
    workflow by hand. These tests fail the build instead: change the workflows
    or the runbook, and this file must be updated in the same PR.
    """

    @classmethod
    def setUpClass(cls):
        cls.runbook = read(RUNBOOK)
        cls.pages_lines = read(PAGES).splitlines()
        cls.live_lines = read(LIVE_VERIFY).splitlines()
        cls.detect = cls.runbook.split("## Detect", 1)[1].split("\n## ", 1)[0]
        cls.after = cls.runbook.split("## After the incident", 1)[1].split("\n## ", 1)[0]

    def detect_bullets(self):
        """(title, bullet text) for each issue the Detect section says can open."""
        out = []
        for m in re.finditer(r"^- `([^`]+)`:", self.detect, re.M):
            rest = self.detect[m.end():]
            out.append((m.group(1), rest.split("\n- ", 1)[0]))
        return out

    def step_body(self, build, step_name):
        i = build.index("- name: " + step_name)
        rest = build[i + 1:]
        end = next((j for j, l in enumerate(rest) if l.startswith("- ")), len(rest))
        return rest[:end]

    def test_detect_lists_exactly_the_issues_the_workflows_open(self):
        # Two-way parity: a new alert title without a Detect bullet is an alert
        # on-call cannot triage; a Detect bullet without a workflow is fiction.
        opened = alert_titles(self.pages_lines) | alert_titles(self.live_lines)
        self.assertEqual(set(t for t, _ in self.detect_bullets()), opened)
        self.assertIn("Nine issues can open on their own", self.detect)
        self.assertEqual(len(opened), 9)

    def test_repeat_comment_behavior_of_every_alert_job(self):
        # The After-the-incident paragraph tells on-call to check an open issue's
        # comments for a second outage. Which jobs actually comment on a repeat
        # failure is workflow structure, not prose: pin it per job.
        for name in ("alert-on-failure", "alert-on-stale", "alert-on-pricing-drift",
                     "alert-on-hive-ports-drift", "alert-on-quarantine",
                     "alert-on-alert-failure"):
            self.assertIn("gh issue comment", "\n".join(job_body(self.pages_lines, name)), name)
        self.assertNotIn("gh issue comment",
                         "\n".join(job_body(self.pages_lines, "alert-on-silent-hives")))
        self.assertIn("gh issue comment", "\n".join(job_body(self.live_lines, "alert-on-failure")))
        self.assertNotIn("gh issue comment", "\n".join(job_body(self.live_lines, "report")),
                         "open_issue must stay silent on an already-open issue")

    def test_after_the_incident_states_the_repeat_comment_exceptions(self):
        # The paragraph must name both no-repeat-comment cases: the silent-hives
        # issue and the issues live-verify opens for the served site (open_issue
        # no-ops when its issue is already open), while live-verify run failed
        # does comment (its alert-on-failure has the comment branch above).
        para = next(p for p in self.after.split("\n\n")
                    if "repeat failure comments its run URL" in p)
        flat = " ".join(para.split())
        self.assertIn(
            "or `benchmarks: live-verify run failed` is open, a repeat failure comments its run URL",
            flat)
        self.assertIn("Two cases get no repeat comments: the silent-hives issue", flat)
        self.assertIn("and the issues `live-verify` opens for the served site", flat)
        # The step the paragraph sends on-call to read must exist in pages.yml.
        self.assertIn("`Per-hive freshness`", flat)
        self.assertIn("- name: Per-hive freshness", "\n".join(self.pages_lines))

    def test_closes_list_matches_the_recover_jobs(self):
        # "The `pages` workflow closes seven of the alert issues": the seven
        # titles the runbook lists must be exactly the titles the recover-*
        # jobs close.
        closes = re.findall(r"^- `([^`]+)` closes", self.after, re.M)
        recovered = set()
        for name in job_names(self.pages_lines):
            if name.startswith("recover"):
                recovered |= set(re.findall(r'title="([^"]+)"',
                                            "\n".join(job_body(self.pages_lines, name) or [])))
        self.assertEqual(set(closes), recovered)
        self.assertEqual(len(closes), 7)

    def test_alert_job_failure_claims_pin_the_watchers(self):
        # #235: `failure()` in a job-level `if` sees only the job's direct
        # needs, so `pages: build or deploy failed` (needs build and deploy)
        # cannot cover a red alert-on-* or recover-* job. The runbook must
        # scope that bullet to build and deploy, route an alert-job failure to
        # its own title, and say what is at stake while the job is red.
        build_deploy = " ".join(dict(self.detect_bullets())["pages: build or deploy failed"].split())
        self.assertIn("failed in its `build` or `deploy` job", build_deploy)
        self.assertIn("opens `pages: an alert job failed`", build_deploy)
        alert = " ".join(dict(self.detect_bullets())["pages: an alert job failed"].split())
        self.assertIn("an `alert-on-*` or `recover-*` job", alert)
        self.assertIn("(`alert-on-alert-failure`)", alert)
        self.assertIn("up to 24h", alert)
        self.assertIn("suppresses the next alert of its class", alert)
        # Nothing watches the watcher: if alert-on-alert-failure itself is the
        # job that failed, the run is red with no issue open, so the Detect
        # entry must say so or that red run reads as "no issue was needed".
        self.assertIn("Nothing watches the watcher itself", alert)
        # The failure and its recovery must both be documented in After the
        # incident, with the job that closes named as the one that opens. The
        # close is nightly-only: eight watched jobs never run on a `main`
        # push, so a push-run close would vouch for jobs it merely skipped.
        self.assertIn("`pages: an alert job failed` closes when a nightly scheduled run",
                      " ".join(self.after.split()))
        self.assertIn("A `main` push run cannot close it",
                      " ".join(self.after.split()))
        self.assertIn("(`recover-alert-failure`)", self.after)

    def test_watchers_need_every_job_the_detect_text_names(self):
        # #280: the Detect text promises an issue for a red alert-on-* or
        # recover-* job (pages) and for a red report or recover job
        # (live-verify), so each watcher's `needs` must list exactly those jobs.
        def needs_of(lines, name):
            for line in job_body(lines, name):
                if line.startswith("needs:"):
                    return set(re.findall(r"[\w-]+", line[len("needs:"):]))
            self.fail("no needs: in " + name)

        pages_watched = needs_of(self.pages_lines, "alert-on-alert-failure")
        expected = {n for n in job_names(self.pages_lines)
                    if n.startswith(("alert-on-", "recover"))}
        expected -= {"alert-on-alert-failure"}
        self.assertEqual(pages_watched, expected)
        self.assertIn("recover-alert-failure", pages_watched)
        live_watched = needs_of(self.live_lines, "alert-on-failure")
        self.assertEqual(live_watched, {"verify", "report", "recover"})
        live_if = [l for l in job_body(self.live_lines, "alert-on-failure")
                   if l.startswith("if:")][0]
        self.assertIn("always() && contains(needs.*.result, 'failure')", live_if)
        live = " ".join(dict(self.detect_bullets())["benchmarks: live-verify run failed"].split())
        self.assertIn("or the `recover` job that closes them", live)

    def test_live_verify_closes_its_own_two(self):
        closed = set(re.findall(r'close_issue "([^"]+)"', "\n".join(self.live_lines)))
        self.assertEqual(closed, {"benchmarks: live-verify run failed",
                                  "benchmarks: live site failed verification"})
        for title in closed:
            self.assertIn("`%s`" % title, self.after, title)

    def test_ports_drift_covers_the_data_contracts(self):
        # #275: the ports check also pins the evidence-bundle fields, the
        # launch-cost store shape and the cost-ref spelling. The runbook's
        # Re-sync section and the alert issue body must name them and their
        # repo-side declarations, or on-call hits an unnamed drift class.
        section = self.runbook.split("### Re-sync the hive ports", 1)[1].split("\n### ", 1)[0]
        flat = " ".join(section.split())
        for phrase in ("evidence-bundle field", "launch-cost store", "cost-ref spelling",
                       "BUNDLE_FIELDS", "LAUNCH_STORE_SHAPE",
                       "KNOWN_BUNDLE_DIFFERENCES", "KNOWN_STORE_DIFFERENCES",
                       "KNOWN_COST_REF_DIFFERENCES"):
            self.assertIn(phrase, flat)
        alert = " ".join(" ".join(job_body(self.pages_lines, "alert-on-hive-ports-drift")).split())
        self.assertIn("evidence-bundle field list (BUNDLE_FIELDS)", alert)
        self.assertIn("launch-cost store shape (LAUNCH_STORE_SHAPE)", alert)
        self.assertIn("cost-ref spelling", alert)

    def test_runbooks_readme_ports_drift_bullet_names_the_data_contracts(self):
        # The index summary must not understate the gate: the drift classes
        # are logic ports and the three hand-parsed data contracts, so a
        # reader scanning the index knows a bundle-field or store-shape
        # difference opens the same issue.
        readme = read(RUNBOOKS_README)
        seg = readme.split("`benchmarks: the model-id and harness ports have drifted from", 1)[1]
        flat = " ".join(seg.split())
        for phrase in ("Python ports of hive's Go logic", "hive's own test tables",
                       "hive-owned data contracts", "evidence-bundle fields",
                       "launch-cost store shape", "cost-ref spelling",
                       "hive's bundle schema and store writer structs"):
            self.assertIn(phrase, flat, phrase)

    def test_schedules_are_hourly_and_nightly(self):
        # The runbook calls live-verify "hourly" and the pages rebuild "nightly".
        lv = re.findall(r"cron: '([^']+)'", "\n".join(self.live_lines))
        self.assertEqual(len(lv), 1)
        self.assertRegex(lv[0], r"^\d+ \* \* \* \*$")
        pg = re.findall(r"cron: '([^']+)'", "\n".join(self.pages_lines))
        self.assertEqual(len(pg), 1)
        self.assertRegex(pg[0], r"^\d+ \d+ \* \* \*$")
        self.assertIn("hourly `live-verify`", self.runbook)
        self.assertIn("nightly scheduled run", self.runbook)

    def test_manual_redeploy_command_needs_workflow_dispatch(self):
        # The Mitigate section's `gh workflow run pages` fails without a
        # workflow_dispatch trigger on the pages workflow.
        self.assertIn("gh workflow run pages --repo hivecommons/benchmarks --ref main",
                      self.runbook)
        self.assertIn("workflow_dispatch:", "\n".join(self.pages_lines))

    def test_rollback_lists_only_runs_that_deploy(self):
        # A pull_request run skips deploy and a schedule run repeats the
        # freshness checks, so the rerun candidates must be main push runs.
        rollback = self.runbook.split("## Rollback", 1)[1].split("\n## ", 1)[0]
        cmd = next(l for l in rollback.splitlines() if l.startswith("gh run list"))
        self.assertIn("--branch main", cmd)
        self.assertIn("--event push", cmd)
        self.assertIn("if: github.event_name != 'pull_request'",
                      job_body(self.pages_lines, "deploy"))

    def test_rollback_confirms_the_rerun_deployed(self):
        # #210: a re-run waits in the `pages` concurrency group, where the next
        # push cancels it, so Rollback must warn, watch the re-run, and compare
        # the served commit with the good run's (not with main's head).
        _, group = block(self.pages_lines, 0, "concurrency:")
        self.assertIn("group: ${{ github.event_name == 'pull_request' && "
                      "format('pages-pr-{0}', github.event.pull_request.number) || 'pages' }}", group)
        self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", group)
        # `queue: max` would keep up to 100 pending runs and make the warning false.
        self.assertFalse([l for l in group if l.startswith("queue:")])
        rollback = self.runbook.split("## Rollback", 1)[1].split("\n## ", 1)[0]
        flat = " ".join(rollback.split())
        self.assertIn("the pending run of the `pages` concurrency group, and the next push to "
                      "`main` cancels it", flat)
        self.assertIn("If it ends `cancelled`, issue the same `gh run rerun` again", flat)
        steps = ["gh run rerun <good-run-id>", "gh run watch <good-run-id>",
                 "gh run view <good-run-id>", "| jq -r .source_commit"]
        at = [rollback.find("\n" + s) if s.startswith("gh") else rollback.find(s) for s in steps]
        self.assertNotIn(-1, at)
        self.assertEqual(at, sorted(at))
        self.assertIn("--exit-status", rollback)
        self.assertIn("--json headSha", rollback)
        # Detect calls `cancelled` normal; it must except the rollback re-run.
        self.assertIn("`cancelled` there means the rollback did not deploy",
                      " ".join(self.detect.split()))
        # source_commit is the run's own commit, which a re-run keeps.
        builder = read(os.path.join(REPO, "scripts", "build-index.py"))
        self.assertIn('"source_commit": os.environ.get("GITHUB_SHA"', builder)

    def test_push_runs_never_check_freshness(self):
        # Detect promises it for the `pages` workflow; the freshness steps must
        # really be schedule-only.
        self.assertIn("push runs never check freshness", self.detect)
        build = job_body(self.pages_lines, "build")
        for step in ("Fleet records freshness", "Per-hive freshness"):
            self.assertIn("if: github.event_name == 'schedule'",
                          "\n".join(self.step_body(build, step)), step)
        # Manual and pull request runs of `pages` open no issue either: the
        # failure alert runs on schedule or main pushes only.
        cond = [l for l in job_body(self.pages_lines, "alert-on-failure") if l.startswith("if:")]
        self.assertIn("github.event_name == 'schedule'", cond[0])
        self.assertIn("github.event_name == 'push'", cond[0])

    def test_manual_live_verify_dispatch_opens_and_closes_issues(self):
        # #214: Detect says a manually dispatched `live-verify` run opens the
        # same issues as a scheduled one and closes them on a passing run,
        # while the "manual runs open no issue" claim holds only for `pages`.
        # Pin every half: the trigger, the un-gated report/recover jobs, the
        # schedule-only alert-on-failure, and the scoped runbook sentence.
        self.assertIn("workflow_dispatch:", "\n".join(self.live_lines))
        for job in ("report", "recover"):
            cond = [l for l in job_body(self.live_lines, job) if l.startswith("if:")]
            self.assertTrue(cond, job)
            self.assertNotIn("github.event_name", cond[0],
                             "%s must stay un-gated: a manual dispatch opens and closes too" % job)
        alert = [l for l in job_body(self.live_lines, "alert-on-failure") if l.startswith("if:")]
        self.assertIn("github.event_name == 'schedule'", alert[0])
        flat = " ".join(self.detect.split())
        self.assertIn("In the `pages` workflow, manual and pull request runs open no issue", flat)
        self.assertIn("a manually dispatched run opens the same issues as a scheduled one", flat)
        self.assertIn("closes the same ones a scheduled pass closes", flat)

    def test_served_site_age_threshold_matches_the_workflow(self):
        # Detect says the served index is flagged "older than 26h"; the workflow
        # computes that from its own constant, so they must move together.
        m = re.search(r"-gt \$\(\((\d+) \* 3600\)\)", "\n".join(self.live_lines))
        self.assertIsNotNone(m)
        bullet = dict(self.detect_bullets())["benchmarks: live site failed verification"]
        self.assertIn("older than %sh" % m.group(1), bullet)

    def test_detect_names_jobs_that_really_open_the_issue(self):
        # A Detect bullet that names a workflow job must name one in a workflow
        # that can open that issue, so a renamed job cannot survive in the runbook.
        for title, bullet in self.detect_bullets():
            for jid in re.findall(r"`(alert-on-[a-z-]+|report)`", bullet):
                creators = [lines for lines in (self.pages_lines, self.live_lines)
                            if title in alert_titles(lines)]
                self.assertTrue(creators, title)
                self.assertTrue(any(jid in job_names(lines) for lines in creators),
                                "%s names %s, which no opening workflow has" % (title, jid))

    def test_runbook_script_paths_exist(self):
        # Triage and Mitigate send on-call to run these; a moved script must not
        # stay in the runbook.
        for path in set(re.findall(r"`(scripts/[\w./-]+)`", self.runbook)):
            self.assertTrue(os.path.isfile(os.path.join(REPO, path)), path)

    def test_invalid_json_row_quotes_the_message_the_builder_prints(self):
        builder = read(os.path.join(REPO, "scripts", "build-index.py"))
        self.assertIn('f"{path}: not valid JSON: {e}"', builder)
        self.assertIn("a traceback ending `<file>: not valid JSON`", self.runbook)

    def test_hub_status_unavailable_warning_is_pinned_to_the_script(self):
        # Detect tells on-call to look for the warning check-freshness prints
        # when --hub-status cannot be read; either side reworded alone
        # strands the other.
        script = read(os.path.join(REPO, "scripts", "check-freshness.py"))
        self.assertIn('"\\n::warning::hub status unavailable (no readable last_contact in --hub-status file): "',
                      script)
        self.assertIn("`::warning::hub status unavailable`", self.runbook)

    def test_never_published_case_is_pinned_to_the_script(self):
        # #199: the section labels on-call greps the named (local) output for,
        # the Detect bullet and alert body that send them to the case, and the
        # privacy rule that keeps never-published hive ids out of the public
        # workflow log (review on #204): the script must withhold them by
        # default and the runbook must say how to name them locally.
        script = read(os.path.join(REPO, "scripts", "check-freshness.py"))
        flat = " ".join(self.detect.split())
        for label in ("never published:", "never published, not alerted:"):
            self.assertIn('"%s"' % label, script)
            self.assertIn("`%s`" % label, flat)
        self.assertIn("hub_records={", script)
        self.assertIn("`hub_records`", flat)
        self.assertIn('ap.add_argument("--name-unpublished"', script)
        self.assertIn("hive ids withheld", script)
        self.assertIn("--name-unpublished", flat)
        self.assertIn("withholds their ids", flat)
        bullet = " ".join(dict(self.detect_bullets())["benchmarks: a hive has not published in 14d"].split())
        self.assertIn("never had a record in the index", bullet)
        self.assertIn("one hive never published case below", bullet)
        self.assertIn("- One hive never published:", self.detect)
        self.assertIn("one hive never published", "\n".join(job_body(self.pages_lines, "alert-on-silent-hives")))

    def test_backfill_exit_conditions_are_pinned_to_the_script(self):
        # #216: the Detect paragraph tells on-call what a nonzero exit from
        # the manual backfill means before they investigate the hive itself.
        # The script exits 1 in six cases; the runbook must name each one,
        # so a new exit (the #179 launch-cost failure was the first to be
        # left off the list; the #234 meta capture failure was the second)
        # cannot silently strand the operator on a two-condition contract.
        script = read(os.path.join(REPO, "scripts", "backfill-from-cluster.sh"))
        seg = self.detect.split("manual backfill", 1)[1].split("The data cannot say", 1)[0]
        flat = " ".join(seg.split())
        # Each exit-1 site prints an ERROR line naming its condition; the
        # runbook paragraph must name it too.
        for err, claim in (
            ("ERROR: no hive-hosted-* namespaces matched on any context",
             "no hive-hosted-* namespace matched at all"),
            ("ERROR: scrape incomplete, no evidence from:",
             "a namespace matched but produced no evidence"),
            ("ERROR $ctx/$ns: convert-evidence.py failed",
             "`convert-evidence.py` failed for a namespace"),
            ("ERROR: meta capture failed for:",
             "the meta capture failed for a namespace that scraped ok"),
            ("ERROR: launch-cost fetch failed for:",
             "the launch-cost fetch failed for a namespace that scraped ok"),
            ("ERROR: no signing key in the registry for:",
             "no signing key was in the registry for a namespace that scraped ok"),
        ):
            self.assertIn(err, script, err)
            self.assertIn(claim, flat, claim)
        # Every exit-1 site is named above: a seventh exit fails here until
        # the runbook lists it.
        self.assertEqual(len(re.findall(r"^ *exit 1$", script, re.M)), 6)
        # The meta exit writes nothing for the hive (it would be re-keyed);
        # the launch-cost exit is the one case where the records exist: the
        # paragraph must say so, or on-call re-scrapes a healthy hive.
        self.assertIn("records were not written", flat)
        self.assertIn("records were still written, but without attributed cost", flat)
        self.assertIn("fleet-median", flat)

    def test_backfill_timeout_bounds_are_pinned_to_the_script(self):
        # #257: #236 bounded every kubectl call, but the Detect paragraph
        # stated the per-namespace outcome contract without the bound it
        # rests on. The macOS exception (stock macOS has no timeout(1), so
        # the execs run unbounded and a wedged pod can still hang the run
        # with no outcome recorded) and the three env-overridable bounds
        # must stay next to that contract, or an operator on macOS or a
        # slow link follows the re-run advice into the very hang #233
        # filed and the bounds exist to prevent.
        script = read(os.path.join(REPO, "scripts", "backfill-from-cluster.sh"))
        seg = self.detect.split("manual backfill", 1)[1].split("The data cannot say", 1)[0]
        flat = " ".join(seg.split())
        # The script really bounds every call, warns when it cannot, and
        # reads each bound from its env var with the documented default.
        self.assertIn("--request-timeout", script)
        self.assertIn("TIMEOUT_BIN=$(command -v timeout || true)", script)
        self.assertIn("WARN: timeout(1) not found; kubectl execs run unbounded", script)
        for var, default, claim in (
            ("BACKFILL_API_TIMEOUT", "30", "30s for the API calls"),
            ("BACKFILL_EXEC_TIMEOUT", "300", "300s for the evidence tar"),
            ("BACKFILL_FETCH_TIMEOUT", "60", "60s for the launch-cost and meta execs"),
        ):
            self.assertIn("${%s:-%s}" % (var, default), script, var)
            self.assertIn("`%s`" % var, flat, var)
            self.assertIn(claim, flat, var)
        # The paragraph states the prerequisite, the macOS exception with
        # the WARN an operator actually sees, how to restore the bounds,
        # and where a fired bound lands in the summary.
        self.assertIn("the execs run under `timeout(1)`", flat)
        self.assertIn("Stock macOS has no `timeout(1)`", flat)
        self.assertIn("no outcome recorded", flat)
        self.assertIn("`WARN: timeout(1) not found; kubectl execs run unbounded`", flat)
        self.assertIn("install a `timeout(1)`", flat)
        self.assertIn("env-overridable for a slow link", flat)
        self.assertIn("through the `exec-failed` outcome", flat)

    def test_backfill_cluster_label_rule_is_pinned_to_the_script(self):
        # #263: the kube context -> source.cluster rule lived only in
        # backfill-from-cluster.sh, and --cluster was documented nowhere,
        # so a hand-run conversion silently dropped the label.
        script = read(os.path.join(REPO, "scripts", "backfill-from-cluster.sh"))
        conv = read(os.path.join(REPO, "scripts", "convert-evidence.py"))
        self.assertIn(
            'case "$(cat "$dir/ctx.txt")" in *lke*) cluster=lke;; *oke*) cluster=oke;; *) cluster=$(cat "$dir/ctx.txt");; esac',
            script)
        self.assertIn('--cluster "$cluster"', script)
        self.assertIn("[--cluster LABEL]", conv)
        self.assertRegex(conv, r'add_argument\("--cluster", default=None, help=')
        seg = self.detect.split("manual backfill", 1)[1].split("The data cannot say", 1)[0]
        flat = " ".join(seg.split())
        for claim in (
            "passes to `convert-evidence.py` as `--cluster`",
            "`lke` when the context name contains `lke`",
            "`oke` when it contains `oke`",
            "otherwise the raw context name",
            "without `--cluster` writes records with no `source.cluster`",
        ):
            self.assertIn(claim, flat, claim)

    def test_runbooks_readme_names_every_alert_issue(self):
        readme = read(RUNBOOKS_README)
        for title in alert_titles(self.pages_lines) | alert_titles(self.live_lines):
            self.assertIn(title, readme, title)

    def test_quarantine_claims_pin_the_workflow_and_the_builder(self):
        # #181: the runbook says invalid records are quarantined, not fatal, on
        # main and fail a pull request run instead. Both halves are checkable:
        # the builder must really quarantine (not fail) and the workflow must
        # really set FAIL_ON_QUARANTINE on pull_request runs.
        bullet = dict(self.detect_bullets())["benchmarks: records quarantined from the index"]
        # The bullet is hard-wrapped prose; flatten it so a rewrap cannot
        # strand a claim across lines (as the After-the-incident test does).
        flat = " ".join(bullet.split())
        self.assertIn("`<id>: <path>: <message>`", flat)
        self.assertIn("Pull request runs fail instead of quarantining", flat)
        # #221: the message names the constraint that failed, never the
        # record's value — the runbook must say so, and validate.py must
        # render it that way (pinned in test_validate.py) instead of passing
        # jsonschema's err.message through, which embeds the value verbatim.
        self.assertIn("never the record's value", flat)
        triage = self.runbook.split("## Triage", 1)[1].split("\n## ", 1)[0]
        self.assertIn("the record's value stays out of the log and the issue", triage)
        validator = read(os.path.join(REPO, "scripts", "validate.py"))
        self.assertIn("error_message(err)", validator)
        builder = read(os.path.join(REPO, "scripts", "build-index.sh"))
        self.assertIn("FAIL_ON_QUARANTINE", builder)
        self.assertIn("--quarantine", builder)
        self.assertIn("--exclude", builder)
        build = "\n".join(job_body(self.pages_lines, "build"))
        self.assertIn("FAIL_ON_QUARANTINE: ${{ github.event_name == 'pull_request' && '1' || '0' }}", build)
        # Mitigate option 2 must send on-call at the quarantine, not at a revert
        mitigate = self.runbook.split("## Mitigate", 1)[1].split("\n## ", 1)[0]
        self.assertIn("quarantined it", mitigate)
        self.assertIn("no longer keeps `main` green", mitigate)

    def test_silence_window_knobs_are_pinned_to_the_script(self):
        # #215: the One-hive-silent case documented --dormant-days (the 30-day
        # dormancy window) while stating the 14-day silence window as a fixed
        # fact. Both knobs must stay documented side by side, name the
        # constants the script defines, and --max-silent-days must carry
        # help= so --help describes it like its siblings.
        script = read(os.path.join(REPO, "scripts", "check-freshness.py"))
        # The case is hard-wrapped prose; flatten it so a rewrap cannot
        # strand a claim across lines (as the quarantine test does).
        case = " ".join(self.detect.split("- One hive silent:", 1)[1]
                        .split("\n- ", 1)[0].split())
        for flag, const, days in (("--max-silent-days", "DEFAULT_MAX_SILENT_DAYS", "14"),
                                  ("--dormant-days", "DEFAULT_DORMANT_DAYS", "30")):
            self.assertIn('ap.add_argument("%s"' % flag, script)
            self.assertIn("%s = " % const, script)
            self.assertIn("`%s` changes the %s days" % (flag, days), case)
            self.assertIn("default is `%s` in the script" % const, case)
        # The flag's own argparse statement (up to the next add_argument)
        # must describe the window: it was the only knob --help listed bare.
        arg = script.split('ap.add_argument("--max-silent-days"', 1)[1]
        self.assertIn("help=", arg.split("ap.add_argument(", 1)[0])


if __name__ == "__main__":
    unittest.main()
