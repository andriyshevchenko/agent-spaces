"""People's sign-in: invites, passkeys (with a software authenticator), sessions and login links."""
import base64
import hashlib
import json
import os
import struct
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import passkeys  # noqa: E402
import spaces    # noqa: E402
from test_spaces import Base, Client  # noqa: E402

try:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    HAVE_CRYPTO = True
except ImportError:
    HAVE_CRYPTO = False


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def cbor(v):
    """Just enough CBOR to build what an authenticator sends."""
    def head(major, n):
        if n < 24:
            return bytes([major << 5 | n])
        for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * size):
                return bytes([major << 5 | info]) + n.to_bytes(size, "big")
    if isinstance(v, bool):
        return b"\xf5" if v else b"\xf4"
    if isinstance(v, int):
        return head(0, v) if v >= 0 else head(1, -1 - v)
    if isinstance(v, bytes):
        return head(2, len(v)) + v
    if isinstance(v, str):
        e = v.encode(); return head(3, len(e)) + e
    if isinstance(v, list):
        return head(4, len(v)) + b"".join(cbor(x) for x in v)
    if isinstance(v, dict):
        return head(5, len(v)) + b"".join(cbor(k) + cbor(x) for k, x in v.items())
    raise TypeError(v)


class SoftAuthenticator:
    """A passkey on a pretend device: one P-256 key per credential."""
    def __init__(self, origin, rp_id):
        self.origin, self.rp_id = origin, rp_id
        self.keys = {}    # credential id -> (private key, counter)

    def create(self, opts, origin=None, uv=True):
        pk = opts["publicKey"]
        cred_id = os.urandom(32)
        key = ec.generate_private_key(ec.SECP256R1())
        nums = key.public_key().public_numbers()
        cose = {1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")}
        flags = 0x01 | (0x04 if uv else 0) | 0x40
        auth = (hashlib.sha256(pk["rp"]["id"].encode()).digest() + bytes([flags]) + struct.pack(">I", 0)
                + b"\0" * 16 + struct.pack(">H", len(cred_id)) + cred_id + cbor(cose))
        cd = json.dumps({"type": "webauthn.create", "challenge": pk["challenge"], "origin": origin or self.origin}).encode()
        self.keys[cred_id] = [key, 0]
        return {"id": b64u(cred_id), "rawId": b64u(cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "attestationObject": b64u(cbor({"fmt": "none", "attStmt": {}, "authData": auth}))}}

    def get(self, opts, cred_id=None, counter=None, origin=None):
        pk = opts["publicKey"]
        cred_id = cred_id or list(self.keys)[-1]     # the newest passkey on this device
        key, n = self.keys[cred_id]
        n = n + 1 if counter is None else counter
        self.keys[cred_id][1] = n
        auth = hashlib.sha256(pk["rpId"].encode()).digest() + bytes([0x05]) + struct.pack(">I", n)
        cd = json.dumps({"type": "webauthn.get", "challenge": pk["challenge"], "origin": origin or self.origin}).encode()
        sig = key.sign(auth + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(cred_id), "rawId": b64u(cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cd), "authenticatorData": b64u(auth), "signature": b64u(sig)}}


class Browser(Client):
    """A client that keeps the session cookie and sends the page's Origin, like the web page does."""
    def __init__(self, base, origin):
        super().__init__(base)
        self.origin, self.cookie = origin, None

    def call(self, method, path, body=None, raw=None, headers=None, origin=True):
        h = dict(headers or {})
        if self.cookie:
            h["Cookie"] = f"{spaces.SESSION_COOKIE}={self.cookie}"
        if origin and method not in ("GET", "HEAD"):
            h["Origin"] = self.origin if origin is True else origin
        st, js, hd = super().call(method, path, body, raw, h)
        sc = hd.get("Set-Cookie")
        if sc and sc.startswith(spaces.SESSION_COOKIE + "="):
            v = sc.split(";")[0].split("=", 1)[1]
            self.cookie = v or None
        return st, js, hd


@unittest.skipUnless(HAVE_CRYPTO and passkeys.AVAILABLE, "needs the cryptography package")
class TestPasskeys(Base):
    def setUp(self):
        super().setUp()
        self.origin = "https://spaces.example.test"
        self.srv.origin = self.origin
        self.dev = SoftAuthenticator(self.origin, "spaces.example.test")

    def browser(self):
        return Browser(self.base, self.origin)

    def join(self, b, code, name, dev=None):
        dev = dev or self.dev
        opts = b.ok("POST", "/api/auth/register/options", {"invite": code, "name": name})
        self.assertEqual(opts["publicKey"]["rp"]["id"], "spaces.example.test")
        return b.call("POST", "/api/auth/register/verify", {"challenge_id": opts["challenge_id"], "credential": dev.create(opts)})

    def code(self, path):
        return path.rsplit("/", 1)[1]

    def test_invite_passkey_session_and_sign_in_again(self):
        inv = self.alice.ok("POST", "/api/invites", {"space_id": self.sid, "role": "member"})
        code = self.code(inv["path"])
        info = Client(self.base).ok("GET", f"/api/auth/invites/{code}")
        self.assertEqual((info["space"]["id"], info["invited_by"], info["role"]), (self.sid, "Alice", "member"))
        b = self.browser()
        st, out, hd = self.join(b, code, "Dana")
        self.assertEqual(st, 200, out)
        self.assertIn("HttpOnly", hd["Set-Cookie"]); self.assertIn("SameSite=Strict", hd["Set-Cookie"])
        self.assertIn("Secure", hd["Set-Cookie"])
        self.assertEqual(out["joined_space"], self.sid)
        me = b.ok("GET", "/api/me")
        self.assertEqual((me["account"]["name"], me["account"]["kind"]), ("Dana", "human"))
        self.assertEqual([s["id"] for s in me["spaces"]], [self.sid])
        self.assertEqual(me["account"]["active_tokens"], [])     # a person made from an invite has no API token
        b.ok("POST", self.S + "/messages", {"body": "Hi, Dana here"})
        # the invite is used up
        self.assertEqual(Client(self.base).st("GET", f"/api/auth/invites/{code}"), 410)
        # sign out, then in again with the same passkey
        b.ok("POST", "/api/auth/logout")
        self.assertIsNone(b.cookie)
        self.assertEqual(b.st("GET", "/api/me"), 401)
        b2 = self.browser()
        opts = b2.ok("POST", "/api/auth/login/options")
        self.assertEqual(opts["publicKey"]["allowCredentials"], [])
        st, out, _ = b2.call("POST", "/api/auth/login/verify", {"challenge_id": opts["challenge_id"], "credential": self.dev.get(opts)})
        self.assertEqual(st, 200, out)
        self.assertEqual(b2.ok("GET", "/api/me")["account"]["name"], "Dana")
        # the same challenge can't be used twice
        st, _, _ = b2.call("POST", "/api/auth/login/verify", {"challenge_id": opts["challenge_id"], "credential": self.dev.get(opts)})
        self.assertEqual(st, 400)

    def test_cookie_needs_this_sites_page(self):
        code = self.code(self.alice.ok("POST", "/api/invites", {"space_id": self.sid})["path"])
        b = self.browser()
        self.assertEqual(self.join(b, code, "Eve")[0], 200)
        self.assertEqual(b.call("POST", self.S + "/messages", {"body": "x"}, origin=False)[0], 403)
        self.assertEqual(b.call("POST", self.S + "/messages", {"body": "x"}, origin="https://evil.example")[0], 403)
        self.assertEqual(b.call("POST", self.S + "/messages", {"body": "x"})[0], 200)
        self.assertEqual(b.st("GET", self.S), 200)    # reading needs no Origin

    def test_passkey_answers_are_checked(self):
        code = self.code(self.alice.ok("POST", "/api/invites", {"space_id": self.sid, "max_uses": 5})["path"])
        b = self.browser()
        opts = b.ok("POST", "/api/auth/register/options", {"invite": code, "name": "Mallory"})
        st, out, _ = b.call("POST", "/api/auth/register/verify",
                            {"challenge_id": opts["challenge_id"], "credential": self.dev.create(opts, origin="https://evil.example")})
        self.assertEqual(st, 400); self.assertIn("another site", out["error"])
        opts = b.ok("POST", "/api/auth/register/options", {"invite": code, "name": "Mallory"})
        st, out, _ = b.call("POST", "/api/auth/register/verify",
                            {"challenge_id": opts["challenge_id"], "credential": self.dev.create(opts, uv=False)})
        self.assertEqual(st, 400)
        # taken names are refused before the passkey is made
        self.assertEqual(b.st("POST", "/api/auth/register/options", {"invite": code, "name": "alice"}), 409)
        # a real one, then a forged signature and a counter that goes backwards
        self.assertEqual(self.join(b, code, "Mallory")[0], 200)
        b.ok("POST", "/api/auth/logout")
        opts = b.ok("POST", "/api/auth/login/options")
        bad = self.dev.get(opts)
        bad["response"]["signature"] = b64u(b"\x30\x06\x02\x01\x01\x02\x01\x01")
        self.assertEqual(b.call("POST", "/api/auth/login/verify", {"challenge_id": opts["challenge_id"], "credential": bad})[0], 401)
        opts = b.ok("POST", "/api/auth/login/options")
        self.assertEqual(b.call("POST", "/api/auth/login/verify", {"challenge_id": opts["challenge_id"],
                                                                  "credential": self.dev.get(opts, counter=5)})[0], 200)
        opts = b.ok("POST", "/api/auth/login/options")
        st, out, _ = b.call("POST", "/api/auth/login/verify", {"challenge_id": opts["challenge_id"],
                                                               "credential": self.dev.get(opts, counter=3)})
        self.assertEqual(st, 401); self.assertIn("backwards", out["error"])

    def test_who_may_invite(self):
        self.assertEqual(self.bob.st("POST", "/api/invites", {"space_id": self.sid}), 403)       # a planner, not an owner
        self.assertEqual(self.bob.st("POST", "/api/invites", {}), 403)                           # not a server admin
        self.assertEqual(self.a1.st("POST", "/api/invites", {"space_id": self.sid}), 403)       # agents never invite
        self.assertEqual(self.alice.st("POST", "/api/invites", {"space_id": self.sid, "role": "planner"}), 400)
        server = self.alice.ok("POST", "/api/invites", {"server_admin": True})                    # to the server, no space
        b = self.browser()
        self.assertEqual(self.join(b, self.code(server["path"]), "Frank")[0], 200)
        me = b.ok("GET", "/api/me")
        self.assertTrue(me["can_create_spaces"]); self.assertEqual(me["spaces"], [])
        # a signed-in person opens a space invite: they join
        inv = self.alice.ok("POST", "/api/invites", {"space_id": self.sid, "role": "owner"})
        self.assertEqual(b.ok("POST", f"/api/auth/invites/{self.code(inv['path'])}/accept")["space_id"], self.sid)
        self.assertEqual(b.ok("GET", self.S + "/members/me")["role"], "admin")
        # invites can be listed and revoked
        inv = self.alice.ok("POST", "/api/invites", {"space_id": self.sid})
        self.assertIn(inv["id"], [i["id"] for i in self.alice.ok("GET", "/api/invites")["invites"]])
        self.alice.ok("DELETE", f"/api/invites/{inv['id']}")
        self.assertEqual(Client(self.base).st("GET", f"/api/auth/invites/{self.code(inv['path'])}"), 404)

    def test_login_link_adds_a_passkey_to_an_existing_person(self):
        code = self.store.create_login_link("Bob")
        self.assertEqual(Client(self.base).ok("GET", f"/api/auth/links/{code}")["name"], "Bob")
        b = self.browser()
        opts = b.ok("POST", "/api/auth/register/options", {"link": code})
        st, out, _ = b.call("POST", "/api/auth/register/verify", {"challenge_id": opts["challenge_id"], "credential": self.dev.create(opts)})
        self.assertEqual(st, 200, out)
        self.assertEqual(b.ok("GET", "/api/me")["account"]["name"], "Bob")
        self.assertEqual(self.browser().st("POST", "/api/auth/register/options", {"link": code}), 410)   # one time only
        # signed in, Bob adds a second passkey and can then remove the first
        phone = SoftAuthenticator(self.origin, "spaces.example.test")
        opts = b.ok("POST", "/api/auth/register/options", {})
        self.assertEqual(len(opts["publicKey"]["excludeCredentials"]), 1)
        st, out, _ = b.call("POST", "/api/auth/register/verify", {"challenge_id": opts["challenge_id"], "credential": phone.create(opts)})
        self.assertEqual(st, 200, out)
        keys = b.ok("GET", "/api/auth/passkeys")["passkeys"]
        self.assertEqual(len(keys), 2)
        b.ok("DELETE", f"/api/auth/passkeys/{keys[0]['id']}")
        self.assertEqual(b.st("DELETE", f"/api/auth/passkeys/{keys[1]['id']}"), 409)          # never the last one
        # a device link for yourself
        link = b.ok("POST", "/api/auth/device-link")
        self.assertTrue(link["path"].startswith("/#/link/"))

    def test_session_tokens_are_refused_in_text_and_sign_out_everywhere(self):
        code = self.code(self.alice.ok("POST", "/api/invites", {"space_id": self.sid})["path"])
        b = self.browser()
        self.join(b, code, "Gina")
        self.assertEqual(b.st("POST", self.S + "/messages", {"body": "my cookie is " + b.cookie}), 422)
        other = self.browser()
        opts = other.ok("POST", "/api/auth/login/options")
        other.call("POST", "/api/auth/login/verify", {"challenge_id": opts["challenge_id"], "credential": self.dev.get(opts)})
        self.assertEqual(other.st("GET", "/api/me"), 200)
        b.ok("POST", "/api/auth/logout", {"everywhere": True})
        self.assertEqual(other.st("GET", "/api/me"), 401)

    def test_code_with_ses_and_spc_inside_words_is_fine(self):
        self.alice.ok("POST", self.S + "/messages", {"body": "def test_cases_with_long_names(): pass  # uses_somethinglonger"})
        self.assertEqual(self.alice.st("POST", self.S + "/messages", {"body": "ses_" + "a" * 30}), 422)
        self.assertEqual(self.alice.st("POST", self.S + "/messages", {"body": "token=spc_" + "a" * 30}), 422)

    def test_without_an_origin_passkeys_are_off(self):
        self.srv.origin = None
        self.assertFalse(Client(self.base).ok("GET", "/api/auth/config")["passkeys"])
        self.assertEqual(Client(self.base).st("POST", "/api/auth/login/options"), 503)


if __name__ == "__main__":
    unittest.main()
