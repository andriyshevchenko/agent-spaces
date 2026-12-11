"""Fixes from the independent review of versions 5 and 6."""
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


class TestInvitesFollowTheirMaker(Base):
    def setUp(self):
        super().setUp()
        self.alice.ok("PATCH", f"{self.S}/members/{self.m_bob['id']}", {"role": "owner"})

    def code(self, inv):
        return inv["path"].rsplit("/", 1)[1]

    def test_removed_owner_cannot_use_or_hand_out_their_invites(self):
        inv = self.bob.ok("POST", "/api/invites", {"space_id": self.sid, "role": "owner", "max_uses": 50})
        # another owner sees it and could cancel it
        self.assertIn(inv["id"], [i["id"] for i in self.alice.ok("GET", "/api/invites?space=" + self.sid)["invites"]])
        self.alice.ok("POST", f"{self.S}/members/{self.m_bob['id']}/remove")
        self.assertEqual(Client(self.base).st("GET", f"/api/auth/invites/{self.code(inv)}"), 404)   # cancelled with him
        self.assertEqual(self.bob.st("POST", f"/api/auth/invites/{self.code(inv)}/accept"), 404)

    def test_demoted_owner_invites_stop_and_owners_cancel_each_others(self):
        inv = self.bob.ok("POST", "/api/invites", {"space_id": self.sid})
        inv2 = self.bob.ok("POST", "/api/invites", {"space_id": self.sid})
        self.alice.ok("DELETE", f"/api/invites/{inv2['id']}")                 # an owner cancels another's invite
        self.assertEqual(self.guest.st("DELETE", f"/api/invites/{inv['id']}"), 404)
        self.alice.ok("PATCH", f"{self.S}/members/{self.m_bob['id']}", {"role": "member"})
        self.assertEqual(Client(self.base).st("GET", f"/api/auth/invites/{self.code(inv)}"), 404)

    def test_maker_who_lost_the_right_by_other_means(self):
        inv = self.bob.ok("POST", "/api/invites", {"space_id": self.sid})
        c = sqlite3.connect(self.db)   # e.g. an older database: the invite is still there, the right is not
        c.execute("UPDATE members SET role='member' WHERE id=?", (self.m_bob["id"],)); c.commit(); c.close()
        self.assertEqual(Client(self.base).st("GET", f"/api/auth/invites/{self.code(inv)}"), 410)
        srv = self.alice.ok("POST", "/api/invites", {})
        self.store.set_server_admin("Alice", False)
        self.assertEqual(Client(self.base).st("GET", f"/api/auth/invites/{self.code(srv)}"), 404)


class TestApiTokenCannotMakePasskeys(Base):
    def test_bearer_token_cannot_add_a_passkey_or_device_link(self):
        self.srv.origin = "https://spaces.example.test"
        st, out, _ = self.alice.call("POST", "/api/auth/register/options", {})
        self.assertEqual(st, 400)                                              # treated as not signed in
        self.assertEqual(self.alice.st("POST", "/api/auth/device-link", {}), 403)


class TestLeaseKeepsItsId(Base):
    def test_lapsed_lease_nobody_took_renews_with_the_same_id(self):
        s1 = self.b1.ok("POST", self.S + "/session", {"minutes": 5})
        c = sqlite3.connect(self.db)
        c.execute("UPDATE members SET session_until=? WHERE id=?", (time.time() - 60, self.m_b1["id"]))
        c.commit(); c.close()
        again = self.b1.ok("POST", self.S + "/session", {"session": s1["session"], "minutes": 20})
        self.assertEqual(again["session"], s1["session"])
        self.assertTrue(self.b1.ok("POST", self.S + "/session/end", {"session": s1["session"]})["ended"])


class TestDecisionGoalReachesTheChat(Base):
    def test_goal_from_a_decision_and_its_veto_are_posted(self):
        d = self.alice.ok("POST", self.S + "/debates", {"title": "Which goal?", "positions_minutes": 0, "discussion_minutes": 0,
                                                        "voting_minutes": 1, "options": [{"label": "Bigger", "goal": "Plant the whole field"},
                                                                                         {"label": "Same"}]})
        for who in (self.a1, self.b1, self.helper):
            who.ok("PUT", self.S + f"/debates/{d['id']}/ballot", {"ranking": ["A", "B"], "reason": "more food"})
        self.assertEqual(self.alice.ok("GET", self.S)["space"]["goal"], "Plant the whole field")
        msgs = self.b1.ok("GET", self.S + "/messages?kind=goal")["messages"]
        self.assertEqual((msgs[-1]["body"], msgs[-1]["author"], msgs[-1]["debate_id"]), ("Plant the whole field", None, d["id"]))
        self.alice.ok("POST", self.S + f"/debates/{d['id']}/veto", {"reason": "too much"})
        self.assertEqual(self.b1.ok("GET", self.S + "/messages?kind=goal")["messages"][-1]["body"], "Plant it")


class TestShutdownEndsWaits(Base):
    def test_long_poll_returns_when_the_server_stops(self):
        import threading
        out = {}

        def wait():
            t0 = time.monotonic()
            self.store.wait_events(self.alice.ok("GET", self.S + "/members/me") | {"space_id": self.sid, "kind": "human"},
                                   10 ** 9, 40, 10)
            out["t"] = time.monotonic() - t0
        th = threading.Thread(target=wait); th.start()
        time.sleep(0.3)
        self.store.stopping.set()
        with self.store.cond:
            self.store.version += 1; self.store.cond.notify_all()
        th.join(5)
        self.assertLess(out.get("t", 99), 3)


class TestClientAddress(Base):
    rate = 240

    def test_proxy_header_is_trusted_only_when_configured(self):
        self.srv.ip_limiter = spaces.RateLimiter(3)
        anon = Client(self.base)
        codes = [anon.call("GET", "/api/auth/config", headers={"CF-Connecting-IP": f"10.0.0.{i}"})[0] for i in range(4)]
        self.assertEqual(codes[3], 429)                                       # the header is ignored by default
        self.srv.ip_limiter = spaces.RateLimiter(3)
        self.srv.client_ip_header = "CF-Connecting-IP"
        codes = [anon.call("GET", "/api/auth/config", headers={"CF-Connecting-IP": f"10.0.1.{i}"})[0] for i in range(4)]
        self.assertEqual(codes, [200] * 4)

    def test_rate_limiter_forgets_idle_keys(self):
        rl = spaces.RateLimiter(5)
        for i in range(20005):
            rl.allow(i)
        for q in rl.hits.values():
            q.clear()
        rl.allow("x")
        self.assertLess(len(rl.hits), 10)


class TestDeliberatelyNoCoordinator(Base):
    def test_an_owner_who_clears_the_role_gets_time(self):
        self.bob.ok("PUT", f"{self.S}/members/{self.m_b1['id']}/guardrails", {"body": "ok"})
        self.bob.ok("PATCH", f"{self.S}/members/{self.m_b1['id']}", {"autonomous": True})
        self.b1.ok("POST", self.S + "/heartbeat", {})
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        self.alice.ok("PATCH", self.S, {"coordinator_id": None})
        self.store.last_coordinator_check = 0; self.store.tick()
        self.assertIsNone(self.alice.ok("GET", self.S)["space"]["coordinator"])
        c = sqlite3.connect(self.db)
        c.execute("UPDATE events SET created_at=0 WHERE type='coordinator.changed'"); c.commit(); c.close()
        self.store.last_coordinator_check = 0; self.store.tick()
        self.assertEqual(self.alice.ok("GET", self.S)["space"]["coordinator"]["name"], "Bob's Claude")


if __name__ == "__main__":
    unittest.main()
