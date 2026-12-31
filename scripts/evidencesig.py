"""Seal checks for hive evidence bundles (pkg/evidence/sign.go), stdlib only.

hive seals every bundle it writes: `hash` is the hex SHA-256 of the bundle's
canonical JSON with `hash` and `signature` left out, and when the hive holds
a signing key, `signature` is a base64 Ed25519 signature over that hex text
and `signed` is true (#254).

canonical() reproduces hive's evidence.Canonical from the bundle file itself:
object keys sorted, no insignificant whitespace, no HTML escaping, and every
number written exactly as the file spells it (Go decodes with UseNumber, so
`1e-7` stays `1e-7`; Python's float repr would write `1e-07`).

What a check proves: a matching hash means the file is the one hive sealed,
unless whoever changed it also recomputed the hash, which needs no secret.
Only a signature verified under a key that did not come from the same place
as the bundle shows the bundle came from that hive.
"""
import base64
import binascii
import hashlib
import json

SEAL_FIELDS = ("hash", "signature")


class _Num(str):
    """A JSON number kept as the literal text the file holds."""


def _parse_raw(text):
    return json.loads(text, parse_float=_Num, parse_int=_Num, parse_constant=_reject_constant)


def _reject_constant(name):
    # NaN/Infinity are not JSON and Go never writes them.
    raise ValueError(f"non-JSON constant {name}")


def _string(s):
    # Go's encoder (SetEscapeHTML(false)) escapes what json.dumps does with
    # ensure_ascii=False, plus U+2028 and U+2029.
    return json.dumps(s, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _encode(v, out):
    if isinstance(v, _Num):
        out.append(str.__str__(v))
    elif isinstance(v, str):
        out.append(_string(v))
    elif v is True:
        out.append("true")
    elif v is False:
        out.append("false")
    elif v is None:
        out.append("null")
    elif isinstance(v, list):
        out.append("[")
        for i, x in enumerate(v):
            if i:
                out.append(",")
            _encode(x, out)
        out.append("]")
    else:
        out.append("{")
        for i, k in enumerate(sorted(v)):
            if i:
                out.append(",")
            out.append(_string(k))
            out.append(":")
            _encode(v[k], out)
        out.append("}")


def canonical(text):
    """Canonical bytes of the bundle in text, seal fields excluded."""
    doc = _parse_raw(text)
    if not isinstance(doc, dict):
        raise ValueError("bundle is not a JSON object")
    for k in SEAL_FIELDS:
        doc.pop(k, None)
    out = []
    _encode(doc, out)
    return "".join(out).encode("utf-8")


def bundle_hash(text):
    return hashlib.sha256(canonical(text)).hexdigest()


# Ed25519 verification (RFC 8032 section 5.1.7), after the RFC's reference
# code. Verification handles public data only, so it need not be
# constant-time.
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    pa = (y1 - x1) * (y2 - x2) % _P
    pb = (y1 + x1) * (y2 + x2) % _P
    pc = t1 * 2 * _D * t2 % _P
    pd = z1 * 2 * z2 % _P
    e, f, g, h = pb - pa, pd - pc, pd + pc, pb + pa
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(s, pt):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _equal(a, b):
    x1, y1, z1, _ = a
    x2, y2, z2, _ = b
    return (x1 * z2 - x2 * z1) % _P == 0 and (y1 * z2 - y2 * z1) % _P == 0


def _recover_x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _decompress(s):
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_G = (_recover_x(_GY, 0), _GY, 1, _recover_x(_GY, 0) * _GY % _P)


def ed25519_verify(public, msg, sig):
    if len(public) != 32 or len(sig) != 64:
        return False
    a = _decompress(public)
    r = _decompress(sig[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + public + msg).digest(), "little") % _L
    return _equal(_mul(s, _G), _add(r, _mul(h, a)))


def load_public_key(path):
    """A 32-byte Ed25519 public key from path, hex or base64 encoded (the
    encodings hive's LoadSigningKey accepts for the private half)."""
    with open(path) as f:
        text = f.read().strip()
    try:
        raw = bytes.fromhex(text)
    except ValueError:
        try:
            raw = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(f"{path}: public key is neither hex nor base64")
    if len(raw) != 32:
        raise ValueError(f"{path}: public key is {len(raw)} bytes, want 32")
    return raw


def check(text, bundle, public_key=None):
    """(status, reason) for one bundle file's text and its parsed bundle.

    status is one of
      "unsealed"     no hash (written before hive sealed bundles); kept
      "hashed"       hash matches; no key given, so the signature is unchecked
      "verified"     hash matches and the signature verifies under public_key
      "bad"          reject the bundle; reason says why

    With public_key, an unsealed or unsigned bundle is "bad": the caller
    asked for signed evidence and this bundle cannot show it.
    """
    want = bundle.get("hash")
    if not want:
        if public_key is not None:
            return "bad", "not sealed, but a verify key was given"
        return "unsealed", None
    try:
        got = bundle_hash(text)
    except (ValueError, UnicodeEncodeError) as e:
        return "bad", f"cannot canonicalize for the hash check ({e.__class__.__name__})"
    if got != want:
        return "bad", "hash mismatch: bundle content changed after sealing"
    if public_key is None:
        return "hashed", None
    if bundle.get("signed") is not True or not bundle.get("signature"):
        return "bad", "not signed, but a verify key was given"
    try:
        sig = base64.b64decode(bundle["signature"], validate=True)
    except (binascii.Error, ValueError, TypeError):
        return "bad", "signature is not base64"
    if not ed25519_verify(public_key, want.encode(), sig):
        return "bad", "signature does not verify under the given key"
    return "verified", None
