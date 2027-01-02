import glob
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))

# One valid evidence bundle (pkg/evidence.Bundle, schema v1): an agent-authored
# PR, so convert-evidence.py emits exactly one author record.
BUNDLE = {
    "repo": "acme/widgets",
    "number": 7,
    "created_at": "2026-12-01T10:00:00Z",
    "updated_at": "2026-12-02T10:00:00Z",
    "head_sha": "deadbeef",
    "author": {"kind": "agent", "model": "claude-sonnet-5-5",
               "backend": "claude", "agent": "fixer"},
    "merge": {"opened_at": "2026-12-01T10:00:00Z", "at": "2026-12-02T09:00:00Z",
              "method": "squash"},
}

# Mocks for the binaries the script shells out to. Behaviour is steered with
# MOCK_* env vars so one kubectl mock covers every outcome. The bundle is
# baked in at write time (replace __BUNDLE__).
KUBECTL_MOCK = '''#!/usr/bin/env python3
import io, json, os, sys, tarfile, time

args = sys.argv[1:]

def emit_tar(files):  # {name: bytes | None}; None marks a directory
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            if data is None:
                ti.type = tarfile.DIRTYPE
                tf.addfile(ti)
            else:
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    sys.stdout.buffer.write(buf.getvalue())

if "pods" in args:  # kubectl get pods -o jsonpath={Running pods}
    if os.environ.get("MOCK_PODS_FAIL"):
        sys.exit("mock kubectl: pods is forbidden")
    if os.environ.get("MOCK_PODS_HANG"):
        # emulate kubectl's own --request-timeout: sleep past the bound the
        # caller passed, then fail the way a client-side timeout does; with
        # no bound passed there is nothing to emulate, so say so instead
        bound = [a for a in args if a.startswith("--request-timeout=")]
        if not bound:
            sys.exit("mock kubectl: get pods ran with no --request-timeout bound")
        time.sleep(float(bound[0].split("=", 1)[1].rstrip("s")) + 1)
        sys.exit("mock kubectl: get pods timed out")
    if os.environ.get("MOCK_NO_POD"):
        print("other-pod-xyz")
    else:
        print("hive-abc123 other-pod")
elif "ns" in args and "get" in args:  # kubectl get ns -o name
    if os.environ.get("MOCK_NO_HIVES"):
        print("namespace/kube-system")
    else:
        print("namespace/hive-hosted-alpha")
        print("namespace/kube-system")
elif "deploy" in args:  # kubectl get deploy hive -o jsonpath={image}
    print("ghcr.io/hivecommons/hive:v9.9.9")
elif "exec" in args:  # kubectl exec POD -c hive -- sh -c '...'
    cmd = args[-1]
    if "evidence" in cmd:
        if os.environ.get("MOCK_EXEC_FAIL"):
            sys.exit("mock kubectl: unable to upgrade connection")
        if os.environ.get("MOCK_EXEC_HANG"):
            time.sleep(60)   # a wedged pod: blocks well past any test bound
        if os.environ.get("MOCK_EMPTY_EVIDENCE"):
            emit_tar({"evidence/acme/widgets": None})
        elif os.environ.get("MOCK_SIGNED"):
            # a sealed, signed bundle (scripts/testdata/evidence-sealed-
            # signed.json, signed under the test key): emitted verbatim,
            # because the seal hash is over the file's exact bytes —
            # re-serializing it would change number spellings and break it
            with open(os.environ["MOCK_SIGNED"], "rb") as f:
                emit_tar({"evidence/o/r/7/abc.json": f.read()})
        else:
            b = json.loads('__BUNDLE__')
            if os.environ.get("MOCK_AUTHOR_NO_MODEL"):
                # a bundle whose PR is agent-authored but carries no author.model
                b["author"] = {k: v for k, v in b["author"].items() if k != "model"}
            files = {}
            if os.environ.get("MOCK_EVIDENCE_REPOS"):
                for r in json.loads(os.environ["MOCK_EVIDENCE_REPOS"]):
                    files[f"evidence/{r}/7/deadbeef.json"] = json.dumps(b).encode()
            else:
                files["evidence/acme/widgets/7/deadbeef.json"] = json.dumps(b).encode()
            emit_tar(files)
    elif "launch-cost.json" in cmd:  # launch attribution store
        mode = os.environ.get("MOCK_LAUNCH_COST", "valid")
        if mode == "hang":     # a wedged pod: blocks well past any test bound
            time.sleep(60)
        if mode == "absent":   # the remote script's "no such file" exit
            sys.exit(3)
        if mode == "exec-fail":
            sys.exit("mock kubectl: launch-cost exec refused")
        if mode == "truncated":
            sys.stdout.buffer.write(b"\\x1f\\x8b\\x08")
            sys.exit(0)
        if mode == "corrupt":
            emit_tar({"launch-cost.json": b"{not json"})
        else:
            emit_tar({"launch-cost.json": json.dumps(
                {"daily_rollup": [{"by_ref": [
                    {"ref": "widgets#7", "kind": "issue", "share_usd": 1.5, "launches": 2}]}]}).encode()})
    elif "hive.yaml" in cmd:  # meta capture
        if os.environ.get("MOCK_META_HANG"):
            time.sleep(60)   # a wedged pod: blocks well past any test bound
        if os.environ.get("MOCK_META_FAIL"):
            sys.exit("mock kubectl: meta exec refused")
        if os.environ.get("MOCK_META_NO_KEYS"):
            # exec ok, but a config-format change left grep nothing to match
            sys.exit(0)
        print("hive_id: mock-hive")
        print("agent_sandbox:")
        print("  runtime: podman")
        benchmarks = json.loads(os.environ.get("MOCK_BENCHMARKS", "{}"))
        if benchmarks:
            print("benchmarks:")
            for key, value in benchmarks.items():
                print(f"  {key}: {str(value).lower()}")
        print("hive 9.9.9")
sys.exit(0)
'''

# gh mock: fails unless MOCK_GH_RESPONSE holds the GraphQL response to return.
GH_MOCK = '''#!/usr/bin/env python3
import json, os, sys
if "MOCK_GH_LOG" in os.environ:
    with open(os.environ["MOCK_GH_LOG"], "a") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")
if "MOCK_GH_RESPONSE" in os.environ:
    print(os.environ["MOCK_GH_RESPONSE"])
    sys.exit(0)
print("mock gh: not authenticated", file=sys.stderr)
sys.exit(1)
'''


class BackfillFromClusterTest(unittest.TestCase):
    @classmethod
    def _write_bin(cls, bin_dir, name, src):
        path = os.path.join(bin_dir, name)
        with open(path, "w") as f:
            f.write(src)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    @classmethod
    def _init_workspace(cls, root):
        os.makedirs(os.path.join(root, "scripts"))
        os.makedirs(os.path.join(root, "data"))
        for name in ("backfill-from-cluster.sh", "convert-evidence.py",
                     "costlib.py", "evidencesig.py", "modelid.py"):
            shutil.copy(os.path.join(HERE, name), os.path.join(root, "scripts", name))
        bin_dir = os.path.join(root, "mockbin")
        os.makedirs(bin_dir)
        cls._write_bin(bin_dir, "kubectl", KUBECTL_MOCK.replace("__BUNDLE__", json.dumps(BUNDLE)))
        cls._write_bin(bin_dir, "gh", GH_MOCK)
        return bin_dir, os.path.join(root, "work")

    @classmethod
    def _run_sh_in(cls, root, bin_dir, work, *args, **mock_env):
        env = dict(os.environ)
        # Skip coverage bootstrap in mock subprocesses: the mocks and the
        # temp-tree converter copy live outside `source = scripts` and only
        # write empty data files; validate.py's subprocess coverage is
        # unaffected.
        env.pop("COVERAGE_PROCESS_START", None)
        # mockbin first so kubectl/gh resolve to the mocks; python3, tar,
        # split, ... keep resolving from the real PATH.
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
        env.update(mock_env)
        return subprocess.run(
            ["bash", os.path.join(root, "scripts", "backfill-from-cluster.sh"),
             "--contexts", "mock-ctx", "--work", work, *args],
            capture_output=True, text=True, env=env)

    @classmethod
    def setUpClass(cls):
        # Run the default clean scrape once and snapshot its work dir and
        # data/fleet output so reader and stale-state tests don't repeat it.
        cls._snapshot_tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._snapshot_tmp.cleanup)
        snap_root = cls._snapshot_tmp.name
        snap_bin, cls._clean_work = cls._init_workspace(snap_root)
        cls._clean_run = cls._run_sh_in(snap_root, snap_bin, cls._clean_work)
        if cls._clean_run.returncode != 0:
            raise AssertionError(f"clean scrape snapshot failed: {cls._clean_run.stderr}")
        cls._clean_fleet = os.path.join(snap_root, "data", "fleet")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.bin, self.work = self._init_workspace(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def write_bin(self, name, src):
        self._write_bin(self.bin, name, src)

    def run_sh(self, *args, **mock_env):
        return self._run_sh_in(self.root, self.bin, self.work, *args, **mock_env)

    def restore_clean_snapshot(self):
        shutil.copytree(self._clean_work, self.work, dirs_exist_ok=True)
        fleet_dst = os.path.join(self.root, "data", "fleet")
        if os.path.exists(fleet_dst):
            shutil.rmtree(fleet_dst)
        if os.path.exists(self._clean_fleet):
            shutil.copytree(self._clean_fleet, fleet_dst)
        return self._clean_run

    def records(self):
        hive_hash = hashlib.sha256(b"hivecommons-benchmarks/v1/mock-hive").hexdigest()[:16]
        path = os.path.join(self.root, "data", "fleet", hive_hash, "2026-12.json")
        with open(path) as f:
            return json.load(f)

    def fleet_files(self):
        return glob.glob(os.path.join(self.root, "data", "fleet", "*", "*.json"))

    def status_of(self, ns="hive-hosted-alpha"):
        with open(os.path.join(self.work, "mock-ctx", ns, "status")) as f:
            return f.read().strip()

    def test_clean_scrape_converts_records_and_summarizes(self):
        p = self.restore_clean_snapshot()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("hive-hosted-alpha (mock-ctx): ok, records=1", p.stderr)
        self.assertIn("meta=fetched", p.stderr)
        self.assertIn("summary: 1 of 1 namespaces scraped ok", p.stderr)
        self.assertEqual(self.status_of(), "ok")
        self.assertEqual(len(self.records()), 1)
        self.assertIn("done; run scripts/build-index.sh", p.stderr)

    def launch_cost_of(self, ns="hive-hosted-alpha"):
        with open(os.path.join(self.work, "mock-ctx", ns, "launch-cost")) as f:
            return f.read().strip()

    def test_fetched_launch_cost_attributes_cost_and_is_summarized(self):
        p = self.restore_clean_snapshot()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.launch_cost_of(), "fetched")
        self.assertIn("records=1, launch-cost=fetched, costed=1+0", p.stderr)
        self.assertEqual(self.records()[0]["cost"]["basis"], "tokens_x_pricing")

    def test_absent_launch_cost_is_reported_but_not_a_failure(self):
        p = self.run_sh(MOCK_LAUNCH_COST="absent")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.launch_cost_of(), "missing")
        self.assertIn("no /data/launch-cost.json", p.stderr)
        self.assertIn("launch-cost=missing, costed=0+0", p.stderr)
        self.assertEqual(self.records()[0]["cost"]["basis"], "unknown")

    def test_failed_launch_cost_fetch_warns_and_fails_the_run(self):
        cases = {"exec-fail": "mock kubectl: launch-cost exec refused",
                 "truncated": "launch-cost fetch failed",
                 "corrupt": "not a valid store"}
        for mode, why in cases.items():
            with self.subTest(mode=mode):
                p = self.run_sh(MOCK_LAUNCH_COST=mode)
                self.assertNotEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.launch_cost_of(), "failed")
                self.assertIn(why, p.stderr)
                self.assertIn("WARN mock-ctx/hive-hosted-alpha", p.stderr)
                self.assertIn("launch-cost=failed, costed=0+0", p.stderr)
                self.assertIn("ERROR: launch-cost fetch failed for: hive-hosted-alpha(failed)", p.stderr)
                self.assertNotIn("done; run", p.stderr)
                # the unreadable store is never handed to convert-evidence.py
                self.assertFalse(os.path.exists(
                    os.path.join(self.work, "mock-ctx", "hive-hosted-alpha", "launch-cost.json")))

    def test_stale_launch_cost_from_earlier_run_is_not_reused(self):
        self.restore_clean_snapshot()
        p = self.run_sh(MOCK_LAUNCH_COST="exec-fail")   # same --work dir
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.records()[0]["cost"]["basis"], "unknown")

    def test_failed_conversion_names_the_namespace_and_fails_the_run(self):
        self.restore_clean_snapshot()
        # a truncated pre-existing month file makes convert-evidence.py exit 1
        month = self.fleet_files()[0]
        with open(month, "w") as f:
            f.write("[{")
        p = self.run_sh()   # same --work dir
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("ERROR mock-ctx/hive-hosted-alpha: convert-evidence.py failed", p.stderr)
        # the converter's own stderr is shown; it names the month file the way
        # it received it, relative to the repo root the script cds to
        self.assertIn(os.path.relpath(month, self.root), p.stderr)
        self.assertNotIn("done; run", p.stderr)

    def visibility(self, is_private, **extra):
        repo = {"nameWithOwner": "acme/widgets", "isPrivate": is_private}
        return json.dumps(dict({"data": {"r1": repo}}, **extra))

    def test_public_repo_name_is_published(self):
        p = self.run_sh(MOCK_GH_RESPONSE=self.visibility(False))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.records()[0]["task"]["repo"], "acme/widgets")

    def test_publish_false_preserves_takedown_and_reports_opted_out(self):
        self.restore_clean_snapshot()
        month = self.fleet_files()[0]
        with open(month, "w") as f:
            f.write("[]\n")   # the runbook's per-file takedown step
        gh_log = os.path.join(self.root, "gh_calls.jsonl")
        p = self.run_sh(
            MOCK_BENCHMARKS=json.dumps({"publish": False}),
            MOCK_GH_LOG=gh_log,
            MOCK_GH_RESPONSE=self.visibility(False),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.status_of(), "opted-out")
        self.assertIn("opted-out (benchmarks.publish=false), records withheld", p.stderr)
        self.assertIn("summary: 0 of 1 namespaces scraped ok, 1 opted out", p.stderr)
        self.assertNotIn("ERROR:", p.stderr)
        self.assertFalse(os.path.exists(gh_log))
        with open(month) as f:
            self.assertEqual(json.load(f), [])

    def test_repo_consent_false_skips_lookup_and_withholds_repo_name(self):
        gh_log = os.path.join(self.root, "gh_calls.jsonl")
        p = self.run_sh(
            MOCK_BENCHMARKS=json.dumps({"repo_consent": False}),
            MOCK_GH_LOG=gh_log,
            MOCK_GH_RESPONSE=self.visibility(False),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("repo-consent=withheld", p.stderr)
        self.assertFalse(os.path.exists(gh_log))
        with open(os.path.join(self.work, "repos.txt")) as f:
            self.assertEqual(f.read(), "")
        self.assertNotIn("repo", self.records()[0]["task"])

    def test_repo_not_reported_public_is_withheld(self):
        for is_private in (True, None):
            with self.subTest(is_private=is_private):
                p = self.run_sh(MOCK_GH_RESPONSE=self.visibility(is_private))
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertNotIn("repo", self.records()[0]["task"])

    def test_graphql_errors_withhold_every_repo_in_the_chunk(self):
        response = self.visibility(False, errors=[{"message": "rate limited"}])
        p = self.run_sh(MOCK_GH_RESPONSE=response)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("repo visibility lookup failed", p.stderr)
        self.assertNotIn("repo", self.records()[0]["task"])

    def test_visibility_lookup_failure_warns_and_fails_open(self):
        p = self.restore_clean_snapshot()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("repo visibility lookup failed", p.stderr)
        self.assertIn("mock gh: not authenticated", p.stderr)
        # fail-open direction: an unreadable visibility means the repo name is
        # dropped, never published for a repo that might be private
        self.assertNotIn("repo", self.records()[0]["task"])

    def test_exec_failure_names_the_hive_and_fails_the_run(self):
        p = self.run_sh(MOCK_EXEC_FAIL="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("exec-failed", p.stderr)
        self.assertIn("hive-hosted-alpha", p.stderr)   # failing namespace named
        self.assertIn("mock-ctx", p.stderr)            # ... with its context
        self.assertIn("ERROR: scrape incomplete", p.stderr)
        self.assertIn("mock kubectl: unable to upgrade connection", p.stderr)
        self.assertEqual(self.status_of(), "exec-failed")
        self.assertEqual(self.fleet_files(), [])       # nothing published

    def test_no_running_pod_fails_the_run(self):
        p = self.run_sh(MOCK_NO_POD="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no Running hive- pod", p.stderr)
        self.assertIn("no-pod", p.stderr)
        self.assertEqual(self.status_of(), "no-pod")
        self.assertEqual(self.fleet_files(), [])

    def test_failed_pod_lookup_reports_why(self):
        p = self.run_sh(MOCK_PODS_FAIL="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("mock kubectl: pods is forbidden", p.stderr)
        self.assertEqual(self.status_of(), "no-pod")

    # #233: a pod that is Running but wedged (exec blocking on I/O, connection
    # black-holed mid-stream) must not hang the run — every call is bounded,
    # and a call that exceeds its bound lands in the same outcome paths as a
    # returned error. Each hang test shrinks the relevant bound via its env
    # var so the bound fires in ~1s instead of the shipped default.

    def test_hung_pod_lookup_is_bounded_and_fails_the_run(self):
        # the pod lookup is a plain API call, bounded by --request-timeout;
        # the mock emulates kubectl's client-side timeout and fails the way
        # kubectl does, so the lookup lands in the no-pod outcome
        p = self.run_sh(MOCK_PODS_HANG="1", BACKFILL_API_TIMEOUT="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.status_of(), "no-pod")
        self.assertIn("get pods timed out", p.stderr)
        self.assertIn("ERROR: scrape incomplete", p.stderr)
        self.assertEqual(self.fleet_files(), [])

    def test_hung_evidence_exec_is_bounded_and_fails_the_run(self):
        p = self.run_sh(MOCK_EXEC_HANG="1", BACKFILL_EXEC_TIMEOUT="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.status_of(), "exec-failed")
        self.assertIn("timed out after 1s", p.stderr)   # the bound is named
        self.assertIn("ERROR: scrape incomplete", p.stderr)
        self.assertEqual(self.fleet_files(), [])

    def test_hung_launch_cost_exec_is_bounded_and_fails_the_run(self):
        p = self.run_sh(MOCK_LAUNCH_COST="hang", BACKFILL_FETCH_TIMEOUT="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.launch_cost_of(), "failed")
        self.assertIn("timed out after 1s", p.stderr)
        self.assertIn("ERROR: launch-cost fetch failed for: hive-hosted-alpha(failed)", p.stderr)
        # the unreadable store is never handed to convert-evidence.py
        self.assertFalse(os.path.exists(
            os.path.join(self.work, "mock-ctx", "hive-hosted-alpha", "launch-cost.json")))

    def test_hung_meta_capture_is_bounded_and_fails_the_run(self):
        # a wedged meta exec is bounded (killed, not waited out) and, like any
        # other meta failure, fails the run: the hive id must not silently
        # fall back to the namespace suffix and re-key the hive (#234)
        p = self.run_sh(MOCK_META_HANG="1", BACKFILL_FETCH_TIMEOUT="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.status_of(), "ok")      # the scrape itself was fine
        self.assertEqual(self.meta_of(), "failed")
        meta = os.path.join(self.work, "mock-ctx", "hive-hosted-alpha", "meta.txt")
        self.assertEqual(os.path.getsize(meta), 0)   # killed, not waited out
        self.assertIn("timed out after 1s", p.stderr)
        self.assertIn("ERROR: meta capture failed for: hive-hosted-alpha(failed)", p.stderr)
        self.assertEqual(self.fleet_files(), [])     # nothing published

    def meta_of(self, ns="hive-hosted-alpha"):
        with open(os.path.join(self.work, "mock-ctx", ns, "meta")) as f:
            return f.read().strip()

    def test_failed_meta_capture_warns_and_fails_the_run(self):
        p = self.run_sh(MOCK_META_FAIL="1")
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.meta_of(), "failed")
        self.assertIn("WARN mock-ctx/hive-hosted-alpha", p.stderr)
        self.assertIn("meta capture failed", p.stderr)
        self.assertIn("mock kubectl: meta exec refused", p.stderr)
        self.assertIn("meta=failed", p.stderr)
        self.assertIn("ERROR: meta capture failed for: hive-hosted-alpha(failed)", p.stderr)
        self.assertNotIn("done; run", p.stderr)
        # nothing was written, so nothing can land under the fallback hash
        # derived from the namespace suffix
        self.assertEqual(self.fleet_files(), [])

    def test_meta_capture_without_hive_id_is_missing_key_and_fails_the_run(self):
        # the exec succeeds but grep matches nothing (config-format change):
        # the outcome is missing-key, not failed, and the run still fails
        p = self.run_sh(MOCK_META_NO_KEYS="1")
        self.assertNotEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.meta_of(), "missing-key")
        self.assertIn("no hive_id: line", p.stderr)
        self.assertIn("meta=missing-key", p.stderr)
        self.assertIn("ERROR: meta capture failed for: hive-hosted-alpha(missing-key)", p.stderr)
        self.assertEqual(self.fleet_files(), [])

    def test_stale_meta_records_from_earlier_run_are_not_summarized(self):
        self.restore_clean_snapshot()   # writes records=1
        p = self.run_sh(MOCK_META_FAIL="1")            # same --work dir
        self.assertNotEqual(p.returncode, 0)
        # the skipped namespace reports zero records, not the earlier run's
        self.assertIn("records=0", p.stderr)
        self.assertIn("meta=failed", p.stderr)

    def test_agent_pr_without_model_is_surfaced_not_dropped(self):
        # #247: a model-less agent bundle converts to zero records; the run
        # stays ok, but the per-namespace summary must count the skip and the
        # converter's WARN must reach the caller, so records=0 cannot read as
        # a hive with nothing to publish.
        p = self.run_sh(MOCK_AUTHOR_NO_MODEL="1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.status_of(), "ok")
        self.assertIn("records=0, launch-cost=fetched, costed=0+0, skipped_no_model=1+0", p.stderr)
        self.assertIn("acme/widgets#7: agent PR without author.model, no author record written", p.stderr)
        self.assertEqual(self.fleet_files(), [])   # nothing published

    def test_scrape_without_evidence_bundles_fails_the_run(self):
        p = self.run_sh(MOCK_EMPTY_EVIDENCE="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no evidence bundles", p.stderr)
        self.assertEqual(self.status_of(), "no-evidence")
        self.assertEqual(self.fleet_files(), [])

    def test_stale_tree_from_earlier_run_does_not_mask_empty_scrape(self):
        self.restore_clean_snapshot()
        p = self.run_sh(MOCK_EMPTY_EVIDENCE="1")   # same --work dir, now dirty
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no evidence bundles", p.stderr)
        self.assertEqual(self.status_of(), "no-evidence")
        self.assertNotIn("done; run", p.stderr)    # no commit hint on failure

    def test_no_namespaces_matched_fails_the_run(self):
        p = self.run_sh(MOCK_NO_HIVES="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no hive-hosted-* namespaces matched", p.stderr)
        self.assertIn("mock-ctx", p.stderr)            # the empty context is named
        self.assertEqual(self.fleet_files(), [])

    # #254, the half PR #255 left open: signatures are only checked when a key
    # is given, and no keys were published. The registry at keys/<hash>.pub is
    # what the backfill resolves: registered → --verify-key (bundles not signed
    # under it drop before records publish), missing → hash-checked only, with
    # the gap recorded per namespace and named in a WARN.

    SIGNED = os.path.join(HERE, "testdata", "evidence-sealed-signed.json")
    # the key scripts/test_convert_evidence.py seals its testdata under (seed 0..31)
    TEST_PUB = "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8"

    def hive_hash_of(self, hive_id="mock-hive"):
        return hashlib.sha256(f"hivecommons-benchmarks/v1/{hive_id}".encode()).hexdigest()[:16]

    def write_key(self, key=TEST_PUB, hive_id="mock-hive"):
        os.makedirs(os.path.join(self.root, "keys"), exist_ok=True)
        path = os.path.join(self.root, "keys", f"{self.hive_hash_of(hive_id)}.pub")
        with open(path, "w") as f:
            f.write(key)
        return path

    def key_of(self, ns="hive-hosted-alpha"):
        with open(os.path.join(self.work, "mock-ctx", ns, "verify-key")) as f:
            return f.read().strip()

    def test_hive_without_registered_key_publishes_and_names_the_gap(self):
        p = self.restore_clean_snapshot()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.key_of(), "missing")
        self.assertIn(f"no keys/{self.hive_hash_of()}.pub in the key registry", p.stderr)
        self.assertIn("key=missing", p.stderr)
        self.assertEqual(len(self.records()), 1)   # hash-checked records still publish

    def test_registered_key_verifies_signed_bundles(self):
        self.write_key()
        p = self.run_sh(MOCK_SIGNED=self.SIGNED)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.key_of(), "registered")
        self.assertIn("key=registered", p.stderr)
        self.assertNotIn("in the key registry", p.stderr)   # no missing-key WARN
        self.assertIn("seal=0/0/1", p.stderr)               # the bundle verified
        recs = self.records()
        self.assertEqual(len(recs), 2)                      # author + reviewer record
        author = [r for r in recs if r["agent"]["role"] == "author"][0]
        self.assertEqual(author["model"]["name"], "claude-opus-4-6")

    def test_registered_key_drops_unsigned_bundles(self):
        # the default mock bundle is not even sealed: with a key registered it
        # must drop (fail the record, not the run) instead of publishing
        self.write_key()
        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.key_of(), "registered")
        self.assertIn("not sealed, but a verify key was given", p.stderr)
        self.assertIn("records=0", p.stderr)
        self.assertIn("key=registered", p.stderr)
        self.assertEqual(self.fleet_files(), [])

    def test_registered_key_drops_tampered_bundle(self):
        with tempfile.TemporaryDirectory() as d:
            tampered = os.path.join(d, "tampered.json")
            with open(self.SIGNED, encoding="utf-8") as f:
                text = f.read()
            with open(tampered, "w", encoding="utf-8") as f:
                f.write(text.replace('"claude-opus-4-6"', '"claude-fake-9"'))
            self.write_key()
            p = self.run_sh(MOCK_SIGNED=tampered)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.key_of(), "registered")
        self.assertIn("hash mismatch: bundle content changed after sealing", p.stderr)
        self.assertEqual(self.fleet_files(), [])

    def test_wrong_registered_key_drops_signed_bundles(self):
        # a key that is not the one the bundle was signed under pins the hive
        # to its registered key: verification fails, nothing publishes
        self.write_key(key="11" * 32)
        p = self.run_sh(MOCK_SIGNED=self.SIGNED)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.key_of(), "registered")
        self.assertIn("signature does not verify under the given key", p.stderr)
        self.assertEqual(self.fleet_files(), [])

    def test_require_keys_fails_the_run_when_key_missing(self):
        p = self.run_sh("--require-keys")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.key_of(), "missing")
        self.assertIn("key=missing", p.stderr)
        self.assertIn("ERROR: no signing key in the registry for: hive-hosted-alpha(missing)", p.stderr)
        self.assertNotIn("done; run", p.stderr)
        self.assertEqual(self.fleet_files(), [])

    def test_require_keys_publishes_when_key_registered(self):
        self.write_key()
        p = self.run_sh("--require-keys", MOCK_SIGNED=self.SIGNED)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("key=registered", p.stderr)
        self.assertEqual(len(self.records()), 2)

    def test_stale_key_outcome_from_earlier_run_is_not_summarized(self):
        self.write_key()
        self.assertEqual(self.run_sh(MOCK_SIGNED=self.SIGNED).returncode, 0)
        os.remove(os.path.join(self.root, "keys", f"{self.hive_hash_of()}.pub"))
        p = self.run_sh("--require-keys", MOCK_SIGNED=self.SIGNED)   # same --work dir
        self.assertNotEqual(p.returncode, 0)
        # the skipped namespace reports the key it has now and zero records,
        # not the earlier run's registered key and record count
        self.assertIn("records=0", p.stderr)
        self.assertIn("key=missing", p.stderr)
        self.assertNotIn("key=registered", p.stderr)

    def test_visibility_lookup_validates_repo_names_and_uses_graphql_variables(self):
        gh_log = os.path.join(self.root, "gh_calls.jsonl")
        repos = [
            "acme/widgets",
            'evil"}{viewer{login}/repo',
            'owner/bad"name)',
            "bad space/repo",
        ]
        gh_resp = {"data": {"r1": {"nameWithOwner": "acme/widgets", "isPrivate": False}}}
        p = self.run_sh(
            MOCK_EVIDENCE_REPOS=json.dumps(repos),
            MOCK_GH_LOG=gh_log,
            MOCK_GH_RESPONSE=json.dumps(gh_resp),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("WARN: skipping invalid repo name from evidence tree", p.stderr)
        with open(gh_log) as f:
            calls = [json.loads(line) for line in f]
        self.assertEqual(len(calls), 1)
        args = calls[0]
        self.assertEqual(args[:2], ["api", "graphql"])
        query_arg = [a for a in args if a.startswith("query=")][0]
        self.assertNotIn("acme", query_arg)
        self.assertNotIn("widgets", query_arg)
        self.assertNotIn("evil", query_arg)
        self.assertIn("$o1:String!", query_arg)
        self.assertIn("$n1:String!", query_arg)
        self.assertIn("o1=acme", args)
        self.assertIn("n1=widgets", args)
        with open(os.path.join(self.work, "public-repos.txt")) as f:
            self.assertEqual(f.read().splitlines(), ["acme/widgets"])
        recs = self.records()
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["task"]["repo"], "acme/widgets")

    def test_visibility_lookup_all_invalid_repo_names_skips_gh(self):
        gh_log = os.path.join(self.root, "gh_calls.jsonl")
        p = self.run_sh(
            MOCK_EVIDENCE_REPOS=json.dumps(['evil"}{viewer{login}/repo']),
            MOCK_GH_LOG=gh_log,
            MOCK_GH_RESPONSE=json.dumps({"data": {}}),
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("WARN: skipping invalid repo name from evidence tree", p.stderr)
        self.assertFalse(os.path.exists(gh_log))
        with open(os.path.join(self.work, "public-repos.txt")) as f:
            self.assertEqual(f.read().strip(), "")


if __name__ == "__main__":
    unittest.main()
