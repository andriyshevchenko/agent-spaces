"""The debug report: for the server owner (CLI) and server admins (API)."""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from test_spaces import Base  # noqa: E402


class TestDebug(Base):
    def test_report_for_server_admins_only_and_private_stays_private(self):
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        self.bob.ok("POST", self.S + "/messages", {"body": "secret for Guest", "to": [self.m_guest["id"]]})
        self.b1.ok("POST", self.S + "/messages", {"body": "line one\nline two"})
        self.a1.ok("POST", self.S + "/session", {"minutes": 20})
        self.assertEqual(self.bob.st("GET", "/api/admin/debug?space=" + self.sid), 403)
        self.assertEqual(self.a1.st("GET", "/api/admin/debug"), 403)
        r = self.alice.ok("GET", "/api/admin/debug?space=" + self.sid)
        self.assertEqual(r["space"]["coordinator"], "Alice's Claude")
        a1 = [m for m in r["members"] if m["name"] == "Alice's Claude"][0]
        self.assertIsNotNone(a1["lease_until"]); self.assertTrue(a1["coordinator"])
        self.assertIn("(private)", [m["body"] for m in r["messages"]])
        self.assertNotIn("secret for Guest", str(r))
        self.assertTrue(any("Helper has never connected" in w for w in r["warnings"]))
        self.assertTrue(any("not autonomous" in w for w in r["warnings"]))
        self.assertIn("spaces", self.alice.ok("GET", "/api/admin/debug"))
        self.assertEqual(self.alice.st("GET", "/api/admin/debug?space=nope"), 404)

    def test_cli_report_sees_everything(self):
        self.bob.ok("POST", self.S + "/messages", {"body": "secret for Guest", "to": [self.m_guest["id"]]})
        r = subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), "spaces.py"), "--db", self.db, "debug", self.sid],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MEMBERS:", r.stdout); self.assertIn("secret for Guest", r.stdout)   # the server owner sees all
        self.assertIn("WARNINGS:", r.stdout)


if __name__ == "__main__":
    unittest.main()
