"""The harness ids are listed three times; pin all of them to hive's.

A harness hive exports but the schema does not list fails validation, and one
such record stops the whole Pages build (#156).
"""
import importlib.util
import json
import os
import re
import unittest

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, "..")

# hive src/pkg/evidence/benchmarks/convert.go knownHarnesses, plus its
# "other" bucket. A new backend in hive is added here and to the three lists.
HIVE_HARNESSES = set("""agy aider bob claude cline codewhale codex copilot crush droid gemini goose
grok hermes kilo kiro muse omnigent omp openclaw opencode openhands pi qwen clanker other""".split())

_spec = importlib.util.spec_from_file_location("convert_evidence_harness", os.path.join(HERE, "convert-evidence.py"))
ce = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ce)


class HarnessesAgreeTest(unittest.TestCase):
    def test_schema_accepts_every_hive_harness(self):
        with open(os.path.join(ROOT, "schema", "result.schema.json")) as f:
            schema = json.load(f)
        self.assertEqual(set(schema["properties"]["agent"]["properties"]["harness"]["enum"]), HIVE_HARNESSES)

    def test_converter_keeps_every_hive_harness(self):
        self.assertEqual(ce.HARNESSES | {"other"}, HIVE_HARNESSES)

    def test_site_labels_every_hive_harness(self):
        with open(os.path.join(ROOT, "site", "app.js")) as f:
            block = re.search(r"const HARNESS_LABELS = \{(.*?)\};", f.read(), re.S).group(1)
        self.assertEqual(set(re.findall(r'(\w+):\s*"', block)), HIVE_HARNESSES)


if __name__ == "__main__":
    unittest.main()
