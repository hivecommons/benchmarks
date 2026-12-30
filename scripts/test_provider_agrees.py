"""Cross-check of convert-evidence.provider_of against modelid.

provider_of fills model.provider on exported records; modelid.resolve keys the
index's vendor column (docs/INVENTORY.md maps model.provider to modelfamily,
and schema/result.schema.json describes it as the vendor family). This test
pins that provider_of delegates to resolve, so a provider_of that grows its
own attribution rule again — the state #189 filed, where a gateway prefix
such as openai-codex/ landed in the provider cell next to a vendor dim of
"openai" — fails CI instead of silently splitting a vendor's rows.
"""
import importlib.util
import os
import unittest

from modelid import GATEWAYS, VENDOR_FAMILIES, resolve

_spec = importlib.util.spec_from_file_location(
    "convert_evidence_agree", os.path.join(os.path.dirname(__file__), "convert-evidence.py"))
ce = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ce)

# Raw ids as harnesses report them: gateway-prefixed, bare family, a
# CANONICAL_OVERRIDES family, effort-suffixed, auto and junk.
SAMPLE_IDS = [
    "openai-codex/gpt-6", "github-copilot/claude-sonnet-5-5", "rits/zai-org/glm-5-3",
    "claude-opus-4-6", "GPT-5", "gemini-3-pro", "sonnet", "gpt-5.6-sol:high",
    "mystery", "auto", "", None,
]


class ProviderAgreesTest(unittest.TestCase):
    def test_every_family_resolves_to_same_vendor(self):
        for family, vendor in VENDOR_FAMILIES.items():
            raw = f"{family}-x"
            with self.subTest(family=family):
                self.assertEqual(resolve(raw)[1], vendor)
                self.assertEqual(ce.provider_of(raw), resolve(raw)[1],
                                 "provider_of and modelid disagree; keep one table in modelid.VENDOR_FAMILIES")

    def test_provider_of_agrees_with_resolve_on_sample_ids(self):
        for raw in SAMPLE_IDS:
            with self.subTest(raw=raw):
                self.assertEqual(ce.provider_of(raw), resolve(raw)[1],
                                 "provider_of must delegate to modelid.resolve, the documented mapping")

    def test_gateway_prefix_folds_to_family_vendor(self):
        # The case #189 filed: the gateway names the routing layer, never the
        # vendor, so the provider dim must match the index's vendor dim.
        for gateway in sorted(GATEWAYS):
            raw = f"{gateway}/gpt-6"
            with self.subTest(gateway=gateway):
                self.assertEqual(ce.provider_of(raw), resolve(raw)[1])
                self.assertNotEqual(ce.provider_of(raw), gateway)
        self.assertEqual(ce.provider_of("openai-codex/gpt-6"), "openai")


if __name__ == "__main__":
    unittest.main()
