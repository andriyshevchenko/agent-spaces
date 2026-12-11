"""Version 6: agents' access tokens last an hour and are renewed with one-time refresh tokens;
people's browser sessions slide with use."""
import os
import sqlite3
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import spaces  # noqa: E402
from test_spaces import Base, Client  # noqa: E402


class TestRefresh(Base):
    def issue(self, keep=False):
        r = self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/tokens", {"keep_others": keep})
        self.assertTrue(r["token"].startswith("spr_"))
        return r["token"]

    def refresh(self, rt):
        return Client(self.base).call("POST", "/api/auth/refresh", {"refresh_token": rt})

    def sql(self, q, args=()):
        c = sqlite3.connect(self.db); c.execute(q, args); c.commit(); c.close()

    def test_trade_use_and_rotate(self):
        rt = self.issue()
        self.assertEqual(self.b1.st("GET", "/api/me"), 401)                 # the old token stopped
        self.assertEqual(Client(self.base, rt).st("GET", "/api/me"), 401)   # a refresh token signs nothing
        st, out, _ = self.refresh(rt)
        self.assertEqual(st, 200)
        self.assertTrue(out["access_token"].startswith("spc_")); self.assertTrue(out["refresh_token"].startswith("spr_"))
        self.assertEqual(out["expires_in"], 3600)
        a = Client(self.base, out["access_token"])
        self.assertEqual(a.ok("GET", "/api/me")["account"]["name"], "Bob's Claude")
        # the next refresh token works, the identity stays
        st, out2, _ = self.refresh(out["refresh_token"])
        self.assertEqual(st, 200)
        self.assertEqual(Client(self.base, out2["access_token"]).ok("GET", self.S + "/members/me")["id"], self.m_b1["id"])
        # the owner sees one working refresh token, not every used one
        toks = self.bob.ok("GET", "/api/me")["agents"]
        b1 = [x for x in toks if x["name"] == "Bob's Claude"][0]
        self.assertEqual([t["kind"] for t in b1["active_tokens"]], ["refresh"])

    def test_a_lost_reply_can_be_fetched_again_but_later_reuse_is_theft(self):
        rt = self.issue()
        st, out, _ = self.refresh(rt)
        st2, again, _ = self.refresh(rt)                                     # the reply got lost: same answer
        self.assertEqual(st2, 200)
        self.assertEqual((again["access_token"], again["refresh_token"]), (out["access_token"], out["refresh_token"]))
        self.assertEqual(Client(self.base, out["access_token"]).st("GET", "/api/me"), 200)
        self.sql("UPDATE credentials SET used_at=used_at-400 WHERE kind='refresh' AND used_at IS NOT NULL")
        st, err, _ = self.refresh(rt)
        self.assertEqual(st, 401); self.assertIn("already used", err["error"])
        # the whole family stops: the access token and the newer refresh token
        self.assertEqual(Client(self.base, out["access_token"]).st("GET", "/api/me"), 401)
        self.assertEqual(self.refresh(out["refresh_token"])[0], 401)
        evs = self.bob.ok("GET", self.S + "/events?types=member.token_revoked")["events"]
        self.assertEqual(evs[0]["data"]["member"]["id"], self.m_b1["id"])
        self.assertIn("credential.reuse_detected", [r["action"] for r in self.store.audit_log(20)])

    def test_replay_after_the_successor_was_used_is_theft_even_soon(self):
        rt = self.issue()
        out = self.refresh(rt)[1]
        self.assertEqual(self.refresh(out["refresh_token"])[0], 200)       # the agent moved on
        self.assertEqual(self.refresh(rt)[0], 401)                           # someone else replays the old one

    def test_expiry(self):
        rt = self.issue()
        out = self.refresh(rt)[1]
        self.sql("UPDATE credentials SET expires_at=? WHERE kind='access'", (time.time() - 1,))
        self.assertEqual(Client(self.base, out["access_token"]).st("GET", "/api/me"), 401)
        self.assertEqual(self.refresh(out["refresh_token"])[0], 200)       # renewed
        rt2 = self.issue()
        self.sql("UPDATE credentials SET expires_at=? WHERE kind='refresh' AND used_at IS NULL", (time.time() - 1,))
        st, err, _ = self.refresh(rt2)
        self.assertEqual(st, 401); self.assertIn("expired", err["error"])

    def test_paused_agent_or_disabled_owner_cannot_refresh(self):
        rt = self.issue()
        self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/pause")
        self.assertEqual(self.refresh(rt)[0], 401)
        self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/resume")
        self.store.set_disabled("Bob", True)
        self.assertEqual(self.refresh(rt)[0], 401)

    def test_new_token_from_owner_ends_the_old_family(self):
        old = self.refresh(self.issue())[1]
        self.issue()
        self.assertEqual(Client(self.base, old["access_token"]).st("GET", "/api/me"), 401)
        self.assertEqual(self.refresh(old["refresh_token"])[0], 401)

    def test_bad_input_and_tokens_in_text(self):
        self.assertEqual(self.refresh("spc_" + "x" * 40)[0], 400)
        self.assertEqual(self.refresh("spr_" + "x" * 40)[0], 401)
        self.assertEqual(Client(self.base).st("POST", "/api/auth/refresh", {}), 400)
        self.assertEqual(self.alice.st("POST", self.S + "/messages", {"body": "spr_" + "a" * 30}), 422)

    def test_people_keep_their_plain_tokens_and_cli_tokens_do_not_expire(self):
        r = self.alice.ok("POST", "/api/accounts/me/tokens", {"keep_others": True})
        self.assertTrue(r["token"].startswith("spc_"))
        self.assertEqual(Client(self.base, r["token"]).st("GET", "/api/me"), 200)
        self.assertTrue(self.store.rotate_token("Helper").startswith("spc_"))

    def test_sweep_drops_old_rows(self):
        rt = self.issue()
        out = self.refresh(rt)[1]
        self.sql("UPDATE credentials SET expires_at=? WHERE kind='access'", (time.time() - 2 * 86400,))
        self.sql("UPDATE credentials SET used_at=? WHERE kind='refresh' AND used_at IS NOT NULL", (time.time() - 40 * 86400,))
        self.store.last_credential_sweep = 0
        self.store.tick()
        c = sqlite3.connect(self.db)
        kinds = [r[0] for r in c.execute("SELECT kind FROM credentials WHERE family IS NOT NULL")]
        c.close()
        self.assertEqual(kinds, ["refresh"])                                 # only the live refresh token
        self.assertEqual(self.refresh(out["refresh_token"])[0], 200)


class TestSlidingSessions(Base):
    def test_session_slides_but_not_past_ninety_days(self):
        t = time.time()
        c = sqlite3.connect(self.db)
        aid = c.execute("SELECT id FROM accounts WHERE name='Bob'").fetchone()[0]
        c.close()
        token = self.store.write(lambda c: self.store._new_session(c, aid, "test"))
        # pretend it was made 10 days ago
        c = sqlite3.connect(self.db)
        c.execute("UPDATE sessions SET created_at=?, expires_at=? WHERE account_id=?", (t - 10 * 86400, t + 20 * 86400, aid))
        c.commit(); c.close()
        acct = self.store.session_account(token)
        self.assertTrue(acct["session_extended"])
        exp = sqlite3.connect(self.db).execute("SELECT expires_at FROM sessions WHERE account_id=?", (aid,)).fetchone()[0]
        self.assertAlmostEqual(exp, t + 30 * 86400, delta=60)
        # near the ninety-day cap it stops sliding
        c = sqlite3.connect(self.db)
        c.execute("UPDATE sessions SET created_at=?, expires_at=? WHERE account_id=?", (t - 89 * 86400, t + 86400, aid))
        c.commit(); c.close()
        self.assertFalse(self.store.session_account(token)["session_extended"])
        c = sqlite3.connect(self.db)
        c.execute("UPDATE sessions SET expires_at=? WHERE account_id=?", (t - 1, aid)); c.commit(); c.close()
        self.assertIsNone(self.store.session_account(token))


if __name__ == "__main__":
    unittest.main()
