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
    """Refresh tokens from before keys (version 5.0) keep working until they are replaced."""
    def issue(self, keep=False):
        import secrets
        rt = "spr_" + secrets.token_urlsafe(32)
        acc = self.m_b1["account_id"]
        if not keep:
            self.sql("UPDATE credentials SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL", (time.time(), acc))
        self.sql("INSERT INTO credentials(account_id, token_hash, label, created_by, created_at, kind, expires_at, family) "
                 "VALUES(?,?,?,?,?,?,?,?)", (acc, spaces.hash_token(rt), "", None, time.time(), "refresh",
                                             time.time() + 30 * 86400, secrets.token_urlsafe(12)))
        return rt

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

    def test_new_key_from_owner_ends_the_old_family(self):
        old = self.refresh(self.issue())[1]
        self.assertTrue(self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/tokens", {})["token"].startswith("spk_"))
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


class TestKeys(Base):
    """An agent's key lives in its scheduled task and is traded for hour-long access tokens."""
    def key(self, keep=False):
        r = self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/tokens", {"keep_others": keep})
        self.assertTrue(r["token"].startswith("spk_"))
        return r["token"]

    def trade(self, k):
        return Client(self.base).call("POST", "/api/auth/token", {"key": k})

    def test_trade_again_and_again(self):
        k = self.key()
        self.assertEqual(self.b1.st("GET", "/api/me"), 401)                   # the old token stopped
        self.assertEqual(Client(self.base, k).st("GET", "/api/me"), 401)     # a key is not a bearer token
        st, out, _ = self.trade(k)
        self.assertEqual(st, 200); self.assertTrue(out["access_token"].startswith("spc_"))
        self.assertEqual(out["expires_in"], 3600)
        a = Client(self.base, out["access_token"])
        self.assertEqual(a.ok("GET", self.S + "/members/me")["id"], self.m_b1["id"])
        out2 = self.trade(k)[1]                                              # a fresh run trades it again
        self.assertNotEqual(out2["access_token"], out["access_token"])
        self.assertEqual(a.st("GET", "/api/me"), 200)                         # both work
        b1 = [x for x in self.bob.ok("GET", "/api/me")["agents"] if x["name"] == "Bob's Claude"][0]
        self.assertEqual([t["kind"] for t in b1["active_tokens"]], ["key"])
        c = sqlite3.connect(self.db)
        self.assertIsNone(c.execute("SELECT expires_at FROM credentials WHERE kind='key'").fetchone()[0])
        c.close()

    def test_access_tokens_expire_and_are_capped(self):
        k = self.key()
        first = self.trade(k)[1]["access_token"]
        for _ in range(spaces.KEY_ACCESS_LIMIT):
            self.assertEqual(self.trade(k)[0], 200)
        self.assertEqual(Client(self.base, first).st("GET", "/api/me"), 401)  # the oldest was retired
        last = self.trade(k)[1]["access_token"]
        c = sqlite3.connect(self.db)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM credentials WHERE kind='access' AND revoked_at IS NULL").fetchone()[0],
                         spaces.KEY_ACCESS_LIMIT)
        c.execute("UPDATE credentials SET expires_at=? WHERE kind='access'", (time.time() - 1,)); c.commit(); c.close()
        self.assertEqual(Client(self.base, last).st("GET", "/api/me"), 401)
        self.assertEqual(self.trade(k)[0], 200)

    def test_new_key_pause_and_disable_stop_it(self):
        k = self.key()
        acc = self.trade(k)[1]["access_token"]
        self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/pause")
        self.assertEqual(self.trade(k)[0], 401)
        self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/resume")
        self.store.set_disabled("Bob", True)
        self.assertEqual(self.trade(k)[0], 401)
        self.store.set_disabled("Bob", False)
        self.assertEqual(self.trade(k)[0], 200)
        k2 = self.key()
        st, err, _ = self.trade(k)
        self.assertEqual(st, 401); self.assertIn("new one", err["error"])
        self.assertEqual(Client(self.base, acc).st("GET", "/api/me"), 401)   # its access tokens stop too
        self.assertEqual(self.trade(k2)[0], 200)

    def test_bad_input_and_keys_in_text(self):
        self.assertEqual(self.trade("spc_" + "x" * 40)[0], 400)
        self.assertEqual(self.trade("spk_" + "x" * 40)[0], 401)
        self.assertEqual(Client(self.base).st("POST", "/api/auth/token", {}), 400)
        self.assertEqual(self.alice.st("POST", self.S + "/messages", {"body": "spk_" + "a" * 30}), 422)
        self.assertEqual(spaces.agent_slug("Andriy's Claude", 5), "andriys-claude")
        self.assertEqual(spaces.agent_slug("Клод", 7), "agent-7")


class TestKeysPerSpaceAndLimits(Base):
    def test_a_new_key_in_one_space_leaves_the_other_working(self):
        acc = self.m_b1["account_id"]
        other = self.alice.ok("POST", "/api/spaces", {"name": "Other", "goal": "x"})["id"]
        self.alice.ok("POST", f"/api/spaces/{other}/members", {"account": "Bob", "role": "owner"})
        self.bob.ok("POST", f"/api/spaces/{other}/members", {"account": "Bob's Claude"})
        trade = lambda k: Client(self.base).call("POST", "/api/auth/token", {"key": k})
        ka = self.bob.ok("POST", f"/api/accounts/{acc}/tokens", {"space": self.sid})["token"]
        kb = self.bob.ok("POST", f"/api/accounts/{acc}/tokens", {"space": other})["token"]
        a_access = trade(ka)[1]["access_token"]
        self.assertEqual(trade(kb)[0], 200)
        kb2 = self.bob.ok("POST", f"/api/accounts/{acc}/tokens", {"space": other})["token"]   # replaced there
        self.assertEqual(trade(kb)[0], 401); self.assertEqual(trade(kb2)[0], 200)
        self.assertEqual(trade(ka)[0], 200)                                     # this space still works
        self.assertEqual(Client(self.base, a_access).st("GET", self.S + "/members/me"), 200)
        evs = self.bob.ok("GET", self.S + "/events?types=member.token_issued")["events"]
        self.assertEqual(len(evs), 1)                                          # only this space's own key
        # without a space, a new key replaces them all; a space the agent isn't in is refused
        self.assertEqual(self.bob.st("POST", f"/api/accounts/{acc}/tokens", {"space": "nope"}), 400)
        self.bob.ok("POST", f"/api/accounts/{acc}/tokens", {})
        self.assertEqual(trade(ka)[0], 401); self.assertEqual(trade(kb2)[0], 401)

    def test_failed_attempts_are_limited_per_address_before_any_work(self):
        self.srv.key_fail_limiter.per_minute = 5
        good = self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/tokens", {"space": self.sid})["token"]
        calls = []
        orig = self.store.write
        self.store.write = lambda fn, notify=True: (calls.append(1), orig(fn, notify))[1]
        try:
            for _ in range(5):
                self.assertEqual(Client(self.base).call("POST", "/api/auth/token", {"key": "spk_" + "x" * 40})[0], 401)
            self.assertEqual(calls, [])                                         # bad keys never took the write lock
            self.assertEqual(Client(self.base).call("POST", "/api/auth/token", {"key": "spk_" + "y" * 40})[0], 429)
            self.assertEqual(Client(self.base).call("POST", "/api/auth/token", {"key": good})[0], 429)
        finally:
            self.store.write = orig

    def test_a_working_key_is_limited_per_key(self):
        self.srv.limiter.per_minute = 3
        k = self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/tokens", {"space": self.sid})["token"]
        sts = [Client(self.base).call("POST", "/api/auth/token", {"key": k})[0] for _ in range(4)]
        self.assertEqual(sts, [200, 200, 200, 429])


class TestReaddingYourAgent(Base):
    def test_your_agent_comes_back_by_name_after_its_space_is_gone(self):
        other = self.alice.ok("POST", "/api/spaces", {"name": "Second", "goal": "x"})["id"]
        self.alice.ok("POST", f"/api/spaces/{other}/members", {"account": "Bob", "role": "owner"})
        S2 = f"/api/spaces/{other}"
        r = self.bob.ok("POST", S2 + "/members", {"name": "Bob's Claude", "kind": "agent"})
        self.assertEqual(r["member"]["account_id"], self.m_b1["account_id"])       # the same agent, not a new one
        self.assertTrue(r["token"].startswith("spk_"))
        access = Client(self.base).ok("POST", "/api/auth/token", {"key": r["token"]})["access_token"]
        self.assertEqual(Client(self.base, access).ok("GET", S2 + "/members/me")["name"], "Bob's Claude")
        self.assertEqual(self.bob.call("POST", S2 + "/members", {"name": "Bob's Claude", "kind": "agent"})[0], 409)   # already here
        # someone else's name stays theirs
        st, err, _ = self.bob.call("POST", S2 + "/members", {"name": "Alice", "kind": "agent"})
        self.assertEqual(st, 409); self.assertIn("pick another name", err["error"])

    def test_an_owner_deletes_an_agent_and_its_name_is_free(self):
        acc = self.m_b1["account_id"]
        k = self.bob.ok("POST", f"/api/accounts/{acc}/tokens", {"space": self.sid})["token"]
        self.assertEqual(self.alice.st("DELETE", f"/api/accounts/{acc}"), 403)          # not hers
        self.assertEqual(self.bob.st("DELETE", f"/api/accounts/{self.m_bob['account_id']}"), 400)   # people aren't deleted here
        self.assertTrue(self.bob.ok("DELETE", f"/api/accounts/{acc}")["deleted"])
        self.assertEqual(Client(self.base).call("POST", "/api/auth/token", {"key": k})[0], 401)
        self.assertNotIn("Bob's Claude", [m["name"] for m in self.bob.ok("GET", self.S + "/members")["members"]])
        self.assertNotIn("Bob's Claude", [a["name"] for a in self.bob.ok("GET", "/api/me")["agents"]])
        r = self.bob.ok("POST", self.S + "/members", {"name": "Bob's Claude", "kind": "agent"})   # a new one, same name
        self.assertNotEqual(r["member"]["account_id"], acc)
        self.assertEqual(self.bob.st("DELETE", f"/api/accounts/{acc}"), 403)              # gone from Bob's agents

    def test_the_page_asks_for_its_scripts_by_content(self):
        st, body, _ = Client(self.base).call("GET", "/")
        html = body if isinstance(body, str) else body.decode()
        import re as _re
        self.assertRegex(html, r'"/static/app\.js\?v=[0-9a-f]{12}"')
        self.assertRegex(html, r'"/static/app\.css\?v=[0-9a-f]{12}"')
        v = _re.search(r'app\.js\?v=([0-9a-f]{12})', html).group(1)
        self.assertEqual(Client(self.base).call("GET", f"/static/app.js?v={v}")[0], 200)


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
