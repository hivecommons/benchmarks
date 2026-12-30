import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCHEMA = os.path.join(ROOT, "schema", "result.schema.json")
SAMPLE = os.path.join(ROOT, "data", "sample", "hivecommons-2026-11-synthetic.json")


def run(records, quarantine=False):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "records.json")
        with open(path, "w") as f:
            json.dump(records, f)
        cmd = [sys.executable, os.path.join(HERE, "validate.py"), SCHEMA, path]
        qpath = os.path.join(d, "quarantine.json")
        if quarantine:
            cmd += ["--quarantine", qpath]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if quarantine:
            with open(qpath) as f:
                proc.quarantine = json.load(f)
        else:
            proc.quarantine = None
        return proc


class ValidateTest(unittest.TestCase):
    def sample(self):
        with open(SAMPLE) as f:
            return json.load(f)

    def test_sample_records_pass(self):
        recs = self.sample()
        r = run(recs)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"validated {len(recs)} records, 0 errors", r.stdout)

    def test_single_object_is_wrapped(self):
        r = run(self.sample()[0])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("validated 1 records, 0 errors", r.stdout)

    def test_missing_required_field_fails(self):
        rec = self.sample()[0]
        del rec["outcome"]
        r = run([rec])
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{rec['id']}: <root>:", r.stderr)
        self.assertIn("outcome", r.stderr)
        self.assertIn("1 errors", r.stdout)

    def test_error_reports_nested_path(self):
        rec = self.sample()[0]
        rec["schema_version"] = "not-a-version"
        r = run([rec])
        self.assertEqual(r.returncode, 1)
        self.assertIn("schema_version", r.stderr)

    def test_malformed_date_time_fails(self):
        # Without rfc3339-validator installed, jsonschema skips "date-time".
        for field, value in (("published_at", "yesterday"), ("published_at", "2026-11-05"),
                             ("published_at", "2026-13-05T00:00:00Z"), ("opened_at", "11/05/2026 10:00")):
            with self.subTest(field=field, value=value):
                rec = self.sample()[0]
                if field == "published_at":
                    rec[field] = value
                else:
                    rec["outcome"][field] = value
                r = run([rec])
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(field, r.stderr)

    def test_utc_z_second_precision_date_time_passes(self):
        for field in ("published_at", "opened_at", "merged_at"):
            with self.subTest(field=field):
                rec = self.sample()[0]
                if field == "published_at":
                    rec[field] = "2026-11-05T10:00:00Z"
                else:
                    rec["outcome"][field] = "2026-11-05T10:00:00Z"
                r = run([rec])
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_non_utc_z_date_time_fails(self):
        # Valid RFC 3339, but build-index.py orders these as strings and
        # check-freshness.py parses only YYYY-MM-DDTHH:MM:SSZ.
        for field in ("published_at", "opened_at", "merged_at"):
            for value in ("2026-11-05T10:00:00+02:00", "2026-11-05T10:00:00.123456789Z", "2026-11-05T10:00:00z"):
                with self.subTest(field=field, value=value):
                    rec = self.sample()[0]
                    if field == "published_at":
                        rec[field] = value
                    else:
                        rec["outcome"][field] = value
                    r = run([rec])
                    self.assertEqual(r.returncode, 1, r.stdout)
                    self.assertIn(field, r.stderr)

    def test_org_requires_explicit_repo_consent(self):
        for version in ("1", "2"):
            for consent in (False, None, True):
                with self.subTest(version=version, consent=consent):
                    rec = self.sample()[0]
                    rec["schema_version"] = version
                    rec["source"]["org"] = "example-org"
                    if consent is None:
                        rec["task"].pop("repo_consent", None)
                    else:
                        rec["task"]["repo_consent"] = consent
                    result = run([rec])
                    self.assertEqual(result.returncode, 0 if consent is True else 1, result.stderr)

    def test_anonymous_record_without_org_passes(self):
        rec = self.sample()[0]
        rec["task"].pop("repo_consent", None)
        result = run([rec])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_quarantine_exits_zero_and_collects_the_record(self):
        # build-index.sh calls this mode (#181): a failing record must not fail
        # the build, it must land in the quarantine file for --exclude.
        good, bad = self.sample()[0], self.sample()[1]
        del bad["outcome"]
        r = run([good, bad], quarantine=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 quarantined", r.stdout)
        self.assertEqual([e["id"] for e in r.quarantine], [bad["id"]])
        entry = r.quarantine[0]
        self.assertEqual(entry["errors"][0]["path"], "<root>")
        self.assertIn("outcome", entry["errors"][0]["message"])
        # the human-readable lines are still printed, in the runbook's format
        self.assertIn(f"{bad['id']}: <root>:", r.stderr)

    def test_quarantine_without_errors_writes_empty_list(self):
        r = run(self.sample(), quarantine=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.quarantine, [])
        self.assertIn("0 quarantined", r.stdout)

    def test_quarantine_collects_every_error_of_a_record(self):
        rec = self.sample()[0]
        del rec["outcome"]
        rec["schema_version"] = "not-a-version"
        r = run([rec], quarantine=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.quarantine), 1)
        self.assertGreaterEqual(len(r.quarantine[0]["errors"]), 2)

    def test_error_lines_do_not_publish_record_values(self):
        # #221: jsonschema's message embeds the failing value verbatim — for
        # the consent rule the whole task object, un-consented repo name
        # included — and the lines built from it reach the public CI log and
        # the alert-on-quarantine issue. The rendering must carry the path
        # and the schema-side constraint only; the record itself is found by
        # id in data/ (runbooks/pages-deploy-failed.md).
        rec = self.sample()[0]
        rec["task"]["repo"] = "secret-org/private-repo-name"
        rec["task"]["sneaky_extra"] = "secret-org/private-repo-name"
        rec["agent"]["harness"] = "claude-secret"
        rec["published_at"] = "not-a-date"
        r = run([rec], quarantine=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.quarantine), 1)
        published = r.stderr + json.dumps(r.quarantine)
        self.assertNotIn("secret-org/private-repo-name", published)
        self.assertNotIn("sneaky_extra", published)
        self.assertNotIn("claude-secret", published)
        self.assertNotIn("not-a-date", published)
        # the bounded parts stay: the path and the constraint, not the value
        self.assertIn("task: must not carry 'repo' here", r.stderr)
        self.assertIn("task: has properties the schema does not allow", r.stderr)
        self.assertIn("agent/harness: is not one of the allowed values", r.stderr)
        self.assertIn("published_at: does not match the required pattern", r.stderr)
        paths = {e["path"] for e in r.quarantine[0]["errors"]}
        self.assertIn("task", paths)
        self.assertIn("agent/harness", paths)
        self.assertIn("published_at", paths)

    def test_missing_required_properties_are_reported_once(self):
        # jsonschema emits one error per missing property; the value-free
        # rendering names the whole missing set, so the per-property
        # duplicates collapse into a single line (and a single quarantine
        # entry) per path.
        rec = self.sample()[0]
        for field in ("outcome", "agent", "model"):
            del rec[field]
        r = run([rec], quarantine=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("is missing required property 'agent', 'model', 'outcome'", r.stderr)
        self.assertIn("1 errors", r.stdout)
        self.assertEqual(len(r.quarantine), 1)
        self.assertEqual(len(r.quarantine[0]["errors"]), 1)

    def test_quarantine_fails_on_a_record_without_a_usable_id(self):
        # build-index.py excludes by id; a record without one cannot be kept
        # out of the index, so the build must fail rather than publish it.
        rec = self.sample()[0]
        del rec["outcome"]
        rec["id"] = ""
        r = run([rec], quarantine=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("cannot be quarantined", r.stderr)
        self.assertIn("?: <root>:", r.stderr)

    def test_quarantine_flag_needs_a_path(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "records.json")
            with open(path, "w") as f:
                json.dump(self.sample(), f)
            r = subprocess.run(
                [sys.executable, os.path.join(HERE, "validate.py"), SCHEMA, path, "--quarantine"],
                capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage:", r.stderr)

    def test_wrong_argument_count_is_a_usage_error(self):
        r = subprocess.run([sys.executable, os.path.join(HERE, "validate.py"), SCHEMA],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage:", r.stderr)

    def test_missing_id_reports_a_question_mark_id(self):
        # the line format cannot name a record that has no id
        rec = self.sample()[0]
        del rec["outcome"]
        rec.pop("id", None)
        r = run([rec])
        self.assertEqual(r.returncode, 1)
        self.assertIn("?: <root>:", r.stderr)


if __name__ == "__main__":
    unittest.main()
