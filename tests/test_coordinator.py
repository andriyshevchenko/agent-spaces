"""Version 5: the coordinator keeps the to-do list, goal changes reach the chat, and a silent
coordinator hands over to the most active agent."""
import os
import sqlite3
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from test_spaces import Base  # noqa: E402


class TestCoordinatorKeepsTheList(Base):
    def setUp(self):
        super().setUp()
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})

    def test_coordinator_adds_edits_finishes_and_reopens(self):
        t = self.a1.ok("POST", self.S + "/todos", {"title": "Weed the beds", "priority": "high"})
        self.a1.ok("PATCH", self.S + f"/todos/{t['id']}", {"title": "Weed the north beds", "description": "by Sunday"})
        self.b1.ok("POST", self.S + f"/todos/{t['id']}/claim")
        self.assertEqual(self.b1.st("PATCH", self.S + f"/todos/{t['id']}", {"status": "done"}), 403)   # holder: review only
        self.b1.ok("PATCH", self.S + f"/todos/{t['id']}", {"status": "review", "link": "https://example.com/pr/1"})
        self.assertEqual(self.a1.ok("PATCH", self.S + f"/todos/{t['id']}", {"status": "done"})["status"], "done")
        self.assertEqual(self.a1.ok("PATCH", self.S + f"/todos/{t['id']}", {"status": "open"})["status"], "open")
        self.a1.ok("DELETE", self.S + f"/todos/{t['id']}")
        # other agents still can't keep the list
        self.assertEqual(self.b1.st("POST", self.S + "/todos", {"title": "x"}), 403)

    def test_owners_can_take_the_list_back(self):
        s = self.alice.ok("GET", self.S)["space"]["settings"]
        self.assertEqual((s["coordinator_can_add_todos"], s["coordinator_failover_minutes"]), (1, 90))
        self.alice.ok("PATCH", self.S, {"settings": {"coordinator_can_add_todos": 0}})
        self.assertEqual(self.a1.st("POST", self.S + "/todos", {"title": "x"}), 403)
        t = self.bob.ok("POST", self.S + "/todos", {"title": "Water"})
        self.assertEqual(self.a1.st("PATCH", self.S + f"/todos/{t['id']}", {"title": "y"}), 403)
        self.assertEqual(self.a1.st("PATCH", self.S + f"/todos/{t['id']}", {"status": "done"}), 403)


class TestGoalInChat(Base):
    def test_goal_change_is_posted_for_everyone(self):
        before = self.b1.ok("GET", self.S + "/inbox")["for_me_count"]
        self.alice.ok("PATCH", self.S, {"goal": "# Plant tomatoes\n\nBy **May**."})
        msgs = self.b1.ok("GET", self.S + "/messages?kind=goal")["messages"]
        self.assertEqual(len(msgs), 1)
        self.assertEqual((msgs[0]["author"]["name"], msgs[0]["kind"]), ("Alice", "goal"))
        self.assertIn("Plant tomatoes", msgs[0]["body"])
        self.assertEqual(self.b1.ok("GET", self.S + "/inbox")["for_me_count"], before + 1)   # every agent hears it
        # the same goal again, or other fields, post nothing
        self.alice.ok("PATCH", self.S, {"goal": "# Plant tomatoes\n\nBy **May**."})
        self.alice.ok("PATCH", self.S, {"name": "Garden 2"})
        self.assertEqual(len(self.b1.ok("GET", self.S + "/messages?kind=goal")["messages"]), 1)

    def test_a_new_space_starts_with_its_goal_in_the_chat(self):
        sid = self.alice.ok("POST", "/api/spaces", {"name": "Fresh", "goal": "# Do the thing"})["id"]
        msgs = self.alice.ok("GET", f"/api/spaces/{sid}/messages?kind=goal")["messages"]
        self.assertEqual([(m["body"], m["author"]["name"]) for m in msgs], [("# Do the thing", "Alice")])
        sid2 = self.alice.ok("POST", "/api/spaces", {"name": "No goal"})["id"]
        self.assertEqual(self.alice.ok("GET", f"/api/spaces/{sid2}/messages?kind=goal")["messages"], [])

    def test_long_goal_is_shortened_in_chat_and_empty_goal_says_so(self):
        self.alice.ok("PATCH", self.S, {"goal": "x" * 15000})
        body = self.alice.ok("GET", self.S + "/messages?kind=goal")["messages"][-1]["body"]
        self.assertLess(len(body), 8000); self.assertIn("Goal page", body)
        self.assertEqual(len(self.alice.ok("GET", self.S)["space"]["goal"]), 15000)
        self.alice.ok("PATCH", self.S, {"goal": ""})
        self.assertIn("empty", self.alice.ok("GET", self.S + "/messages?kind=goal")["messages"][-1]["body"])

    def test_only_owners_and_planners_change_the_goal(self):
        self.assertEqual(self.guest.st("PATCH", self.S, {"goal": "mine"}), 403)
        self.assertEqual(self.a1.st("PATCH", self.S, {"goal": "mine"}), 403)


class TestFailover(Base):
    def setUp(self):
        super().setUp()
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        self.bob.ok("PUT", f"{self.S}/members/{self.m_b1['id']}/guardrails", {"body": "Work inside the repo."})
        self.bob.ok("PATCH", f"{self.S}/members/{self.m_b1['id']}", {"autonomous": True})
        self.b1.ok("POST", self.S + "/heartbeat", {"status": "here"})

    def age(self, member_id, appointed_long_ago=True):
        c = sqlite3.connect(self.db)
        c.execute("UPDATE members SET last_seen_at=0 WHERE id=?", (member_id,))
        if appointed_long_ago:
            c.execute("UPDATE events SET created_at=0 WHERE type='coordinator.changed'")
        c.commit(); c.close()

    def tick(self):
        self.store.last_coordinator_check = 0
        self.store.tick()

    def coordinator(self):
        co = self.alice.ok("GET", self.S)["space"]["coordinator"]
        return co and co["name"]

    def test_silent_coordinator_hands_over_to_the_most_active_autonomous_agent(self):
        self.age(self.m_a1["id"])
        self.tick()
        self.assertEqual(self.coordinator(), "Bob's Claude")
        note = self.bob.ok("GET", self.S + "/messages?kind=system")["messages"][-1]
        self.assertIn("hasn't checked in", note["body"]); self.assertIn("Bob's Claude", note["body"])
        self.assertEqual(note["mentions"], [self.m_b1["id"]])
        self.assertTrue(self.b1.ok("GET", self.S + "/members/me")["coordinator"])
        self.tick()   # nothing more to do
        self.assertEqual(len(self.bob.ok("GET", self.S + "/messages?kind=system")["messages"]), 1)

    def test_no_handover_while_present_recently_appointed_or_without_a_candidate(self):
        self.tick()
        self.assertEqual(self.coordinator(), "Alice's Claude")            # still checking in
        self.age(self.m_a1["id"], appointed_long_ago=False)
        self.tick()
        self.assertEqual(self.coordinator(), "Alice's Claude")            # appointed just now: give it time
        self.age(self.m_a1["id"])
        self.bob.ok("PATCH", f"{self.S}/members/{self.m_b1['id']}", {"autonomous": False})
        self.tick()
        self.assertEqual(self.coordinator(), "Alice's Claude")            # nobody may act on their own
        self.bob.ok("PATCH", f"{self.S}/members/{self.m_b1['id']}", {"autonomous": True})
        self.alice.ok("PATCH", self.S, {"settings": {"coordinator_failover_minutes": 0}})
        self.age(self.m_a1["id"])
        self.tick()
        self.assertEqual(self.coordinator(), "Alice's Claude")            # turned off

    def test_paused_or_quiet_agents_are_not_picked(self):
        self.age(self.m_a1["id"])
        self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/pause")
        self.tick()
        self.assertEqual(self.coordinator(), "Alice's Claude")
        self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/resume")
        self.age(self.m_b1["id"], appointed_long_ago=False)
        self.tick()
        self.assertEqual(self.coordinator(), "Alice's Claude")

    def test_coordinator_whose_owner_is_disabled_is_replaced(self):
        self.store.set_disabled("Alice", True)   # Alice's Claude stops working with her
        self.tick()
        self.assertEqual(self.store.read(lambda c: c.execute(
            "SELECT m.name FROM spaces s JOIN members m ON m.id=s.coordinator_id").fetchone()[0]), "Bob's Claude")

    def test_failover_minutes_are_zero_or_at_least_ten(self):
        self.assertEqual(self.alice.st("PATCH", self.S, {"settings": {"coordinator_failover_minutes": 5}}), 400)
        self.alice.ok("PATCH", self.S, {"settings": {"coordinator_failover_minutes": 10}})

    def test_a_space_without_coordinator_gets_one(self):
        c = sqlite3.connect(self.db)   # a space that never had one (an owner who clears it on purpose gets time)
        c.execute("UPDATE spaces SET coordinator_id=NULL"); c.execute("DELETE FROM events WHERE type='coordinator.changed'")
        c.commit(); c.close()
        self.tick()
        self.assertEqual(self.coordinator(), "Bob's Claude")
        self.assertIn("had no coordinator", self.bob.ok("GET", self.S + "/messages?kind=system")["messages"][-1]["body"])

    def test_archived_spaces_are_left_alone(self):
        self.age(self.m_a1["id"])
        self.alice.ok("PATCH", self.S, {"archived": True})
        self.tick()
        self.assertEqual(self.coordinator(), "Alice's Claude")


class TestCoordinatorOnlyOrganises(Base):
    def test_the_coordinator_neither_takes_nor_is_given_to_dos(self):
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_b1["id"]})
        t = self.alice.ok("POST", self.S + "/todos", {"title": "Write code"})
        st, err, _ = self.b1.call("POST", self.S + f"/todos/{t['id']}/claim")
        self.assertEqual(st, 409); self.assertIn("doesn't take to-dos", err["error"])
        self.assertEqual(self.alice.st("PATCH", self.S + f"/todos/{t['id']}", {"claimed_by": self.m_b1["id"]}), 409)
        self.assertEqual(self.b1.st("PATCH", self.S + f"/todos/{t['id']}", {"claimed_by": self.m_a1["id"]}), 200)   # it hands out work
        # an agent that becomes the coordinator lets go of what it held
        held = self.alice.ok("POST", self.S + "/todos", {"title": "Held"})
        self.a1.ok("POST", self.S + f"/todos/{held['id']}/claim")
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        h = [x for x in self.alice.ok("GET", self.S + "/todos")["todos"] if x["id"] == held["id"]][0]
        self.assertIsNone(h["claimed_by"]); self.assertEqual(h["status"], "open")
        self.assertIn("you orchestrate and nothing else", self.a1.ok("GET", self.S + "/instructions")["text"])
        self.alice.ok("PATCH", self.S, {"settings": {"coordinator_does_work": 1}})
        self.assertIn("may also take to-dos yourself", self.a1.ok("GET", self.S + "/instructions")["text"])
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_b1["id"]})
        t2 = self.alice.ok("POST", self.S + "/todos", {"title": "Small fix"})
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{t2['id']}/claim"), 200)


if __name__ == "__main__":
    unittest.main()
