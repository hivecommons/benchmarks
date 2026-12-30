import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HAVE_JQ = shutil.which("jq") is not None
try:
    import jsonschema  # noqa: F401
    HAVE_JSONSCHEMA = True
except ImportError:
    HAVE_JSONSCHEMA = False
SCHEMA = os.path.join(HERE, "..", "schema", "result.schema.json")
SAMPLE = os.path.join(HERE, "..", "data", "sample", "hivecommons-2026-11-synthetic.json")


def sample_records():
    """Records that pass the real schema (scripts/test_validate.py checks that)."""
    with open(SAMPLE) as f:
        return json.load(f)


def record(rid, **over):
    r = {
        "id": rid,
        "published_at": "2026-03-15T00:00:00Z",
        "source": {"org": "acme", "hive_id": "h1"},
        "agent": {"role": "author", "harness": "claude"},
        "model": {"provider": "anthropic", "name": "claude-sonnet-5-5"},
        "task": {"kind": "fix", "repo_consent": True},
        "outcome": {"pr_opened": True, "pr_merged": True},
    }
    r.update(over)
    return r


@unittest.skipUnless(HAVE_JQ, "jq not installed")
class BuildIndexShTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "scripts"))
        os.makedirs(os.path.join(self.root, "data"))
        os.makedirs(os.path.join(self.root, "schema"))
        shutil.copy(os.path.join(HERE, "..", "schema", "pricing.json"),
                    os.path.join(self.root, "schema", "pricing.json"))
        for name in ("build-index.sh", "build-index.py", "costlib.py", "modelid.py", "validate.py"):
            shutil.copy(os.path.join(HERE, name), os.path.join(self.root, "scripts", name))

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, data):
        with open(os.path.join(self.root, "data", name), "w") as f:
            json.dump(data, f)

    def real_schema(self):
        shutil.copy(SCHEMA, os.path.join(self.root, "schema", "result.schema.json"))

    def run_sh(self, validate=False, extra_env=None):
        env = dict(os.environ, SKIP_VALIDATE="0" if validate else "1")
        env.update(extra_env or {})
        return subprocess.run(["bash", os.path.join(self.root, "scripts", "build-index.sh")],
                              capture_output=True, text=True, env=env)

    def index(self):
        with open(os.path.join(self.root, "data", "index.json")) as f:
            return json.load(f)

    def test_empty_data_writes_empty_index(self):
        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no data files", p.stderr)
        self.assertEqual(self.index()["records"], [])

    def test_duplicate_ids_across_files_are_rejected(self):
        self.put("a.json", record("dup"))
        self.put("b.json", [record("dup", source={"org": "acme", "hive_id": "h2"})])
        p = self.run_sh()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("duplicate ids", p.stderr)
        self.assertIn("dup", p.stderr)

    def test_duplicate_ids_without_hive_id_are_rejected(self):
        self.put("a.json", record("dup", source={"org": "acme"}))
        self.put("b.json", [record("dup", source={"org": "acme"})])
        p = self.run_sh()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("duplicate ids", p.stderr)

    def test_republish_from_same_hive_keeps_latest(self):
        # opened in November (unmerged), re-published merged in December
        self.put("2026-11.json", [record("r1", published_at="2026-11-30T10:00:00Z",
                                         outcome={"pr_opened": True, "pr_merged": False})])
        self.put("2026-12.json", [record("r1", published_at="2026-12-01T02:00:00Z",
                                         outcome={"pr_opened": True, "pr_merged": True})])
        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stderr)
        idx = self.index()
        self.assertEqual(idx["count"], 1)
        self.assertEqual(idx["latest_published_at"], "2026-12-01T02:00:00Z")
        self.assertEqual(sum(c["merged"] for c in idx["cells"]), 1)

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema not installed")
    def test_validates_the_republished_copy_the_index_keeps(self):
        # Two re-publishes of r1 from h1 with the same published_at. The index
        # keeps the copy build-index.py picks (harness "bad"); validation must
        # check that same copy, so this stub schema rejecting it must quarantine
        # it out of the index. A jq tie-break on unsorted keys would validate
        # the "aa" copy instead and let the unvalidated record into the index.
        with open(os.path.join(self.root, "schema", "result.schema.json"), "w") as f:
            json.dump({"properties": {"agent": {"properties": {"harness": {"not": {"const": "bad"}}}}}}, f)
        self.put("a.json", [
            record("r1", source={"org": "zz", "hive_id": "h1"}, agent={"role": "author", "harness": "aa"}),
            record("r1", source={"org": "aa", "hive_id": "h1"}, agent={"role": "author", "harness": "bad"}),
        ])
        p = self.run_sh(validate=True)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("r1: agent/harness", p.stderr)
        self.assertIn("quarantined 1 record(s)", p.stderr)
        idx = self.index()
        self.assertEqual(idx["count"], 0)  # the kept copy is the quarantined one

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema not installed")
    def test_invalid_record_is_quarantined_not_fatal(self):
        # #181: one record failing the real schema must not fail the deploy for
        # every hive — it is excluded and the valid remainder is published
        self.real_schema()
        recs = sample_records()
        recs[0]["agent"]["harness"] = "does-not-exist"
        self.put("a.json", recs)
        p = self.run_sh(validate=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("quarantined 1 record(s)", p.stderr)
        self.assertIn("synthetic-0001: agent/harness", p.stderr)
        idx = self.index()
        self.assertEqual(idx["count"], len(recs) - 1)
        self.assertEqual(sum(c["n"] for c in idx["cells"]), len(recs) - 1)

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema not installed")
    def test_fail_on_quarantine_fails_the_build(self):
        # pull request CI sets this, so a data PR that quarantines is red
        self.real_schema()
        recs = sample_records()
        recs[0]["agent"]["harness"] = "does-not-exist"
        self.put("a.json", recs)
        p = self.run_sh(validate=True, extra_env={"FAIL_ON_QUARANTINE": "1"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("FAIL_ON_QUARANTINE", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "data", "index.json")))

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema not installed")
    def test_quarantine_is_surfaced_as_a_step_output(self):
        # the pages workflow's alert-on-quarantine job reads this output
        self.real_schema()
        recs = sample_records()
        recs[0]["agent"]["harness"] = "does-not-exist"
        self.put("a.json", recs)
        out = os.path.join(self.root, "github-output")
        p = self.run_sh(validate=True, extra_env={"GITHUB_OUTPUT": out})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(out) as f:
            content = f.read()
        self.assertIn("quarantined_count=1\n", content)
        self.assertIn("quarantined<<HIVE_QUARANTINE_EOF\n", content)
        self.assertIn("synthetic-0001: agent/harness", content)
        self.assertIn("HIVE_QUARANTINE_EOF\n", content)

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema not installed")
    def test_no_quarantine_writes_no_step_output(self):
        self.real_schema()
        self.put("a.json", sample_records())
        out = os.path.join(self.root, "github-output")
        p = self.run_sh(validate=True, extra_env={"GITHUB_OUTPUT": out})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.exists(out))

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema not installed")
    def test_record_without_usable_id_still_fails_the_build(self):
        # build-index.py excludes by id; a record without one cannot be kept
        # out of the index, so the build fails rather than publish it
        self.real_schema()
        recs = sample_records()
        recs[0]["id"] = ""
        self.put("a.json", recs)
        p = self.run_sh(validate=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("cannot be quarantined", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "data", "index.json")))

    def test_empty_cost_basis_is_folded_to_unknown(self):
        self.put("a.json", record("r1", cost={"basis": ""}))
        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.index()["cost"]["basis_n"]["unknown"], 1)


if __name__ == "__main__":
    unittest.main()
