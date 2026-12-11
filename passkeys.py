"""Passkey (WebAuthn) checks for Agent Spaces.

The browser does the hard part; the server checks what it sends back:

- registration: the clientData (type, our challenge, our origin), the authenticator data (our
  relying-party id, user present), and takes the new credential's public key out of it. Attestation
  is not checked: we ask for "none", because who made the authenticator doesn't matter here.
- sign-in: the same checks, then the signature over authenticatorData + SHA-256(clientDataJSON)
  with the stored public key, and the signature counter.

Needs the `cryptography` package (Ubuntu: python3-cryptography) for the signature itself; everything
else is the standard library. Supported keys: ES256 (P-256), EdDSA (Ed25519) and RS256.
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
    AVAILABLE = True
except ImportError:   # the server still runs (agents use tokens); passkeys are off
    AVAILABLE = False

ALG_ES256, ALG_EDDSA, ALG_RS256 = -7, -8, -257
SUPPORTED_ALGS = (ALG_ES256, ALG_EDDSA, ALG_RS256)

FLAG_UP, FLAG_UV, FLAG_AT, FLAG_ED = 0x01, 0x04, 0x40, 0x80


class PasskeyError(Exception):
    """The browser's answer doesn't check out. The message is safe to show."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text) -> bytes:
    if not isinstance(text, str) or len(text) > 20000:
        raise PasskeyError("expected base64url text")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise PasskeyError("bad base64url")


# -- CBOR (only what WebAuthn uses) -----------------------------------------------------------

def cbor_decode(data: bytes, pos: int = 0, depth: int = 0):
    """Decode one CBOR item at pos. Returns (value, next_pos)."""
    if depth > 16:
        raise PasskeyError("CBOR nested too deep")
    if pos >= len(data):
        raise PasskeyError("CBOR ended early")
    ib = data[pos]
    major, info = ib >> 5, ib & 0x1F
    pos += 1
    if info < 24:
        arg = info
    elif info in (24, 25, 26, 27):
        size = 1 << (info - 24)
        if pos + size > len(data):
            raise PasskeyError("CBOR ended early")
        arg = int.from_bytes(data[pos:pos + size], "big")
        pos += size
    else:
        raise PasskeyError("CBOR: indefinite lengths are not supported")
    if major == 0:
        return arg, pos
    if major == 1:
        return -1 - arg, pos
    if major in (2, 3):
        if pos + arg > len(data):
            raise PasskeyError("CBOR ended early")
        raw = data[pos:pos + arg]
        pos += arg
        if major == 3:
            try:
                return raw.decode("utf-8"), pos
            except UnicodeDecodeError:
                raise PasskeyError("CBOR: bad text")
        return raw, pos
    if major == 4:
        if arg > 1000:
            raise PasskeyError("CBOR array too long")
        out = []
        for _ in range(arg):
            v, pos = cbor_decode(data, pos, depth + 1)
            out.append(v)
        return out, pos
    if major == 5:
        if arg > 1000:
            raise PasskeyError("CBOR map too long")
        out = {}
        for _ in range(arg):
            k, pos = cbor_decode(data, pos, depth + 1)
            v, pos = cbor_decode(data, pos, depth + 1)
            if isinstance(k, (list, dict)):
                raise PasskeyError("CBOR: unsupported map key")
            out[k] = v
        return out, pos
    if major == 6:   # tag: keep the value
        return cbor_decode(data, pos, depth + 1)
    if major == 7:
        if info == 20:
            return False, pos
        if info == 21:
            return True, pos
        if info in (22, 23):
            return None, pos
    raise PasskeyError("CBOR: unsupported item")


# -- authenticator data and keys -----------------------------------------------------------------

def parse_auth_data(ad: bytes) -> dict:
    if len(ad) < 37:
        raise PasskeyError("authenticator data is too short")
    out = {"rp_id_hash": ad[:32], "flags": ad[32], "sign_count": struct.unpack(">I", ad[33:37])[0]}
    pos = 37
    if out["flags"] & FLAG_AT:
        if len(ad) < pos + 18:
            raise PasskeyError("authenticator data is too short")
        out["aaguid"] = ad[pos:pos + 16]
        n = struct.unpack(">H", ad[pos + 16:pos + 18])[0]
        pos += 18
        if n < 16 or n > 1023 or len(ad) < pos + n:
            raise PasskeyError("bad credential id")
        out["credential_id"] = ad[pos:pos + n]
        pos += n
        out["cose_key"], pos = cbor_decode(ad, pos)
    return out


def cose_to_spki(cose) -> tuple[int, bytes]:
    """COSE public key -> (alg, SubjectPublicKeyInfo DER)."""
    if not AVAILABLE:
        raise PasskeyError("passkeys need the 'cryptography' package on the server")
    if not isinstance(cose, dict):
        raise PasskeyError("bad public key")
    kty, alg = cose.get(1), cose.get(3)
    try:
        if kty == 2 and alg == ALG_ES256 and cose.get(-1) == 1:
            x, y = cose.get(-2), cose.get(-3)
            if not (isinstance(x, bytes) and isinstance(y, bytes) and len(x) == 32 and len(y) == 32):
                raise PasskeyError("bad P-256 key")
            key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + x + y)
        elif kty == 1 and alg == ALG_EDDSA and cose.get(-1) == 6:
            x = cose.get(-2)
            if not (isinstance(x, bytes) and len(x) == 32):
                raise PasskeyError("bad Ed25519 key")
            key = ed25519.Ed25519PublicKey.from_public_bytes(x)
        elif kty == 3 and alg == ALG_RS256:
            n, e = cose.get(-1), cose.get(-2)
            if not (isinstance(n, bytes) and isinstance(e, bytes)) or len(n) < 256:
                raise PasskeyError("bad RSA key (at least 2048 bits)")
            key = rsa.RSAPublicNumbers(int.from_bytes(e, "big"), int.from_bytes(n, "big")).public_key()
        else:
            raise PasskeyError("this kind of passkey isn't supported (use ES256, EdDSA or RS256)")
    except ValueError:
        raise PasskeyError("bad public key")
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return alg, der


def verify_signature(alg: int, spki_der: bytes, signature: bytes, data: bytes) -> bool:
    if not AVAILABLE:
        raise PasskeyError("passkeys need the 'cryptography' package on the server")
    key = serialization.load_der_public_key(spki_der)
    try:
        if alg == ALG_ES256:
            key.verify(signature, data, ec.ECDSA(hashes.SHA256()))
        elif alg == ALG_EDDSA:
            key.verify(signature, data)
        elif alg == ALG_RS256:
            key.verify(signature, data, padding.PKCS1v15(), hashes.SHA256())
        else:
            return False
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


# -- the two ceremonies ------------------------------------------------------------------------------

def _client_data(raw: bytes, want_type: str, challenge: bytes, origin: str) -> None:
    try:
        cd = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise PasskeyError("bad clientDataJSON")
    if not isinstance(cd, dict) or cd.get("type") != want_type:
        raise PasskeyError("wrong kind of passkey answer")
    got = cd.get("challenge")
    if not isinstance(got, str) or unb64u(got) != challenge:
        raise PasskeyError("this passkey answer is for another request; try again")
    if cd.get("origin") != origin:
        raise PasskeyError("this passkey answer came from another site")
    if cd.get("crossOrigin") is True:
        raise PasskeyError("passkey answers from inside another site are refused")


def _check_auth_data(ad: dict, rp_id: str, require_uv: bool) -> None:
    if ad["rp_id_hash"] != hashlib.sha256(rp_id.encode("utf-8")).digest():
        raise PasskeyError("this passkey belongs to another site")
    if not ad["flags"] & FLAG_UP:
        raise PasskeyError("the passkey didn't confirm that someone was there")
    if require_uv and not ad["flags"] & FLAG_UV:
        raise PasskeyError("the passkey didn't check who you are (PIN, face or fingerprint)")


def verify_registration(credential: dict, challenge: bytes, origin: str, rp_id: str, require_uv: bool = True) -> dict:
    """Check a navigator.credentials.create() answer. Returns credential_id (base64url), public_key (DER),
    alg and sign_count."""
    if not isinstance(credential, dict) or not isinstance(credential.get("response"), dict):
        raise PasskeyError("send the passkey answer as {id, response: {clientDataJSON, attestationObject}}")
    resp = credential["response"]
    _client_data(unb64u(resp.get("clientDataJSON")), "webauthn.create", challenge, origin)
    att, end = cbor_decode(unb64u(resp.get("attestationObject")))
    if not isinstance(att, dict) or not isinstance(att.get("authData"), bytes):
        raise PasskeyError("bad attestationObject")
    ad = parse_auth_data(att["authData"])
    _check_auth_data(ad, rp_id, require_uv)
    if "credential_id" not in ad:
        raise PasskeyError("the passkey answer has no new credential")
    if credential.get("id") is not None and unb64u(credential["id"]) != ad["credential_id"]:
        raise PasskeyError("the credential id doesn't match")
    alg, der = cose_to_spki(ad["cose_key"])
    return {"credential_id": b64u(ad["credential_id"]), "public_key": der, "alg": alg, "sign_count": ad["sign_count"]}


def verify_assertion(credential: dict, challenge: bytes, origin: str, rp_id: str, public_key: bytes, alg: int,
                     stored_count: int, require_uv: bool = True) -> int:
    """Check a navigator.credentials.get() answer against the stored key. Returns the new sign count."""
    if not isinstance(credential, dict) or not isinstance(credential.get("response"), dict):
        raise PasskeyError("send the passkey answer as {id, response: {...}}")
    resp = credential["response"]
    cdj = unb64u(resp.get("clientDataJSON"))
    _client_data(cdj, "webauthn.get", challenge, origin)
    raw_ad = unb64u(resp.get("authenticatorData"))
    ad = parse_auth_data(raw_ad)
    _check_auth_data(ad, rp_id, require_uv)
    if not verify_signature(alg, public_key, unb64u(resp.get("signature")), raw_ad + hashlib.sha256(cdj).digest()):
        raise PasskeyError("the passkey's signature doesn't check out")
    count = ad["sign_count"]
    # A counter that goes backwards means a cloned authenticator. Synced passkeys always send 0.
    if count != 0 or stored_count != 0:
        if count <= stored_count:
            raise PasskeyError("this passkey's counter went backwards; it may have been copied")
    return count
