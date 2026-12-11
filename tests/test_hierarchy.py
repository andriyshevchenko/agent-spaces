"""Hierarchy mode (version 4): the chain of command decides, set when the space is made."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from test_debates import DebateBase, OPTIONS  # noqa: E402


class HierarchyBase(DebateBase):
    def setUp(self):
        super().setUp()
        self.council = self.S
        self.sid = self.alice.ok("POST", "/api/spaces", {"name": "Crew", "mode": "hierarchy"})["id"]
        self.S = f"/api/spaces/{self.sid}"
        add = lambda name, role=None: self.alice.ok("POST", self.S + "/members",
                                                    {"account": name, **({"role": role} if role else {})})["member"]
        self.m_bob = add("Bob", "planner"); self.m_guest = add("Guest", "member")
        self.m_a1 = add("Alice's Claude"); self.m_b1 = add("Bob's Claude"); self.m_helper = add("Helper")

    def ranks(self):
        """Alice's Claude coordinates; Bob's Claude leads the Diggers, with Helper in the team."""
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        t = self.alice.ok("POST", self.S + "/teams", {"name": "Diggers", "lead_id": self.m_b1["id"]})
        for m in (self.m_b1, self.m_helper):
            self.alice.ok("PATCH", self.S + f"/members/{m['id']}", {"team_id": t["id"]})
        return t

    def boss(self, client):
        b = client.ok("GET", self.S + "/members/me")["boss"]
        return b and b["name"]


class TestMode(HierarchyBase):
    def test_mode_is_chosen_when_the_space_is_made(self):
        self.assertEqual(self.alice.ok("GET", self.S)["space"]["mode"], "hierarchy")
        self.assertEqual(self.alice.ok("GET", self.council)["space"]["mode"], "council")   # the default
        self.assertEqual(self.alice.st("PATCH", self.S, {"mode": "council"}), 400)            # fixed for good
        self.assertEqual(self.alice.st("PATCH", self.council, {"mode": "hierarchy"}), 400)
        self.assertEqual(self.alice.st("POST", "/api/spaces", {"name": "X", "mode": "army"}), 400)
        self.assertEqual(self.alice.st("POST", "/api/spaces", {"name": "X", "colour": "red"}), 400)
        ev = self.alice.ok("GET", self.S + "/events?types=space.created")["events"]
        self.assertEqual(ev[0]["data"]["mode"], "hierarchy")

    def test_chain_of_command(self):
        self.ranks()
        self.assertEqual(self.boss(self.helper), "Bob's Claude")       # its team's lead
        self.assertEqual(self.boss(self.b1), "Alice's Claude")         # the coordinator
        self.assertIsNone(self.boss(self.a1))                          # the coordinator answers to people
        self.alice.ok("PATCH", self.S + f"/members/{self.m_helper['id']}", {"reports_to": self.m_a1["id"]})
        self.assertEqual(self.boss(self.helper), "Alice's Claude")     # reports_to comes first
        self.assertNotIn("boss", self.a1.ok("GET", self.council + "/members/me"))   # councils have no bosses


class TestManagers(HierarchyBase):
    def test_managers_hand_out_work_below_them(self):
        self.ranks()
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Dig the bed"})["id"]
        T = self.S + f"/todos/{tid}"
        self.assertEqual(self.helper.st("PATCH", T, {"claimed_by": self.m_b1["id"]}), 403)   # not upward
        self.assertEqual(self.b1.st("PATCH", T, {"claimed_by": self.m_a1["id"]}), 403)       # not to its boss
        self.assertEqual(self.b1.st("PATCH", T, {"claimed_by": self.m_guest["id"]}), 403)    # not to people
        self.assertEqual(self.b1.st("PATCH", T, {"priority": "high"}), 403)                  # nobody below holds it
        self.assertEqual(self.b1.ok("PATCH", T, {"claimed_by": self.m_helper["id"]})["claimed_by"]["id"],
                         self.m_helper["id"])
        self.assertEqual(self.b1.ok("PATCH", T, {"priority": "urgent"})["priority"], "urgent")
        self.assertEqual(self.b1.st("PATCH", T, {"status": "done"}), 403)                    # still not a planner
        self.assertIsNone(self.b1.ok("PATCH", T, {"claimed_by": None})["claimed_by"])
        # the same request in a council space is refused
        ctid = self.alice.ok("POST", self.council + "/todos", {"title": "x"})["id"]
        self.assertEqual(self.b1.st("PATCH", self.council + f"/todos/{ctid}", {"claimed_by": self.m_helper["id"]}), 403)

    def test_someone_elses_work_stays_put(self):
        self.ranks()
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Water"})["id"]
        self.alice.ok("PATCH", self.S, {"settings": {"coordinator_does_work": 1}})   # a1 coordinates here and works too
        self.a1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.assertEqual(self.b1.st("PATCH", self.S + f"/todos/{tid}", {"claimed_by": self.m_helper["id"]}), 403)

    def test_managers_direct_those_below_them(self):
        t = self.ranks()
        self.b1.ok("POST", self.S + "/messages", {"body": "Dig at nine", "kind": "directive", "team_id": t["id"]})
        self.assertEqual(len(self.helper.ok("GET", self.S + "/inbox")["for_me"]), 1)
        self.b1.ok("POST", self.S + "/messages", {"body": "Bring a spade", "kind": "directive", "to": [self.m_helper["id"]]})
        self.assertEqual(self.helper.st("POST", self.S + "/messages", {"body": "x", "kind": "directive", "team_id": t["id"]}), 403)
        self.assertEqual(self.b1.st("POST", self.S + "/messages", {"body": "x", "kind": "directive", "to": [self.m_a1["id"]]}), 403)
        self.assertEqual(self.b1.st("POST", self.S + "/messages", {"body": "x", "kind": "directive"}), 403)   # main channel
        self.assertEqual(self.b1.st("POST", self.council + "/messages", {"body": "x", "kind": "directive"}), 403)
        # once its own boss joins the team, the lead no longer directs the whole channel
        self.alice.ok("PATCH", self.S + f"/members/{self.m_a1['id']}", {"team_id": t["id"]})
        self.assertEqual(self.b1.st("POST", self.S + "/messages", {"body": "x", "kind": "directive", "team_id": t["id"]}), 403)
        self.b1.ok("POST", self.S + "/messages", {"body": "Bring a rake", "kind": "directive", "to": [self.m_helper["id"]]})

    def test_managers_keep_to_the_claim_limit(self):
        self.ranks()
        self.alice.ok("PATCH", self.S, {"settings": {"max_claims_per_agent": 1}})
        t1 = self.alice.ok("POST", self.S + "/todos", {"title": "one"})["id"]
        t2 = self.alice.ok("POST", self.S + "/todos", {"title": "two"})["id"]
        self.b1.ok("PATCH", self.S + f"/todos/{t1}", {"claimed_by": self.m_helper["id"]})
        self.assertEqual(self.b1.st("PATCH", self.S + f"/todos/{t2}", {"claimed_by": self.m_helper["id"]}), 409)

    def test_a_loop_gives_no_one_authority(self):
        self.ranks()
        # Bob's Claude leads the team but reports to Helper, who is in that team: a loop
        self.alice.ok("PATCH", self.S + f"/members/{self.m_b1['id']}", {"reports_to": self.m_helper["id"]})
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "x"})["id"]
        self.assertEqual(self.b1.st("PATCH", self.S + f"/todos/{tid}", {"claimed_by": self.m_helper["id"]}), 403)
        self.assertEqual(self.helper.st("PATCH", self.S + f"/todos/{tid}", {"claimed_by": self.m_b1["id"]}), 403)


class TestDeciderDebates(HierarchyBase):
    def test_the_decider_decides(self):
        self.ranks()
        d = self.open_debate(positions_minutes=30, discussion_minutes=30, voting_minutes=30)
        self.assertEqual(d["method"], "decider")
        self.assertEqual(d["decider"]["name"], "Alice's Claude")        # the coordinator, for the whole space
        self.assertEqual(d["quorum"], 0)
        self.assertEqual(d["eligible_count"], 2)                        # the two others advise
        box = self.a1.ok("GET", self.S + "/inbox")
        self.assertEqual(box["space"]["mode"], "hierarchy")
        self.assertEqual([x["id"] for x in box["debates"]], [d["id"]])  # the decider finds its debate
        self.assertEqual(len(box["for_me"]), 1)                         # and is mentioned in it
        self.assertFalse(self.a1.ok("GET", self.D(d))["i_can_vote"])
        self.assertEqual(self.a1.st("PUT", self.D(d) + "/position", {"option": "A", "body": "x"}), 403)
        self.b1.ok("PUT", self.D(d) + "/position", {"option": "A", "body": "B1-POSITION"})
        self.assertIn("B1-POSITION", json.dumps(self.a1.ok("GET", self.D(d))))          # the decider reads as they come
        self.assertNotIn("B1-POSITION", json.dumps(self.helper.ok("GET", self.D(d))))   # advisers stay blind
        self.assertEqual(self.a1.st("POST", self.D(d) + "/decide", {"option": "A", "reason": "r"}), 409)   # too early
        self.helper.ok("PUT", self.D(d) + "/position", {"option": "B", "body": "pots"})
        self.alice.ok("POST", self.D(d) + "/advance", {})
        v = self.helper.ok("PUT", self.D(d) + "/ballot", {"ranking": ["B", "A"], "reason": "HELPER-ADVICE"})
        self.assertIn("advise", self.b1.ok("GET", self.D(d))["next_step"])
        self.b1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["A"], "reason": "beds"})
        self.assertEqual(self.b1.ok("GET", self.D(d))["phase"], "voting")       # all advice in; still the decider's call
        self.assertNotIn("HELPER-ADVICE", json.dumps(self.b1.ok("GET", self.D(d))))
        seen = self.a1.ok("GET", self.D(d))
        self.assertIn("HELPER-ADVICE", json.dumps(seen))
        self.assertTrue(seen["i_can_decide"])
        self.assertIn("decide", seen["next_step"])
        self.assertEqual(self.helper.st("POST", self.D(d) + "/decide", {"option": "B", "reason": "r"}), 403)
        self.assertEqual(self.alice.st("POST", self.D(d) + "/advance", {}), 409)    # no vote to close
        self.assertEqual(self.a1.st("POST", self.D(d) + "/decide", {"option": "B"}), 400)   # a reason is needed
        out = self.a1.ok("POST", self.D(d) + "/decide", {"option": "B", "reason": "Cheaper this year."})
        self.assertEqual((out["phase"], out["outcome"]["key"]), ("decided", "B"))
        self.assertEqual(out["tally"]["decided_by"]["name"], "Alice's Claude")
        self.assertEqual(out["tally"]["advice"]["ballots"], 2)
        self.assertTrue(any(t["title"] == "Buy ten pots" for t in self.alice.ok("GET", self.S + "/todos")["todos"]))
        self.assertIn("HELPER-ADVICE", json.dumps(self.b1.ok("GET", self.D(d))))     # revealed once decided
        log = self.b1.ok("GET", self.S + "/decisions")["decisions"][0]
        self.assertEqual([x["member"]["name"] for x in log["dissent"]], ["Bob's Claude"])
        self.assertEqual(self.a1.st("POST", self.D(d) + "/decide", {"option": "A", "reason": "r"}), 409)
        self.alice.ok("POST", self.D(d) + "/overrule", {"option": "A", "reason": "owner's call"})   # owners still outrank

    def test_a_team_debate_goes_to_its_lead(self):
        t = self.ranks()
        d = self.open_debate(team_id=t["id"], positions_minutes=0, discussion_minutes=0)
        self.assertEqual(d["decider"]["name"], "Bob's Claude")
        self.assertEqual(d["eligible_count"], 1)
        self.b1.ok("POST", self.D(d) + "/decide", {"option": "C", "reason": "wait"})

    def test_the_decider_follows_the_chain(self):
        self.ranks()
        d = self.open_debate(positions_minutes=0, discussion_minutes=0)
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_helper["id"]})
        now = self.alice.ok("GET", self.D(d))
        self.assertEqual(now["decider"]["name"], "Helper")              # the new coordinator decides
        self.assertEqual(now["eligible_count"], 1)                      # and no longer advises
        self.assertEqual(self.a1.st("POST", self.D(d) + "/decide", {"option": "A", "reason": "r"}), 403)
        # a planner can name the decider, and hand it back to the chain of command
        self.assertEqual(self.a1.st("PATCH", self.D(d), {"decider_id": self.m_a1["id"]}), 403)
        self.assertEqual(self.alice.ok("PATCH", self.D(d), {"decider_id": self.m_b1["id"]})["decider"]["name"], "Bob's Claude")
        self.alice.ok("POST", self.S + f"/members/{self.m_b1['id']}/remove")
        self.assertIsNone(self.alice.ok("GET", self.D(d))["decider"])     # gone: the people decide
        self.assertEqual(self.alice.ok("PATCH", self.D(d), {"decider_id": None})["decider"]["name"], "Helper")
        self.helper.ok("POST", self.D(d) + "/decide", {"option": "A", "reason": "r"})

    def test_a_closed_debate_keeps_its_record(self):
        self.ranks()
        d = self.open_debate(positions_minutes=0, discussion_minutes=0)
        self.b1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["B"], "reason": "pots"})
        self.a1.ok("POST", self.D(d) + "/decide", {"option": "A", "reason": "beds"})
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_b1["id"]})   # the chain changes afterwards
        out = self.alice.ok("GET", self.D(d))
        self.assertEqual(out["decider"]["name"], "Alice's Claude")
        self.assertEqual(out["eligible_count"], 2)
        log = self.alice.ok("GET", self.S + "/decisions")["decisions"][0]
        self.assertEqual([x["member"]["name"] for x in log["dissent"]], ["Bob's Claude"])

    def test_a_decider_never_goes_back_to_advising(self):
        self.ranks()
        d = self.open_debate(positions_minutes=30, discussion_minutes=30, voting_minutes=30)
        self.b1.ok("PUT", self.D(d) + "/position", {"option": "A", "body": "B1-POSITION"})
        self.assertEqual(self.alice.ok("GET", self.D(d))["phase"], "positions")
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_helper["id"]})
        # Helper decides now; Bob's Claude was the only adviser left and had posted, so the round ends
        self.assertEqual(self.alice.ok("GET", self.D(d))["phase"], "discussion")
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        back = self.helper.ok("GET", self.D(d))
        self.assertFalse(back["i_can_vote"])                             # it saw everything as decider
        self.assertEqual(back["eligible_count"], 1)

    def test_a_new_decider_drops_its_role(self):
        self.ranks()
        d = self.open_debate(positions_minutes=30, roles={"summarizer": self.m_helper["id"]})
        self.assertEqual(d["roles"]["summarizer"]["id"], self.m_helper["id"])
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_helper["id"]})
        out = self.alice.ok("GET", self.D(d))
        self.assertEqual(out["decider"]["name"], "Helper")
        self.assertIsNone(out["roles"]["summarizer"])

    def test_the_decider_is_not_the_summarizer(self):
        self.ranks()
        self.assertEqual(self.alice.st("POST", self.S + "/debates", {"title": "t", "options": ["a", "b"],
                                                                     "roles": {"summarizer": self.m_a1["id"]}}), 400)
        d = self.alice.ok("POST", self.S + "/debates", {"title": "t", "options": ["a", "b"]})
        self.assertNotEqual((d["roles"]["summarizer"] or {}).get("id"), self.m_a1["id"])
        self.assertEqual(self.alice.st("PATCH", self.D(d), {"roles": {"summarizer": self.m_a1["id"]}}), 400)

    def test_time_runs_out(self):
        self.ranks()
        d = self.open_debate(positions_minutes=0, discussion_minutes=0, voting_minutes=10)
        self.later(11 * 60)
        out = self.alice.ok("GET", self.D(d))
        self.assertEqual(out["phase"], "no_decision")
        self.assertIn("time ran out before Alice's Claude decided", out["close_reason"])

    def test_who_decides(self):
        self.assertEqual(self.alice.st("POST", self.S + "/debates", {"title": "t", "options": ["a", "b"], "quorum": 2}), 400)
        self.assertEqual(self.alice.st("POST", self.council + "/debates",
                                       {"title": "t", "options": ["a", "b"], "decider_id": self.m_alice["id"]}), 400)
        # no coordinator and no team: the people decide
        d = self.open_debate(positions_minutes=0, discussion_minutes=0)
        self.assertIsNone(d["decider"])
        self.assertFalse(self.a1.ok("GET", self.D(d))["i_can_decide"])
        self.assertEqual(self.guest.st("POST", self.D(d) + "/decide", {"option": "A", "reason": "r"}), 403)
        self.bob.ok("POST", self.D(d) + "/decide", {"option": "A", "reason": "planner's call"})
        # a planner may name the decider; an agent may not
        named = self.open_debate(decider_id=self.m_helper["id"], title="Named")
        self.assertEqual(named["decider"]["name"], "Helper")
        self.alice.ok("POST", self.D(named) + "/withdraw", {})
        body = {"title": "Mine", "options": ["a", "b"], "decider_id": self.m_a1["id"],
                "positions_minutes": 30, "discussion_minutes": 30, "voting_minutes": 30}
        self.assertEqual(self.a1.st("POST", self.S + "/debates", body), 403)
        self.assertEqual(self.alice.st("POST", self.S + "/debates", dict(body, decider_id=10 ** 6)), 400)
        self.assertEqual(self.alice.st("POST", self.S + f"/debates/{d['id']}/decide", {"option": "Z", "reason": "r"}), 409)

    def test_council_debates_still_vote(self):
        self.S = self.council
        d = self.open_debate(positions_minutes=0, discussion_minutes=0)
        self.assertEqual(d["method"], "vote")
        self.assertEqual(self.alice.st("POST", self.D(d) + "/decide", {"option": "A", "reason": "r"}), 409)


if __name__ == "__main__":
    unittest.main()
