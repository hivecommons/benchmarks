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

sys.path.insert(0, HERE)

from jsonschema import ValidationError  # noqa: E402

import validate  # noqa: E402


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

    def test_quarantine_lines_do_not_publish_record_values(self):
        # #221: jsonschema's own messages embed the failing value verbatim
        # (an un-consented repo name, a bad date, the whole task object).
        # Those lines reach the public CI log and the alert issue, so they
        # must describe the failure without echoing the record's content.
        secret_repo = "secret-org/private-repo-name"
        bad_date = "not-a-date"
        rec = self.sample()[0]
        rec["task"]["repo"] = secret_repo
        rec["task"]["repo_consent"] = False
        rec["published_at"] = bad_date
        r = run([rec], quarantine=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.quarantine), 1)
        messages = [e["message"] for e in r.quarantine[0]["errors"]]
        self.assertTrue(messages, r.stderr)
        for message in messages:
            self.assertNotIn(secret_repo, message)
            self.assertNotIn(bad_date, message)
            self.assertNotIn(rec["task"]["kind"], message)
        self.assertNotIn(secret_repo, r.stderr)
        self.assertNotIn(bad_date, r.stderr)
        # the lines still say what failed and where, for triage
        self.assertIn("task", r.stderr)
        self.assertIn("published_at", r.stderr)
        self.assertIn("date-time", r.stderr)

    def test_unexpected_property_is_not_named(self):
        # additionalProperties names the offending property in its message;
        # the property name and its value come from the record, so neither
        # may appear in the output (#221).
        rec = self.sample()[0]
        rec["source"]["oops_a_typo_field"] = "leaked-cluster-label"
        r = run([rec])
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("oops_a_typo_field", r.stderr)
        self.assertNotIn("leaked-cluster-label", r.stderr)
        self.assertIn("source", r.stderr)

    def test_error_messages_name_the_schema_constraint_not_the_value(self):
        rec = self.sample()[0]
        rec["schema_version"] = "3"
        rec["synthetic"] = "yes"
        rec["outcome"]["review_confidence"] = 5
        rec["id"] = "short"
        r = run([rec])
        self.assertEqual(r.returncode, 1)
        self.assertIn("allowed values", r.stderr)          # enum
        self.assertIn("type boolean", r.stderr)            # type
        self.assertIn("bound maximum=1", r.stderr)         # maximum
        self.assertIn("bound minLength=8", r.stderr)       # minLength
        for echoed in ("'3'", "'yes'", "5 is"):
            self.assertNotIn(echoed, r.stderr)


class DescribeErrorTest(unittest.TestCase):
    """Unit tests for validate.describe_error (the value-free rendering)."""

    def error(self, validator, validator_value, instance=None):
        # the message deliberately embeds the instance, like jsonschema's
        # own rendering; describe_error must never return it
        return ValidationError(
            f"leaky {instance!r}", validator=validator,
            validator_value=validator_value, instance=instance)

    def test_required_names_only_the_missing_properties(self):
        err = self.error("required", ["a", "b", "c"], instance={"a": 1, "c": 2})
        self.assertEqual(validate.describe_error(err), "missing required property: b")

    def test_required_with_a_non_object_instance(self):
        # nothing is present, so every required property counts as missing
        err = self.error("required", ["a"], instance="not an object")
        self.assertEqual(validate.describe_error(err), "missing required property: a")

    def test_composite_keywords_name_the_alternatives(self):
        expected = {
            "anyOf": "value is not valid under any of the schema's alternatives",
            "oneOf": "value is not valid under exactly one of the schema's alternatives",
            "allOf": "value is not valid under all of the schema's constraints",
        }
        for keyword, message in expected.items():
            with self.subTest(keyword=keyword):
                self.assertEqual(
                    validate.describe_error(self.error(keyword, [{"type": "string"}], instance=7)),
                    message)

    def test_bounds_render_keyword_and_constraint(self):
        for keyword in ("minimum", "maxLength", "multipleOf", "maxItems"):
            with self.subTest(keyword=keyword):
                message = validate.describe_error(self.error(keyword, 3, instance=9))
                self.assertEqual(message, "value violates the schema bound %s=3" % keyword)
                self.assertNotIn("9", message)

    def test_scalar_keywords_render_the_schema_side(self):
        cases = {
            "pattern": ("^a+$", 'value does not match the schema pattern "^a+$"'),
            "format": ("date-time", "value is not a valid date-time"),
            "type": ("string", "value is not of type string"),
            "enum": (["a", "b"], "value is not one of the schema's allowed values"),
            "const": (True, "value does not equal the schema's constant"),
        }
        for keyword, (constraint, expected) in cases.items():
            with self.subTest(keyword=keyword):
                message = validate.describe_error(self.error(keyword, constraint, instance="leak"))
                self.assertEqual(message, expected)

    def test_type_accepts_a_list_of_types(self):
        err = self.error("type", ["boolean", "null"], instance="leak")
        self.assertEqual(validate.describe_error(err), "value is not of type boolean or null")

    def test_not_renders_the_forbidden_shape(self):
        err = self.error("not", {"required": ["repo"]}, instance={"repo": "leak"})
        message = validate.describe_error(err)
        self.assertIn("forbids", message)
        self.assertIn('"required"', message)
        self.assertNotIn("leak", message)

    def test_unknown_keyword_falls_back_to_the_keyword(self):
        err = self.error("dependentSchemas", {}, instance="leak")
        self.assertEqual(
            validate.describe_error(err),
            "value fails the schema's dependentSchemas constraint")


if __name__ == "__main__":
    unittest.main()
