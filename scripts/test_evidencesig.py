"""Tests for evidencesig, the seal check on hive evidence bundles (#254).

testdata/evidence-sealed-*.json were written by hive's own code
(evidence.Seal, then json.MarshalIndent as pkg/github/review_evidence.go
writes bundles) from a bundle chosen to exercise the canonical encoding:
HTML characters, U+2028, non-ASCII, control escapes and a float Go spells
as 1e-7. The signed one uses the test key whose seed is bytes 0..31.
"""
import base64
import json
import os
import tempfile
import unittest

import evidencesig as es

HERE = os.path.dirname(os.path.abspath(__file__))
TEST_PUB = bytes.fromhex("03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8")


def golden(name):
    with open(os.path.join(HERE, "testdata", f"evidence-sealed-{name}.json"), encoding="utf-8") as f:
        text = f.read()
    return text, json.loads(text)


class CanonicalTest(unittest.TestCase):
    def test_matches_hive_hash_for_both_golden_bundles(self):
        for name in ("unsigned", "signed"):
            text, b = golden(name)
            self.assertEqual(es.bundle_hash(text), b["hash"], name)

    def test_numbers_keep_their_literal_spelling(self):
        self.assertEqual(es.canonical('{"b":1e-7,"a":1,"c":[0.30,true,false,null]}'),
                         b'{"a":1,"b":1e-7,"c":[0.30,true,false,null]}')

    def test_seal_fields_excluded_and_go_string_escapes(self):
        got = es.canonical('{"hash":"x","signature":"y","s":"<&>\\u2028\\u2029\\u0001\\t\\u00e9"}')
        self.assertEqual(got, '{"s":"<&>\\u2028\\u2029\\u0001\\té"}'.encode())

    def test_rejects_non_object_and_non_json_constants(self):
        with self.assertRaises(ValueError):
            es.canonical("[1]")
        with self.assertRaises(ValueError):
            es.canonical('{"a":NaN}')


class Ed25519Test(unittest.TestCase):
    # RFC 8032 section 7.1, TEST 1 (empty message).
    PUB = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    SIG = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")

    def test_rfc8032_vector(self):
        self.assertTrue(es.ed25519_verify(self.PUB, b"", self.SIG))
        self.assertFalse(es.ed25519_verify(self.PUB, b"x", self.SIG))
        bad = bytearray(self.SIG)
        bad[0] ^= 1
        self.assertFalse(es.ed25519_verify(self.PUB, b"", bytes(bad)))

    def test_malformed_inputs_fail(self):
        self.assertFalse(es.ed25519_verify(self.PUB[:31], b"", self.SIG))
        self.assertFalse(es.ed25519_verify(self.PUB, b"", self.SIG[:63]))
        # s >= L is rejected (signature malleability).
        big = self.SIG[:32] + (2 ** 253).to_bytes(32, "little")
        self.assertFalse(es.ed25519_verify(self.PUB, b"", big))
        # y >= p does not decode to a point.
        self.assertFalse(es.ed25519_verify(b"\xff" * 31 + b"\x7f", b"", self.SIG))
        # A y with no matching x on the curve (y=2) does not decode either.
        self.assertFalse(es.ed25519_verify((2).to_bytes(32, "little"), b"", self.SIG))

    def test_decompress_edge_points(self):
        # y=1 has x=0: sign 0 decodes, sign 1 does not.
        self.assertIsNotNone(es._decompress((1).to_bytes(32, "little")))
        self.assertIsNone(es._decompress((1 | 1 << 255).to_bytes(32, "little")))


class LoadPublicKeyTest(unittest.TestCase):
    def write(self, d, text):
        p = os.path.join(d, "k")
        with open(p, "w") as f:
            f.write(text)
        return p

    def test_hex_and_base64(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(es.load_public_key(self.write(d, TEST_PUB.hex() + "\n")), TEST_PUB)
            self.assertEqual(es.load_public_key(self.write(d, base64.b64encode(TEST_PUB).decode())), TEST_PUB)

    def test_bad_encoding_and_length(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "neither hex nor base64"):
                es.load_public_key(self.write(d, "not a key!"))
            with self.assertRaisesRegex(ValueError, "16 bytes, want 32"):
                es.load_public_key(self.write(d, "00" * 16))


class CheckTest(unittest.TestCase):
    def test_statuses_without_key(self):
        self.assertEqual(es.check("{}", {}), ("unsealed", None))
        for name in ("unsigned", "signed"):
            text, b = golden(name)
            self.assertEqual(es.check(text, b), ("hashed", None))

    def test_signed_bundle_verifies_under_its_key(self):
        text, b = golden("signed")
        self.assertEqual(es.check(text, b, TEST_PUB), ("verified", None))

    def test_any_edit_fails_the_hash(self):
        text, _ = golden("signed")
        for old, new in (('"number": 7', '"number": 8'), ('"signed": true', '"signed": false'),
                         ('"verdict": "comment"', '"verdict": "approve"')):
            t = text.replace(old, new, 1)
            self.assertNotEqual(t, text)
            self.assertEqual(es.check(t, json.loads(t)),
                             ("bad", "hash mismatch: bundle content changed after sealing"), old)

    def test_whitespace_does_not_matter(self):
        text, b = golden("signed")
        t = json.dumps(json.loads(text.replace("1e-7", '"KEEP"'))).replace('"KEEP"', "1e-7")
        self.assertEqual(es.check(t, json.loads(t), TEST_PUB), ("verified", None))

    def test_key_requires_seal_and_signature(self):
        self.assertEqual(es.check("{}", {}, TEST_PUB), ("bad", "not sealed, but a verify key was given"))
        text, b = golden("unsigned")
        self.assertEqual(es.check(text, b, TEST_PUB), ("bad", "not signed, but a verify key was given"))

    def test_wrong_key_or_bad_signature(self):
        text, b = golden("signed")
        self.assertEqual(es.check(text, b, Ed25519Test.PUB),
                         ("bad", "signature does not verify under the given key"))
        # The signature is outside the hash, so swapping it keeps the hash valid.
        b2 = dict(b, signature="!!")
        self.assertEqual(es.check(text, b2, TEST_PUB), ("bad", "signature is not base64"))

    def test_uncanonicalizable_bundle_is_bad(self):
        # A lone surrogate cannot be encoded the way Go would hash it.
        text = '{"hash":"x","s":"\\ud800"}'
        status, why = es.check(text, json.loads(text))
        self.assertEqual(status, "bad")
        self.assertIn("cannot canonicalize", why)


if __name__ == "__main__":
    unittest.main()
