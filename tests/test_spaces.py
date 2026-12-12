"""End-to-end tests: a real server on a random port, real HTTP calls."""
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import spaces  # noqa: E402


class Client:
    def __init__(self, base, token=None):
        self.base, self.token = base, token

    def call(self, method, path, body=None, raw=None, headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                txt = r.read()
                try:
                    return r.status, json.loads(txt or b"null"), dict(r.headers)
                except ValueError:
                    return r.status, txt, dict(r.headers)
        except urllib.error.HTTPError as e:
            txt = e.read()
            try:
                return e.code, json.loads(txt), dict(e.headers)
            except ValueError:
                return e.code, txt, dict(e.headers)

    def ok(self, method, path, body=None):
        st, js, _ = self.call(method, path, body)
        if st != 200:
            raise AssertionError(f"{method} {path} -> {st} {js}")
        return js

    def st(self, method, path, body=None):
        return self.call(method, path, body)[0]


class Base(unittest.TestCase):
    rate = 0

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "t.db")
        self.store = spaces.Store(self.db)
        self.srv = spaces.SpacesServer(("127.0.0.1", 0), self.store, rate=self.rate, quiet=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        s = self.store
        _, t = s.create_account("Alice", "human", server_admin=True); self.alice = Client(self.base, t)
        _, t = s.create_account("Bob", "human"); self.bob = Client(self.base, t)
        _, t = s.create_account("Guest", "human"); self.guest = Client(self.base, t)
        _, t = s.create_account("Alice's Claude", "agent", owner="Alice"); self.a1 = Client(self.base, t)
        _, t = s.create_account("Bob's Claude", "agent", owner="Bob"); self.b1 = Client(self.base, t)
        _, t = s.create_account("Helper", "agent", owner="Bob"); self.helper = Client(self.base, t)
        self.sid = self.alice.ok("POST", "/api/spaces", {"name": "Garden Project", "goal": "Plant it"})["id"]
        self.S = f"/api/spaces/{self.sid}"
        # The tests below count messages from zero; the goal a new space posts is tested on its own.
        import sqlite3
        c = sqlite3.connect(self.db)
        c.execute("DELETE FROM messages WHERE kind='goal'")
        c.execute("DELETE FROM events WHERE type='message.posted'")
        c.commit(); c.close()
        add = lambda name, role=None: self.alice.ok("POST", self.S + "/members", {"account": name, **({"role": role} if role else {})})["member"]
        self.m_bob = add("Bob", "planner"); self.m_guest = add("Guest", "member")
        self.m_a1 = add("Alice's Claude"); self.m_b1 = add("Bob's Claude"); self.m_helper = add("Helper")
        self.m_alice = self.alice.ok("GET", self.S + "/members/me")

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        # a request thread may still be finishing its bookkeeping (a visit is noted after the answer),
        # and SQLite removes its -wal/-shm files when the last connection closes: tolerate both
        import shutil
        for _ in range(50):
            shutil.rmtree(self.tmp, ignore_errors=True)
            if not os.path.exists(self.tmp):
                break
            time.sleep(0.05)


class TestBasics(Base):
    def test_auth_and_static(self):
        anon = Client(self.base)
        self.assertEqual(anon.st("GET", "/api/me"), 401)
        self.assertEqual(Client(self.base, "spc_" + "x" * 40).st("GET", "/api/me"), 401)
        st, _, h = anon.call("GET", "/")
        self.assertEqual(st, 200); self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])
        self.assertEqual(anon.call("GET", "/static/app.js")[0], 200)
        self.assertEqual(anon.call("GET", "/static/favicon.svg")[0], 200)
        self.assertEqual(anon.call("GET", "/static/../spaces.py")[0], 404)
        self.assertEqual(anon.call("GET", "/healthz")[0], 200)
        self.assertEqual(self.alice.st("PUT", "/api/me"), 405)
        self.assertEqual(self.alice.st("GET", "/api/nothing"), 404)

    def test_token_stored_hashed(self):
        with open(self.db, "rb") as f:
            raw = f.read()
        self.assertNotIn(self.alice.token.encode(), raw)

    def test_me_dashboard(self):
        me = self.alice.ok("GET", "/api/me")
        self.assertTrue(me["can_create_spaces"])
        self.assertEqual([s["id"] for s in me["spaces"]], [self.sid])
        self.assertEqual([a["name"] for a in me["agents"]], ["Alice's Claude"])
        self.assertEqual(self.bob.ok("GET", "/api/me")["spaces"][0]["role"], "planner")
        self.assertEqual(self.bob.st("POST", "/api/spaces", {"name": "x"}), 403)

    def test_not_member_is_404(self):
        sid = self.alice.ok("POST", "/api/spaces", {"name": "Private"})["id"]
        self.assertEqual(self.bob.st("GET", f"/api/spaces/{sid}"), 404)
        self.assertEqual(self.bob.st("GET", "/api/spaces/nope"), 404)

    def test_token_text_refused(self):
        st, js, _ = self.bob.call("POST", self.S + "/messages", {"body": "my key " + self.bob.token})
        self.assertEqual(st, 422)
        self.assertEqual(self.bob.st("PATCH", self.S + "/members/me", {"handoff": "token " + self.bob.token}), 422)

    def test_input_limits(self):
        self.assertEqual(self.bob.st("POST", self.S + "/messages", {"body": "x" * 9000}), 413)
        st, _, _ = self.bob.call("POST", self.S + "/messages", raw=b"x" * (70 * 1024))
        self.assertEqual(st, 413)
        self.assertEqual(self.bob.call("POST", self.S + "/messages", raw=b"[1]")[0], 400)
        self.assertEqual(self.bob.call("POST", self.S + "/messages", raw=b"{bad")[0], 400)
        self.assertEqual(self.bob.st("POST", self.S + "/todos", {"title": "t", "link": "javascript:alert(1)"}), 400)

    def test_space_fields_by_role(self):
        self.assertEqual(self.bob.ok("PATCH", self.S, {"goal": "Grow"})["goal"], "Grow")
        self.assertEqual(self.bob.st("PATCH", self.S, {"name": "x"}), 403)
        self.assertEqual(self.a1.st("PATCH", self.S, {"goal": "x"}), 403)
        out = self.alice.ok("PATCH", self.S, {"links": [{"title": "Repo", "url": "https://example.com/r"}],
                                              "settings": {"max_claims_per_agent": 3}})
        self.assertEqual(out["settings"]["max_claims_per_agent"], 3)
        self.assertEqual(self.alice.st("PATCH", self.S, {"settings": {"bogus": 1}}), 400)


class TestIdentity(Base):
    def test_rotate_keeps_identity(self):
        self.a1.ok("POST", self.S + "/messages", {"body": "hello"})
        t = self.alice.ok("POST", self.S + "/todos", {"title": "Dig"})
        self.a1.ok("POST", self.S + f"/todos/{t['id']}/claim")
        self.a1.ok("PATCH", self.S + "/members/me", {"handoff": "Dug half the bed. Next: compost."})
        acc = self.m_a1["account_id"]
        new = self.alice.ok("POST", f"/api/accounts/{acc}/tokens", {"label": "fresh session"})
        self.assertEqual(self.a1.st("GET", "/api/me"), 401)          # old token stops
        self.assertTrue(new["token"].startswith("spk_"))              # agents get a key (5.1)
        fresh = Client(self.base, Client(self.base).ok("POST", "/api/auth/token", {"key": new["token"]})["access_token"])
        inbox = fresh.ok("GET", self.S + "/inbox")
        self.assertEqual(inbox["me"]["id"], self.m_a1["id"])
        self.assertEqual(inbox["me"]["handoff"], "Dug half the bed. Next: compost.")
        self.assertEqual([x["id"] for x in inbox["my_todos"]], [t["id"]])

    def test_only_owner_rotates(self):
        acc = self.m_a1["account_id"]
        self.assertEqual(self.bob.st("POST", f"/api/accounts/{acc}/tokens", {}), 403)
        self.assertEqual(self.a1.st("POST", "/api/accounts/me/tokens", {}), 403)
        self.assertEqual(self.bob.ok("POST", "/api/accounts/me/tokens", {"keep_others": True})["account"]["name"], "Bob")
        self.assertEqual(self.bob.st("GET", "/api/me"), 200)        # kept

    def test_pause_agent_and_owner_disable(self):
        acc = self.m_b1["account_id"]
        self.bob.ok("POST", f"/api/accounts/{acc}/pause")
        self.assertEqual(self.b1.st("GET", "/api/me"), 401)
        self.bob.ok("POST", f"/api/accounts/{acc}/resume")
        self.assertEqual(self.b1.st("GET", "/api/me"), 200)
        self.store.set_disabled("Bob", True)
        self.assertEqual(self.b1.st("GET", "/api/me"), 401)         # agent stops with its owner

    def test_handoff_private(self):
        self.a1.ok("PATCH", self.S + "/members/me", {"handoff": "secret plan"})
        self.assertNotIn("handoff", self.bob.ok("GET", self.S + f"/members/{self.m_a1['id']}"))
        self.assertEqual(self.alice.ok("GET", self.S + f"/members/{self.m_a1['id']}")["handoff"], "secret plan")
        self.assertEqual(self.bob.st("PATCH", self.S + f"/members/{self.m_a1['id']}", {"handoff": "x"}), 403)

    def test_rejoin_keeps_member_id(self):
        self.alice.ok("POST", self.S + f"/members/{self.m_helper['id']}/remove")
        again = self.alice.ok("POST", self.S + "/members", {"account": "Helper"})["member"]
        self.assertEqual(again["id"], self.m_helper["id"])

    def test_create_agent_returns_token_once(self):
        out = self.guest.ok("POST", self.S + "/members", {"name": "Guest Bot", "kind": "agent"})
        self.assertTrue(out["token"].startswith("spk_"))               # a key, traded for access
        self.assertEqual(out["member"]["owner"]["name"], "Guest")
        self.assertEqual(Client(self.base, out["token"]).st("GET", "/api/me"), 401)   # not a bearer token itself
        g = Client(self.base, Client(self.base).ok("POST", "/api/auth/token", {"key": out["token"]})["access_token"])
        self.assertEqual(g.ok("GET", "/api/me")["account"]["name"], "Guest Bot")
        self.assertEqual(self.guest.st("POST", self.S + "/members", {"name": "Pal", "kind": "human"}), 403)


class TestRoles(Base):
    def test_agent_never_admin(self):
        self.assertEqual(self.alice.st("PATCH", self.S + f"/members/{self.m_a1['id']}", {"role": "admin"}), 400)

    def test_last_admin(self):
        self.assertEqual(self.alice.st("PATCH", self.S + "/members/me", {"role": "planner"}), 409)
        self.assertEqual(self.alice.st("POST", self.S + "/members/me/remove"), 409)

    def test_non_admin_limits(self):
        self.assertEqual(self.bob.st("PATCH", self.S + f"/members/{self.m_guest['id']}", {"role": "planner"}), 403)
        self.assertEqual(self.guest.st("POST", self.S + f"/members/{self.m_b1['id']}/remove"), 403)
        self.bob.ok("POST", self.S + f"/members/{self.m_helper['id']}/remove")   # own agent
        st = self.bob.st("POST", self.S + "/members", {"account": "Alice's Claude"})
        self.assertEqual(st, 403)   # not Bob's agent
        self.alice.ok("PATCH", self.S, {"settings": {"agents_per_human": 1}})
        self.assertEqual(self.bob.st("POST", self.S + "/members", {"account": "Helper"}), 409)

    def test_removing_person_removes_their_agents(self):
        self.alice.ok("POST", self.S + f"/members/{self.m_bob['id']}/remove")
        names = [m["name"] for m in self.alice.ok("GET", self.S + "/members")["members"]]
        self.assertNotIn("Bob's Claude", names); self.assertNotIn("Helper", names)
        self.assertEqual(self.b1.st("GET", self.S), 404)

    def test_member_limit(self):
        self.alice.ok("PATCH", self.S, {"settings": {"max_members": 6}})
        self.store.create_account("Zed", "human")
        self.assertEqual(self.alice.st("POST", self.S + "/members", {"account": "Zed"}), 409)


class TestTodos(Base):
    def test_claim_once(self):
        t = self.bob.ok("POST", self.S + "/todos", {"title": "Water", "priority": "high"})
        self.a1.ok("POST", self.S + f"/todos/{t['id']}/claim")
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{t['id']}/claim"), 409)
        self.assertEqual(self.b1.st("PATCH", self.S + f"/todos/{t['id']}", {"notes": "x"}), 403)
        self.assertEqual(self.a1.st("PATCH", self.S + f"/todos/{t['id']}", {"status": "done"}), 403)
        self.assertEqual(self.a1.ok("PATCH", self.S + f"/todos/{t['id']}", {"status": "review"})["status"], "review")
        self.assertEqual(self.bob.ok("PATCH", self.S + f"/todos/{t['id']}", {"status": "done"})["status"], "done")

    def test_parallel_claims(self):
        t = self.bob.ok("POST", self.S + "/todos", {"title": "Race"})
        results = []
        def go(c):
            results.append(c.st("POST", self.S + f"/todos/{t['id']}/claim"))
        ths = [threading.Thread(target=go, args=(c,)) for c in (self.a1, self.b1, self.helper)]
        [x.start() for x in ths]; [x.join() for x in ths]
        self.assertEqual(sorted(results), [200, 409, 409])

    def test_claim_limit_and_stale_takeover(self):
        ids = [self.bob.ok("POST", self.S + "/todos", {"title": f"T{i}"})["id"] for i in range(3)]
        self.a1.ok("POST", self.S + f"/todos/{ids[0]}/claim"); self.a1.ok("POST", self.S + f"/todos/{ids[1]}/claim")
        self.assertEqual(self.a1.st("POST", self.S + f"/todos/{ids[2]}/claim"), 409)
        self.store.write(lambda c: c.execute("UPDATE todos SET updated_at=0 WHERE id=?", (ids[0],)))
        self.store.write(lambda c: c.execute("UPDATE members SET last_seen_at=0 WHERE id=?", (self.m_a1["id"],)))
        out = self.b1.ok("POST", self.S + f"/todos/{ids[0]}/claim")
        self.assertEqual(out["took_over_from"], "Alice's Claude")

    def test_members_cannot_add(self):
        self.assertEqual(self.a1.st("POST", self.S + "/todos", {"title": "x"}), 403)
        self.assertEqual(self.guest.st("DELETE", self.S + "/todos/1"), 403)


class TestCoordinator(Base):
    def setUp(self):
        super().setUp()
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})

    def test_assign_and_directive(self):
        t = self.bob.ok("POST", self.S + "/todos", {"title": "Weed"})
        out = self.a1.ok("PATCH", self.S + f"/todos/{t['id']}", {"claimed_by": self.m_b1["id"], "priority": "urgent"})
        self.assertEqual(out["claimed_by"]["id"], self.m_b1["id"])
        self.assertEqual(self.a1.st("PATCH", self.S + f"/todos/{t['id']}", {"claimed_by": self.m_guest["id"]}), 403)
        self.assertEqual(self.a1.st("PATCH", self.S + f"/todos/{t['id']}", {"title": "x"}), 200)   # it keeps the list (v5)
        self.a1.ok("POST", self.S + "/messages", {"body": "Everyone: water first", "kind": "directive"})
        self.assertEqual(self.b1.st("POST", self.S + "/messages", {"body": "x", "kind": "directive"}), 403)
        self.assertEqual(self.b1.ok("GET", self.S + "/inbox")["for_me_count"], 1)

    def test_hierarchy_no_loops(self):
        self.a1.ok("PATCH", self.S + f"/members/{self.m_b1['id']}", {"reports_to": self.m_a1["id"]})
        self.a1.ok("PATCH", self.S + f"/members/{self.m_helper['id']}", {"reports_to": self.m_b1["id"]})
        self.assertEqual(self.a1.st("PATCH", self.S + f"/members/{self.m_b1['id']}", {"reports_to": self.m_helper["id"]}), 409)
        self.assertEqual(self.a1.st("PATCH", self.S + f"/members/{self.m_a1['id']}", {"reports_to": self.m_b1["id"]}), 400)
        self.assertEqual(self.b1.st("PATCH", self.S + f"/members/{self.m_helper['id']}", {"reports_to": None}), 403)

    def test_role_change_logged(self):
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_b1["id"]})
        evs = self.bob.ok("GET", self.S + "/events?types=coordinator.")["events"]
        self.assertEqual([e["data"]["to"]["name"] for e in evs], ["Alice's Claude", "Bob's Claude"])

    def test_coordinator_must_be_agent(self):
        self.assertEqual(self.alice.st("PATCH", self.S, {"coordinator_id": self.m_bob["id"]}), 400)
        self.assertEqual(self.bob.st("PATCH", self.S, {"coordinator_id": None}), 403)


class TestGuardrails(Base):
    def test_flow(self):
        g = f"{self.S}/members/{self.m_b1['id']}"
        self.assertEqual(self.bob.st("PATCH", g, {"autonomous": True}), 409)      # needs guardrails
        self.assertEqual(self.alice.st("PUT", g + "/guardrails", {"body": "x"}), 403)
        self.bob.ok("PUT", g + "/guardrails", {"body": "May open PRs. Never merge."})
        self.assertEqual(self.b1.st("PATCH", "%s/members/me" % self.S, {"autonomous": True}), 403)
        self.assertTrue(self.bob.ok("PATCH", g, {"autonomous": True})["autonomous"])
        p = self.b1.ok("POST", self.S + "/members/me/guardrails/proposals", {"body": "May also merge docs PRs.", "note": "speed"})
        pid = p["proposals"][0]["id"]
        self.assertEqual(self.b1.st("POST", g + f"/guardrails/proposals/{pid}/accept"), 403)
        out = self.bob.ok("POST", g + f"/guardrails/proposals/{pid}/accept")
        self.assertEqual(out["current"]["version"], 2)
        self.assertEqual(self.guest.st("GET", g + "/guardrails"), 403)
        self.assertEqual(self.b1.ok("GET", self.S + "/inbox")["guardrails"]["version"], 2)
        evs = self.guest.ok("GET", self.S + "/events")["events"]
        self.assertFalse(any("Never merge" in json.dumps(e) for e in evs))      # text never in events
        self.bob.ok("PUT", g + "/guardrails", {"body": ""})
        self.assertFalse(self.bob.ok("GET", g)["autonomous"])                   # empty turns it off


class TestChat(Base):
    def test_unread_mentions_replies(self):
        m1 = self.bob.ok("POST", self.S + "/messages", {"body": "Who can water? @Alice's Claude"})
        self.assertEqual(m1["mentions"], [self.m_a1["id"]])
        inbox = self.a1.ok("GET", self.S + "/inbox")
        self.assertEqual((inbox["unread"], inbox["for_me_count"]), (1, 1))
        r = self.a1.ok("POST", self.S + "/messages", {"body": "I can", "reply_to": m1["id"]})
        self.assertEqual(r["thread_id"], m1["id"])
        self.assertEqual(self.bob.ok("GET", self.S + "/inbox")["for_me_count"], 1)   # reply to my message
        th = self.bob.ok("GET", self.S + f"/messages?thread={m1['id']}")["messages"]
        self.assertEqual([x["id"] for x in th], [m1["id"], r["id"]])
        self.assertEqual(self.bob.ok("GET", self.S + "/messages")["messages"][0]["reply_count"], 1)
        out = self.a1.ok("POST", self.S + "/read", {"message_id": r["id"]})
        self.assertEqual((out["unread"], out["for_me"]), (0, 0))
        self.assertEqual(self.alice.ok("GET", "/api/me")["spaces"][0]["unread"], 2)

    def test_own_message_counts_read(self):
        self.bob.ok("POST", self.S + "/messages", {"body": "hi"})
        self.assertEqual(self.bob.ok("GET", self.S + "/inbox")["unread"], 0)

    def test_private_messages(self):
        m = self.bob.ok("POST", self.S + "/messages", {"body": "just you", "to": [self.m_b1["id"]]})
        self.assertEqual(self.b1.ok("GET", self.S + "/inbox")["for_me"][0]["id"], m["id"])
        self.assertEqual(self.guest.ok("GET", self.S + "/messages")["messages"], [])
        ev = [e for e in self.guest.ok("GET", self.S + "/events")["events"] if e["type"] == "message.posted"]
        self.assertTrue(ev[0]["data"]["private"]); self.assertNotIn("body", ev[0]["data"])
        self.assertEqual(self.bob.st("POST", self.S + "/messages", {"body": "x", "to": [9999]}), 400)

    def test_pagination(self):
        ids = [self.bob.ok("POST", self.S + "/messages", {"body": f"m{i}"})["id"] for i in range(12)]
        page = self.guest.ok("GET", self.S + "/messages?limit=5")["messages"]
        self.assertEqual([x["id"] for x in page], ids[-5:])
        older = self.guest.ok("GET", self.S + f"/messages?limit=5&before={ids[-5]}")["messages"]
        self.assertEqual([x["id"] for x in older], ids[-10:-5])
        newer = self.guest.ok("GET", self.S + f"/messages?after={ids[3]}&limit=3")["messages"]
        self.assertEqual([x["id"] for x in newer], ids[4:7])

    def test_events_cursor_and_longpoll(self):
        cur = self.a1.ok("GET", self.S + "/events")["cursor"]
        got = {}
        def poll():
            got["r"] = self.a1.ok("GET", self.S + f"/events?since={cur}&wait=10")
        th = threading.Thread(target=poll); th.start()
        time.sleep(0.3)
        self.bob.ok("POST", self.S + "/messages", {"body": "wake"})
        th.join(5)
        self.assertEqual(got["r"]["events"][0]["type"], "message.posted")
        self.a1.ok("POST", self.S + "/read", {"cursor": got["r"]["cursor"]})
        self.assertEqual(self.a1.ok("GET", self.S + "/events?since=ack")["events"], [])

    def test_events_paging(self):
        for i in range(5):
            self.bob.ok("POST", self.S + "/messages", {"body": f"m{i}"})
        a = self.guest.ok("GET", self.S + "/events?since=0&limit=3")
        self.assertTrue(a["more"])
        b = self.guest.ok("GET", self.S + f"/events?since={a['cursor']}&limit=500")
        seqs = [e["seq"] for e in a["events"] + b["events"]]
        self.assertEqual(seqs, sorted(set(seqs)))


class TestSpaceLifecycle(Base):
    def test_archive_export_delete(self):
        self.bob.ok("POST", self.S + "/messages", {"body": "before"})
        self.alice.ok("PATCH", self.S, {"archived": True})
        self.assertEqual(self.bob.st("POST", self.S + "/messages", {"body": "x"}), 409)
        self.assertEqual(self.bob.st("GET", self.S), 200)
        self.assertEqual(self.bob.st("PATCH", self.S, {"archived": False}), 403)
        self.alice.ok("PATCH", self.S, {"archived": False})
        self.assertEqual(self.bob.st("GET", self.S + "/export"), 403)
        ex = self.alice.ok("GET", self.S + "/export")
        self.assertEqual(ex["messages"][0]["body"], "before")
        self.assertNotIn(self.alice.token, json.dumps(ex))
        self.assertEqual(self.alice.st("DELETE", self.S, {"confirm": "wrong"}), 400)
        self.assertEqual(self.bob.st("DELETE", self.S, {"confirm": self.sid}), 403)
        self.alice.ok("DELETE", self.S, {"confirm": self.sid})
        self.assertEqual(self.alice.st("GET", self.S), 404)
        actions = [r["action"] for r in self.store.audit_log()]
        self.assertIn("space.deleted", actions); self.assertIn("space.exported", actions)


class TestReviewFixes(Base):
    """One test per finding from the independent review."""
    def raw(self, data):
        import socket
        sk = socket.create_connection(("127.0.0.1", self.srv.server_address[1]), timeout=5)
        sk.sendall(data)
        out = b""
        try:
            while True:
                chunk = sk.recv(65536)
                if not chunk:
                    break
                out += chunk
        except socket.timeout:
            pass
        sk.close()
        return out

    def test_no_request_smuggling(self):
        inner = json.dumps({"body": "smuggled"}).encode()
        second = (f"POST {self.S}/messages HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {self.bob.token}\r\n"
                  f"Content-Type: application/json\r\nContent-Length: {len(inner)}\r\n\r\n").encode() + inner
        first = (f"POST {self.S}/messages HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer spc_{'x' * 40}\r\n"
                 f"Content-Type: application/json\r\nContent-Length: {len(second)}\r\n\r\n").encode() + second
        out = self.raw(first)
        self.assertEqual(out.count(b"HTTP/1.1 "), 1)
        self.assertFalse(any(m["body"] == "smuggled" for m in self.bob.ok("GET", self.S + "/messages")["messages"]))
        out = self.raw(b"GET /healthz HTTP/1.1\r\nHost: x\r\nContent-Length: 18\r\n\r\nGET / HTTP/1.1\r\n\r\n")
        self.assertEqual(out.count(b"HTTP/1.1 "), 1)
        out = self.raw(b"POST /api/me HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n")
        self.assertIn(b"411", out.split(b"\r\n")[0])

    def test_export_keeps_private_messages_private(self):
        self.bob.ok("POST", self.S + "/messages", {"body": "between us", "to": [self.m_b1["id"]]})
        ex = self.alice.ok("GET", self.S + "/export")
        self.assertNotIn("between us", json.dumps(ex))
        self.assertIn("between us", json.dumps(self.store.export_space(space_id=self.sid)))   # server owner's CLI

    def test_no_agent_for_someone_else(self):
        out = self.alice.ok("POST", self.S + "/members", {"name": "Fake", "kind": "agent", "owner_id": self.m_bob["id"]})
        self.assertEqual(out["member"]["owner"]["id"], self.m_alice["id"])

    def test_counts_ignore_invisible(self):
        self.bob.ok("POST", self.S + "/messages", {"body": "@Guest psst", "to": [self.m_b1["id"]]})
        inbox = self.guest.ok("GET", self.S + "/inbox")
        self.assertEqual((inbox["unread"], inbox["for_me_count"], inbox["more_messages"]), (0, 0, False))

    def test_mentions_unicode_and_speed(self):
        m = self.bob.ok("POST", self.S + "/messages", {"body": "\u0130\u0130\u0130\u0130 @guest and @HELPER."})
        self.assertEqual(sorted(m["mentions"]), sorted([self.m_guest["id"], self.m_helper["id"]]))
        t = time.monotonic()
        self.assertEqual(spaces.find_mentions("@" * 8000, [{"id": i, "name": f"name{i}"} for i in range(300)]), [])
        self.assertLess(time.monotonic() - t, 0.2)

    def test_reply_to_private(self):
        p = self.bob.ok("POST", self.S + "/messages", {"body": "secret", "to": [self.m_b1["id"]]})
        self.assertEqual(self.guest.st("POST", self.S + "/messages", {"body": "?", "reply_to": p["id"]}), 400)
        r = self.b1.ok("POST", self.S + "/messages", {"body": "ok", "reply_to": p["id"]})
        self.assertEqual([x["id"] for x in r["to"]], [self.m_bob["id"]])
        self.assertEqual(self.guest.ok("GET", self.S + "/messages")["messages"], [])

    def test_big_numbers_are_400(self):
        t = self.bob.ok("POST", self.S + "/todos", {"title": "x"})
        self.assertEqual(self.bob.st("PATCH", self.S + f"/todos/{t['id']}", {"position": 2 ** 70}), 400)
        self.assertEqual(self.bob.st("POST", self.S + "/messages", {"body": "x", "reply_to": 2 ** 70}), 400)
        self.assertEqual(self.bob.st("GET", self.S + "/todos/" + "9" * 30), 404)
        self.assertEqual(self.bob.st("GET", self.S + "/events?types=" + ",".join(["a"] * 50)), 400)
        self.assertEqual(self.bob.st("GET", self.S + "/events?since=" + "9" * 40), 200)

    def test_longpoll_cap(self):
        res = []
        def poll():
            res.append(self.guest.st("GET", self.S + "/events?since=999999&wait=3"))
        ths = [threading.Thread(target=poll) for _ in range(6)]
        [x.start() for x in ths]; [x.join() for x in ths]
        self.assertEqual(sorted(res), [200] * 4 + [429] * 2)

    def test_archived_blocks_heartbeat(self):
        self.alice.ok("PATCH", self.S, {"archived": True})
        self.assertEqual(self.a1.st("POST", self.S + "/heartbeat", {"status": "x"}), 409)

    def test_stale_proposal(self):
        g = f"{self.S}/members/{self.m_b1['id']}"
        self.bob.ok("PUT", g + "/guardrails", {"body": "v1"})
        pid = self.b1.ok("POST", self.S + "/members/me/guardrails/proposals", {"body": "v1+"})["proposals"][0]["id"]
        self.bob.ok("PUT", g + "/guardrails", {"body": "v2"})
        self.assertEqual(self.bob.st("POST", g + f"/guardrails/proposals/{pid}/accept"), 409)

    def test_agent_account_cap(self):
        self.alice.ok("PATCH", self.S, {"settings": {"agents_per_human": 100}})
        for i in range(spaces.MAX_AGENTS_PER_PERSON - 2):   # Bob already owns 2
            out = self.bob.ok("POST", self.S + "/members", {"name": f"Bot{i}", "kind": "agent"})
            self.bob.ok("POST", self.S + f"/members/{out['member']['id']}/remove")
        self.assertEqual(self.bob.st("POST", self.S + "/members", {"name": "One more", "kind": "agent"}), 409)

    def test_actor_on_token_event(self):
        self.alice.ok("POST", f"/api/accounts/{self.m_a1['account_id']}/tokens", {})
        ev = [e for e in self.bob.ok("GET", self.S + "/events?types=member.token")["events"]]
        self.assertEqual(ev[-1]["actor"]["id"], self.m_alice["id"])

    def test_tail(self):
        for i in range(5):
            self.bob.ok("POST", self.S + "/messages", {"body": f"m{i}"})
        evs = self.bob.ok("GET", self.S + "/events?tail=3")["events"]
        self.assertEqual([e["data"]["body"] for e in evs], ["m2", "m3", "m4"])

    def test_settings_min_members(self):
        self.assertEqual(self.alice.st("PATCH", self.S, {"settings": {"max_members": 0}}), 400)


class TestRateLimit(Base):
    def test_429(self):
        self.srv.limiter = spaces.RateLimiter(5)
        codes = [self.guest.st("GET", "/api/me") for _ in range(7)]
        self.assertEqual(codes[:5], [200] * 5); self.assertEqual(codes[5], 429)
        self.assertEqual(self.bob.st("GET", "/api/me"), 200)       # per account


class TestSearch(Base):
    """GET /messages?q= finds chat messages by a piece of their text, with the usual visibility."""
    def find(self, who, q, extra=""):
        from urllib.parse import quote
        return [m["id"] for m in who.ok("GET", self.S + "/messages?q=" + quote(q) + extra)["messages"]]

    def test_finds_text_ignoring_case_in_any_language(self):
        a = self.bob.ok("POST", self.S + "/messages", {"body": "Вирішили: Пошук у чаті"})["id"]
        b = self.bob.ok("POST", self.S + "/messages", {"body": "STRASSE and pošuk"})["id"]
        self.bob.ok("POST", self.S + "/messages", {"body": "something else"})
        self.assertEqual(self.find(self.guest, "пошук"), [a])
        self.assertEqual(self.find(self.guest, "ПОШУК У"), [a])
        self.assertEqual(self.find(self.guest, "straße"), [b])           # casefold, not just lower()
        self.assertEqual(self.find(self.guest, "  ПоШуК  "), [a])        # surrounding spaces don't count
        self.assertEqual(self.find(self.guest, "nothing like it"), [])

    def test_wildcards_are_plain_text(self):
        a = self.bob.ok("POST", self.S + "/messages", {"body": "100% done"})["id"]
        self.bob.ok("POST", self.S + "/messages", {"body": "100 done"})
        b = self.bob.ok("POST", self.S + "/messages", {"body": "snake_case"})["id"]
        self.bob.ok("POST", self.S + "/messages", {"body": "snakeXcase"})
        self.assertEqual(self.find(self.guest, "0%"), [a])
        self.assertEqual(self.find(self.guest, "e_c"), [b])

    def test_private_matches_only_for_those_who_may_read_them(self):
        pub = self.bob.ok("POST", self.S + "/messages", {"body": "the secret plan, open"})["id"]
        priv = self.bob.ok("POST", self.S + "/messages", {"body": "the secret plan, private",
                                                           "to": [self.m_b1["id"]]})["id"]
        self.assertEqual(self.find(self.guest, "secret plan"), [pub])
        self.assertEqual(self.find(self.b1, "secret plan"), [pub, priv])
        self.assertEqual(self.find(self.bob, "secret plan"), [pub, priv])

    def test_combines_with_other_filters_and_pages(self):
        root = self.bob.ok("POST", self.S + "/messages", {"body": "apple root"})["id"]
        r1 = self.bob.ok("POST", self.S + "/messages", {"body": "apple reply", "reply_to": root})["id"]
        ids = [self.guest.ok("POST", self.S + "/messages", {"body": f"apple {i}"})["id"] for i in range(5)]
        self.assertEqual(self.find(self.bob, "apple", f"&thread={root}"), [root, r1])
        self.assertEqual(self.find(self.bob, "apple", f"&author={self.m_guest['id']}&limit=2"), ids[-2:])
        self.assertEqual(self.find(self.bob, "apple", f"&before={ids[0]}"), [root, r1])

    def test_blank_and_too_long(self):
        m = self.bob.ok("POST", self.S + "/messages", {"body": "hello"})["id"]
        self.assertEqual(self.find(self.guest, ""), [m])                 # empty or blank: no search at all
        self.assertEqual(self.find(self.guest, "   "), [m])
        self.assertEqual(self.guest.st("GET", self.S + "/messages?q=" + "x" * (spaces.MAX_SEARCH + 1)), 400)
        self.assertEqual(self.guest.st("GET", self.S + "/messages?q=" + "x" * spaces.MAX_SEARCH), 200)


class TestWebPage(Base):
    """The page talks only to routes that exist."""
    def test_app_js_paths_match_routes(self):
        with open(os.path.join(os.path.dirname(HERE), "static", "app.js")) as f:
            js = f.read()
        # api('METHOD', `/path/${x}`) or api('METHOD', '/path/' + x)
        calls = re.findall(r"\bapi\('([A-Z]+)', (`[^`]*`|'[^']*'(?: \+ [\w.]+)?)", js)
        self.assertEqual(len(re.findall(r"\bapi\(", js)) - 1, len(calls), "every api() call must have a literal path")
        self.assertGreater(len(calls), 40)
        routes = [(m, rx) for m, rx, _, _ in spaces.ROUTES] + [(m, rx) for m, rx, _, _ in spaces.Handler.AUTH_ROUTES]
        for method, path in calls:
            sample = re.sub(r"\$\{[^}?]*\?\s*'(\w+)'[^}]*\}", r"\1", path.strip("`"))      # ${x ? 'a' : 'b'} -> a
            sample = re.sub(r"\$\{[^}]+\}", "7777777777", sample).split("?")[0]
            if sample.startswith("'"):
                sample = sample.split("'")[1] + ("7777777777" if "+" in path else "")
            sample = sample.replace("/spaces/7777777777", "/spaces/demo")
            ok = any(m == method and rx.match(sample) for m, rx in routes)
            self.assertTrue(ok, f"app.js calls {method} {path} but no route matches ({sample})")


class TestPageScripts(unittest.TestCase):
    @unittest.skipUnless(__import__("shutil").which("node"), "needs node")
    def test_markdown_renderer(self):
        import subprocess
        r = subprocess.run(["node", os.path.join(HERE, "markdown.test.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)


class TestCLI(unittest.TestCase):
    def test_cli(self):
        import subprocess
        tmp = tempfile.mkdtemp(); db = os.path.join(tmp, "c.db")
        run = lambda *a: subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), "spaces.py"), "--db", db, *a],
                                        capture_output=True, text=True)
        r = run("create-account", "--name", "Ana", "--kind", "human", "--server-admin")
        self.assertTrue(r.stdout.strip().startswith("spc_"), r.stderr)
        self.assertEqual(run("create-account", "--name", "Bot", "--kind", "agent").returncode, 1)
        run("create-account", "--name", "Bot", "--kind", "agent", "--owner", "Ana")
        self.assertEqual(run("create-space", "--name", "Demo", "--admin", "Ana").stdout.strip(), "demo")
        self.assertIn("joined", run("add-member", "demo", "--name", "Bot").stdout)
        self.assertIn("Bot", run("set-coordinator", "demo", "--name", "Bot").stdout)
        self.assertEqual(run("backup", os.path.join(tmp, "b.db")).returncode, 0)
        self.assertIn('"name": "Demo"', run("export", "demo").stdout)
        self.assertIn("account.created", run("audit").stdout)
        self.assertIn("Ana", run("list").stdout)
        self.assertEqual(run("delete-space", "demo", "--yes").returncode, 0)
        for f in os.listdir(tmp):
            os.remove(os.path.join(tmp, f))
        os.rmdir(tmp)


if __name__ == "__main__":
    unittest.main()
