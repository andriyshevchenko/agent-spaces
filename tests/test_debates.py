"""Debates, teams and lapsing claims (version 3)."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import spaces  # noqa: E402
from test_spaces import Base  # noqa: E402


OPTIONS = [
    {"label": "Raised beds", "todos": [{"title": "Build three raised beds", "priority": "high"}]},
    {"label": "Pots on the balcony", "todos": [{"title": "Buy ten pots"}]},
    {"label": "Wait until spring"},
]


class DebateBase(Base):
    def open_debate(self, who=None, **kw):
        body = {"title": "Where do we plant?", "question": "We have one weekend.", "options": OPTIONS,
                "auto_roles": False}
        body.update(kw)
        return (who or self.alice).ok("POST", self.S + "/debates", body)

    def D(self, d):
        return f"{self.S}/debates/{d['id'] if isinstance(d, dict) else d}"

    def later(self, seconds):
        """Move the store's clock forward and let deadlines pass."""
        base = self.store.clock()
        self.store.clock = lambda: base + seconds
        self.store.tick()


class TestDebateFlow(DebateBase):
    def test_full_debate(self):
        d = self.open_debate(roles={"summarizer": self.m_a1["id"], "contrarians": [self.m_helper["id"]]})
        self.assertEqual(d["phase"], "positions")
        self.assertEqual(d["eligible_count"], 3)          # the three agents
        self.assertEqual(d["quorum"], 2)
        self.assertEqual([o["key"] for o in d["options"]], ["A", "B", "C"])
        root = d["thread_id"]

        # Round 1 is blind: an agent sees only its own position, people see everything.
        self.a1.ok("PUT", self.D(d) + "/position", {"option": "A", "body": "Beds drain well."})
        seen_by_b1 = self.b1.ok("GET", self.D(d))
        self.assertEqual(seen_by_b1["positions"], [])
        self.assertNotIn("position_counts", seen_by_b1)
        self.assertEqual(seen_by_b1["positions_count"], 1)
        self.assertEqual(len(self.alice.ok("GET", self.D(d))["positions"]), 1)
        # ...and agents can't talk in the thread yet, so they can't copy each other there
        self.assertEqual(self.b1.st("POST", self.S + "/messages", {"body": "I think B", "reply_to": root}), 409)
        self.alice.ok("POST", self.S + "/messages", {"body": "Remember the budget.", "reply_to": root})
        # the event tells who answered, never what
        evs = self.b1.ok("GET", self.S + "/events?types=debate.position")["events"]
        self.assertEqual(len(evs), 1)
        self.assertNotIn("body", json.dumps(evs[0]["data"]))
        self.assertNotIn("Beds drain", json.dumps(evs))

        self.b1.ok("PUT", self.D(d) + "/position", {"option": "B", "body": "Pots are cheaper."})
        last = self.helper.ok("PUT", self.D(d) + "/position", {"option": "C", "body": "Too late in the year."})
        # everyone answered, so round 2 starts at once and positions are revealed
        self.assertEqual(last["phase"], "discussion")
        self.assertEqual(len(last["positions"]), 3)
        self.assertEqual(last["position_counts"], {"A": 1, "B": 1, "C": 1})
        self.assertEqual(self.helper.st("PUT", self.D(d) + "/position", {"option": "A", "body": "x"}), 409)
        thread = self.b1.ok("GET", self.S + f"/messages?thread={root}")["messages"]
        self.assertTrue(any(m["kind"] == "system" and "Positions: A 1, B 1, C 1" in m["body"] for m in thread))
        self.b1.ok("POST", self.S + "/messages", {"body": "@Helper why wait?", "reply_to": root})
        helper_view = self.helper.ok("GET", self.D(d))
        self.assertEqual(helper_view["my_roles"], ["contrarian"])
        self.assertIn("against the leading option", helper_view["next_step"])
        # the summarizer posts; others may not
        self.assertEqual(self.b1.st("POST", self.D(d) + "/summaries", {"body": "x"}), 403)
        self.a1.ok("POST", self.D(d) + "/summaries", {"body": "Split three ways; cost is the crux."})

        # Round 3: ranked vote. Only the debate's author, coordinator, planners and admins move it on.
        self.assertEqual(self.b1.st("POST", self.D(d) + "/advance", {}), 403)
        v = self.alice.ok("POST", self.D(d) + "/advance", {"reason": "enough talk"})
        self.assertEqual(v["phase"], "voting")
        self.a1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["A", "B"], "reason": "drainage"})
        self.b1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["B", "A"], "reason": "cost"})
        # ballots stay secret from agents until the vote closes; people watch the live count
        self.assertEqual([b["member"]["id"] for b in self.a1.ok("GET", self.D(d))["ballots"]], [self.m_a1["id"]])
        live = self.alice.ok("GET", self.D(d))
        self.assertTrue(live["tally"]["live"])
        self.assertEqual(len(live["voted"]), 2)
        # b1 is persuaded and switches, with a reason
        self.b1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["A", "B"], "reason": "drainage matters more"})
        self.assertEqual(len(self.alice.ok("GET", self.D(d))["vote_changes"]), 1)
        self.assertEqual(self.a1.ok("GET", self.D(d))["vote_changes"], [])
        done = self.helper.ok("PUT", self.D(d) + "/ballot", {"ranking": ["C", "A"], "reason": "still think wait"})
        self.assertEqual(done["phase"], "decided")
        self.assertEqual(done["outcome"]["key"], "A")
        self.assertEqual(len(done["ballots"]), 3)            # all public once closed
        self.assertEqual(len(done["vote_changes"]), 1)
        # the decision became a to-do
        todos = self.a1.ok("GET", self.S + "/todos")["todos"]
        self.assertTrue(any(t["title"] == "Build three raised beds" for t in todos))
        log = self.b1.ok("GET", self.S + "/decisions")["decisions"]
        self.assertEqual(log[0]["outcome"]["key"], "A")
        self.assertEqual(log[0]["summary"], "Split three ways; cost is the crux.")
        self.assertEqual([x["first_choice"] for x in log[0]["dissent"]], ["C"])
        self.assertEqual(self.a1.st("PUT", self.D(d) + "/ballot", {"ranking": ["B"], "reason": "late"}), 409)

    def test_instant_runoff(self):
        opts = [{"key": k} for k in "ABC"]
        r = spaces.Store._tally(opts, [["A", "B"], ["B", "A"], ["C", "A"]])
        self.assertEqual(r["rounds"][0]["eliminated"], "C")   # a three-way tie drops the least liked overall
        self.assertEqual(r["winner"], "A")
        r = spaces.Store._tally(opts, [["A"], ["B"]])
        self.assertIsNone(r["winner"]); self.assertEqual(r["tie"], ["A", "B"])
        r = spaces.Store._tally(opts, [["A"], ["A"], ["B"]])
        self.assertEqual(r["winner"], "A"); self.assertEqual(len(r["rounds"]), 1)
        r = spaces.Store._tally(opts, [])
        self.assertIsNone(r["winner"])
        r = spaces.Store._tally(opts, [["B", "C"], ["C", "B"], ["A", "C"], ["A", "B"], ["C", "A"]])
        self.assertEqual(r["winner"], "C")

    def test_deadlines_and_quorum(self):
        d = self.open_debate(quorum=3, positions_minutes=10, discussion_minutes=10, voting_minutes=10)
        self.later(601)
        self.assertEqual(self.a1.ok("GET", self.D(d))["phase"], "discussion")
        self.later(1202)
        self.assertEqual(self.a1.ok("GET", self.D(d))["phase"], "voting")
        self.a1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["A"], "reason": "r"})
        self.later(1803)
        out = self.a1.ok("GET", self.D(d))
        self.assertEqual(out["phase"], "no_decision")
        self.assertIn("no quorum", out["close_reason"])
        # an owner can still settle it
        self.assertEqual(self.bob.st("POST", self.D(d) + "/overrule", {"option": "B", "reason": "x"}), 403)
        o = self.alice.ok("POST", self.D(d) + "/overrule", {"option": "B", "reason": "we need something"})
        self.assertEqual(o["outcome"]["key"], "B")
        self.assertTrue(o["overruled"])
        self.assertTrue(any(t["title"] == "Buy ten pots" for t in self.a1.ok("GET", self.S + "/todos")["todos"]))

    def test_skip_rounds_and_lazy_deadline(self):
        d = self.open_debate(positions_minutes=0, discussion_minutes=0, voting_minutes=5)
        self.assertEqual(d["phase"], "voting")
        base = self.store.clock()
        self.store.clock = lambda: base + 400      # no tick: reading the debate closes the round
        self.assertEqual(self.a1.ok("GET", self.D(d))["phase"], "no_decision")

    def test_veto_reverts_and_overrule_replaces(self):
        d = self.open_debate(positions_minutes=0, discussion_minutes=0,
                             options=[{"label": "New goal", "goal": "Grow tomatoes", "todos": [{"title": "Seeds"}]},
                                      {"label": "Keep goal"}])
        for c in (self.a1, self.b1):
            c.ok("PUT", self.D(d) + "/ballot", {"ranking": ["A"], "reason": "r"})
        self.helper.ok("PUT", self.D(d) + "/ballot", {"ranking": ["B"], "reason": "r"})
        self.assertEqual(self.a1.ok("GET", self.S)["space"]["goal"], "Grow tomatoes")
        self.assertEqual(self.a1.st("POST", self.D(d) + "/veto", {"reason": "no"}), 403)
        self.assertEqual(self.alice.st("POST", self.D(d) + "/veto", {}), 400)   # a veto needs a reason
        v = self.alice.ok("POST", self.D(d) + "/veto", {"reason": "Not this season."})
        self.assertEqual(v["phase"], "vetoed")
        self.assertEqual(self.a1.ok("GET", self.S)["space"]["goal"], "Plant it")
        self.assertFalse(any(t["title"] == "Seeds" for t in self.a1.ok("GET", self.S + "/todos")["todos"]))
        self.assertTrue(all(a["reverted"] for a in v["actions"]))
        self.assertEqual(self.a1.ok("GET", self.S + "/decisions")["decisions"][0]["phase"], "vetoed")

    def test_who_may_open_and_limits(self):
        # only planners and admins may put the space goal to a vote
        st = self.a1.st("POST", self.S + "/debates", {"title": "t", "options": [{"label": "x", "goal": "g"}, "y"]})
        self.assertEqual(st, 403)
        plain = ["Raised beds", "Pots on the balcony", "Wait until spring"]   # an agent's options can't add to-dos
        d1 = self.open_debate(who=self.a1, options=plain)
        self.open_debate(who=self.a1, title="Second", options=plain)
        self.assertEqual(self.a1.call("POST", self.S + "/debates", {"title": "Third", "options": ["a", "b"]})[0], 409)
        self.alice.ok("POST", self.D(d1) + "/withdraw", {})
        self.open_debate(who=self.a1, title="Third", options=plain)
        self.alice.ok("PATCH", self.S, {"settings": {"agents_open_debates": 0}})
        self.assertEqual(self.b1.st("POST", self.S + "/debates", {"title": "t", "options": ["a", "b"]}), 403)
        # validation
        for bad in ({"title": "t", "options": ["only one"]}, {"title": "t", "options": ["a", "A"]},
                    {"title": "t", "options": ["a", "b"], "quorum": 9}, {"title": "t", "options": ["a", "b"], "voters": "cats"},
                    {"title": "t", "options": ["a", "b"], "voting_minutes": 0}, {"title": "t", "options": ["a", "b"], "x": 1}):
            self.assertEqual(self.alice.st("POST", self.S + "/debates", bad), 400, bad)

    def test_ballot_rules(self):
        d = self.open_debate(positions_minutes=0, discussion_minutes=0)
        P = self.D(d) + "/ballot"
        self.assertEqual(self.a1.st("PUT", P, {"ranking": ["Z"], "reason": "r"}), 400)
        self.assertEqual(self.a1.st("PUT", P, {"ranking": ["A", "A"], "reason": "r"}), 400)
        self.assertEqual(self.a1.st("PUT", P, {"ranking": [], "reason": "r"}), 400)
        self.assertEqual(self.a1.st("PUT", P, {"ranking": ["A"]}), 400)            # a reason is required
        self.assertEqual(self.bob.st("PUT", P, {"ranking": ["A"], "reason": "r"}), 403)   # people don't vote by default
        self.assertEqual(self.a1.st("PUT", self.D(d) + "/position", {"option": "A", "body": "x"}), 409)
        everyone = self.open_debate(voters="everyone", title="All of us")
        self.assertEqual(everyone["eligible_count"], 6)

    def test_auto_roles(self):
        d = self.alice.ok("POST", self.S + "/debates", {"title": "t", "options": ["a", "b"]})
        self.assertIsNotNone(d["roles"]["summarizer"])
        self.assertEqual(len(d["roles"]["contrarians"]), 1)
        self.assertNotEqual(d["roles"]["summarizer"]["id"], d["roles"]["contrarians"][0]["id"])
        # roles can be changed while it runs
        out = self.alice.ok("PATCH", self.D(d), {"roles": {"summarizer": self.m_b1["id"], "contrarians": []},
                                                 "extend_minutes": 30})
        self.assertEqual(out["roles"]["summarizer"]["id"], self.m_b1["id"])
        self.assertEqual(out["roles"]["contrarians"], [])

    def test_inbox_lists_what_to_do(self):
        d = self.open_debate()
        box = self.a1.ok("GET", self.S + "/inbox")
        self.assertEqual(box["debates"][0]["id"], d["id"])
        self.assertIn("post your position", box["debates"][0]["next_step"])
        self.a1.ok("PUT", self.D(d) + "/position", {"option": "B", "body": "b"})
        self.assertIsNone(self.a1.ok("GET", self.S + "/inbox")["debates"][0]["next_step"])

    def test_removed_voter_does_not_count(self):
        d = self.open_debate(positions_minutes=0, discussion_minutes=0, quorum=1)
        self.a1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["A"], "reason": "r"})
        self.alice.ok("POST", self.S + f"/members/{self.m_a1['id']}/remove", {})
        self.b1.ok("PUT", self.D(d) + "/ballot", {"ranking": ["B"], "reason": "r"})
        out = self.helper.ok("PUT", self.D(d) + "/ballot", {"ranking": ["B"], "reason": "r"})
        self.assertEqual(out["phase"], "decided")
        self.assertEqual(out["outcome"]["key"], "B")
        self.assertEqual(out["tally"]["ballots"], 2)

    def test_archived_space_freezes_debates(self):
        d = self.open_debate(positions_minutes=1)
        self.alice.ok("PATCH", self.S, {"archived": True})
        self.later(3600)
        self.assertEqual(self.alice.ok("GET", self.D(d))["phase"], "positions")
        self.assertEqual(self.a1.st("PUT", self.D(d) + "/position", {"option": "A", "body": "x"}), 409)

    def test_export_and_delete_include_debates(self):
        self.open_debate()
        self.alice.ok("POST", self.S + "/teams", {"name": "Diggers"})
        ex = self.alice.ok("GET", self.S + "/export")
        self.assertEqual(len(ex["debates"]), 1)
        self.assertEqual(len(ex["teams"]), 1)
        self.alice.ok("DELETE", self.S, {"confirm": self.sid})
        c = sqlite3.connect(self.db)
        for t in ("debates", "debate_roles", "teams"):
            self.assertEqual(c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0], 0, t)
        c.close()


class TestTeams(DebateBase):
    def test_team_channels(self):
        t = self.alice.ok("POST", self.S + "/teams", {"name": "Diggers", "lead_id": self.m_a1["id"]})
        self.assertEqual(t["lead"]["id"], self.m_a1["id"])
        self.alice.ok("PATCH", self.S + f"/members/{self.m_b1['id']}", {"team_id": t["id"]})
        self.assertEqual(self.b1.ok("GET", self.S + "/members/me")["team"]["name"], "Diggers")
        self.assertEqual(self.b1.st("PATCH", self.S + f"/members/{self.m_helper['id']}", {"team_id": t["id"]}), 403)
        self.assertEqual(self.b1.st("POST", self.S + "/teams", {"name": "X"}), 403)
        self.assertEqual(self.alice.st("POST", self.S + "/teams", {"name": "diggers"}), 409)

        msg = self.a1.ok("POST", self.S + "/messages", {"body": "team only chatter", "team_id": t["id"]})
        self.assertEqual(msg["team"]["id"], t["id"])
        self.assertEqual(self.helper.st("POST", self.S + "/messages", {"body": "hi", "team_id": t["id"]}), 403)
        # a reply from outside the team can't slip into the channel, not even by naming the main channel
        self.assertEqual(self.helper.st("POST", self.S + "/messages", {"body": "hi", "reply_to": msg["id"]}), 400)
        self.assertEqual(self.helper.st("POST", self.S + "/messages",
                                        {"body": "hi", "reply_to": msg["id"], "team_id": None}), 400)
        self.assertEqual(self.b1.st("POST", self.S + "/messages",
                                    {"body": "hi", "reply_to": msg["id"], "team_id": None}), 400)
        self.b1.ok("POST", self.S + "/messages", {"body": "team reply", "reply_to": msg["id"]})
        # Helper isn't in the team: it can't read the team's channel anywhere
        box = self.helper.ok("GET", self.S + "/inbox")
        self.assertEqual(box["new_messages"], [])
        self.assertEqual(box["unread"], 0)
        self.assertEqual(self.helper.ok("GET", self.S + f"/messages?channel={t['id']}")["messages"], [])
        self.assertEqual(self.helper.ok("GET", self.S + f"/messages?thread={msg['id']}")["messages"], [])
        self.assertEqual(self.helper.ok("GET", self.S + "/messages")["messages"], [])
        self.assertNotIn("team only chatter", json.dumps(self.helper.ok("GET", self.S)))
        self.assertNotIn("team only chatter", json.dumps(self.helper.ok("GET", self.S + "/events?tail=100")))
        self.assertIn("team only chatter", json.dumps(self.b1.ok("GET", self.S + "/events?tail=100")))
        self.assertEqual(len(self.alice.ok("GET", self.S + f"/messages?channel={t['id']}")["messages"]), 2)
        # a directive for the team is for the team only
        self.alice.ok("POST", self.S + "/messages", {"body": "dig on Saturday", "kind": "directive", "team_id": t["id"]})
        self.assertEqual(self.helper.ok("GET", self.S + "/inbox")["for_me"], [])
        self.assertEqual(len(self.b1.ok("GET", self.S + "/inbox")["for_me"]), 1)
        self.b1.ok("POST", self.S + "/read", {"message_id": 10 ** 6})
        self.alice.ok("POST", self.S + "/read", {"message_id": 10 ** 6})
        self.a1.ok("POST", self.S + "/messages", {"body": "more chatter", "team_id": t["id"]})
        self.assertEqual(self.b1.ok("GET", self.S + "/inbox")["unread"], 1)
        self.assertEqual(self.alice.ok("GET", self.S + "/inbox")["unread"], 1)     # people see every channel
        # a mention reaches you from any channel
        self.a1.ok("POST", self.S + "/messages", {"body": "@Helper can you help?", "team_id": t["id"]})
        self.assertEqual(len(self.helper.ok("GET", self.S + "/inbox")["new_messages"]), 1)
        self.assertEqual(self.helper.st("GET", self.S + "/messages?channel=x"), 400)

        # a team debate: only the team votes, and only the team (and people) see it
        d = self.open_debate(team_id=t["id"])
        self.assertEqual(d["eligible_count"], 2)
        self.assertEqual(d["team"]["name"], "Diggers")
        self.assertEqual(self.helper.st("GET", self.D(d)), 404)
        self.assertEqual(self.helper.ok("GET", self.S + "/debates")["debates"], [])
        self.assertEqual(self.b1.ok("GET", self.S + "/debates")["debates"][0]["id"], d["id"])
        self.assertNotIn("Where do we plant", json.dumps(self.helper.ok("GET", self.S + "/events?tail=100")))
        # an agent outside the team can't open a debate for it
        self.alice.ok("PATCH", self.S, {"settings": {"agents_open_debates": 1}})
        self.assertEqual(self.helper.st("POST", self.S + "/debates",
                                        {"title": "x", "options": ["a", "b"], "team_id": t["id"]}), 403)
        self.assertEqual(self.alice.st("DELETE", self.S + f"/teams/{t['id']}"), 409)
        self.alice.ok("POST", self.D(d) + "/withdraw", {})
        self.alice.ok("DELETE", self.S + f"/teams/{t['id']}")
        self.assertIsNone(self.b1.ok("GET", self.S + "/members/me")["team"])
        # the removed team's channel is closed, and its messages are marked
        self.assertEqual(self.alice.st("POST", self.S + "/messages", {"body": "x", "reply_to": msg["id"]}), 409)
        old = self.alice.ok("GET", self.S + f"/messages?channel={t['id']}")["messages"]
        self.assertTrue(old[0]["team"]["removed"])

    def test_lead_of_one_team_only(self):
        t1 = self.alice.ok("POST", self.S + "/teams", {"name": "One", "lead_id": self.m_a1["id"]})
        self.alice.ok("POST", self.S + "/teams", {"name": "Two", "lead_id": self.m_a1["id"]})
        one = next(t for t in self.alice.ok("GET", self.S + "/teams")["teams"] if t["id"] == t1["id"])
        self.assertIsNone(one["lead"])
        self.assertEqual(one["members"], [])

    def test_coordinator_arranges_teams(self):
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        t = self.a1.ok("POST", self.S + "/teams", {"name": "Scouts"})
        self.a1.ok("PATCH", self.S + f"/teams/{t['id']}", {"lead_id": self.m_helper["id"], "name": "Scouts 2"})
        teams = self.b1.ok("GET", self.S + "/teams")["teams"]
        self.assertEqual(teams[0]["name"], "Scouts 2")
        self.assertEqual([m["id"] for m in teams[0]["members"]], [self.m_helper["id"]])


class TestReviewFixes(DebateBase):
    """Agents can't hurry, steer or peek into a debate."""

    def test_agents_cannot_rush_a_decision(self):
        body = {"title": "Do my thing", "options": [{"label": "yes", "todos": [{"title": "INJECTED", "priority": "urgent"}]}, "no"],
                "quorum": 1, "positions_minutes": 0, "discussion_minutes": 0, "voting_minutes": 1}
        self.assertEqual(self.a1.st("POST", self.S + "/debates", body), 403)          # an agent can't add to-dos
        self.assertEqual(self.guest.st("POST", self.S + "/debates", body), 403)       # nor can a plain member
        body["options"] = ["yes", "no"]
        self.assertEqual(self.a1.st("POST", self.S + "/debates", body), 400)          # rounds too short
        body.update(positions_minutes=30, discussion_minutes=30, voting_minutes=30)
        self.assertEqual(self.a1.st("POST", self.S + "/debates", body), 400)          # quorum below half
        del body["quorum"]
        d = self.a1.ok("POST", self.S + "/debates", body)
        self.assertEqual(d["quorum"], 2)
        for act in ("advance",):
            self.assertEqual(self.a1.st("POST", self.D(d) + "/" + act, {}), 403)
        self.assertEqual(self.a1.st("PATCH", self.D(d), {"extend_minutes": 600}), 403)
        self.assertEqual(self.a1.st("PATCH", self.D(d), {"roles": {"summarizer": self.m_a1["id"]}}), 403)
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_helper["id"]})
        self.assertEqual(self.helper.st("POST", self.D(d) + "/advance", {}), 403)
        self.assertEqual(self.guest.st("POST", self.D(d) + "/advance", {}), 403)      # a person who is not author or planner
        self.alice.ok("POST", self.D(d) + "/advance", {})
        self.assertFalse(any(t["title"] == "INJECTED" for t in self.alice.ok("GET", self.S + "/todos")["todos"]))

    def test_debate_todos_need_todo_rights(self):
        body = {"title": "t", "options": [{"label": "a", "todos": [{"title": "Planned"}]}, "b"]}
        self.assertEqual(self.a1.st("POST", self.S + "/debates", body), 403)
        self.assertEqual(self.guest.st("POST", self.S + "/debates", body), 403)
        self.bob.ok("POST", self.S + "/debates", body)                                # a planner may
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"],
                                        "settings": {"coordinator_can_add_todos": 1}})
        self.a1.ok("POST", self.S + "/debates", dict(body, positions_minutes=30, discussion_minutes=30,
                                                     voting_minutes=30))              # so may a coordinator allowed to

    def test_moved_voter_keeps_its_debate(self):
        t = self.alice.ok("POST", self.S + "/teams", {"name": "Diggers"})
        for m in (self.m_a1, self.m_b1):
            self.alice.ok("PATCH", self.S + f"/members/{m['id']}", {"team_id": t["id"]})
        d = self.open_debate(team_id=t["id"])
        self.assertEqual(self.helper.ok("GET", self.S)["open_debates"], 0)          # not Helper's team
        self.assertEqual(self.b1.ok("GET", self.S)["open_debates"], 1)
        self.alice.ok("PATCH", self.S + f"/members/{self.m_a1['id']}", {"team_id": None})
        self.assertEqual(self.a1.ok("GET", self.D(d))["id"], d["id"])                 # still a voter, still sees it
        self.assertEqual([x["id"] for x in self.a1.ok("GET", self.S + "/debates")["debates"]], [d["id"]])
        self.a1.ok("PUT", self.D(d) + "/position", {"option": "A", "body": "beds"})
        self.assertEqual(self.helper.st("GET", self.D(d)), 404)

    def test_withdrawing_does_not_unblind(self):
        d = self.a1.ok("POST", self.S + "/debates", {"title": "t", "options": ["a", "b"], "auto_roles": False,
                                                       "positions_minutes": 30, "discussion_minutes": 30, "voting_minutes": 30})
        self.b1.ok("PUT", self.D(d) + "/position", {"option": "B", "body": "B-SECRET"})
        self.a1.ok("POST", self.D(d) + "/withdraw", {})
        seen = self.a1.ok("GET", self.D(d))
        self.assertEqual(seen["phase"], "withdrawn")
        self.assertNotIn("B-SECRET", json.dumps(seen))
        self.assertIn("B-SECRET", json.dumps(self.alice.ok("GET", self.D(d))))
        # the same for ballots: a veto during the vote keeps them secret from agents
        v = self.open_debate(positions_minutes=0, discussion_minutes=0, title="vote")
        self.b1.ok("PUT", self.D(v) + "/ballot", {"ranking": ["B"], "reason": "BALLOT-SECRET"})
        self.alice.ok("POST", self.D(v) + "/veto", {"reason": "not now"})
        self.assertNotIn("BALLOT-SECRET", json.dumps(self.a1.ok("GET", self.D(v))))
        self.assertNotIn("BALLOT-SECRET", json.dumps(self.a1.ok("GET", self.S + "/decisions")))

    def test_people_who_vote_are_blind_too(self):
        d = self.open_debate(voters="everyone", positions_minutes=30)
        self.a1.ok("PUT", self.D(d) + "/position", {"option": "A", "body": "A-SECRET"})
        self.assertNotIn("A-SECRET", json.dumps(self.bob.ok("GET", self.D(d))))

    def test_vote_rules(self):
        d = self.open_debate(positions_minutes=0, discussion_minutes=0)
        P = self.D(d) + "/ballot"
        self.assertEqual(self.a1.st("PUT", P, {"ranking": [["A"]], "reason": "r"}), 400)
        for i in range(spaces.MAX_VOTE_CHANGES + 1):
            self.a1.ok("PUT", P, {"ranking": ["A", "B"] if i % 2 == 0 else ["B", "A"], "reason": f"r{i}"})
        self.assertEqual(self.a1.st("PUT", P, {"ranking": ["B", "A"], "reason": "again"}), 409)
        self.a1.ok("PUT", P, {"ranking": ["A", "B"], "reason": "same ranking, new words"})   # not a change
        self.later(3 * 3600)
        out = self.alice.ok("GET", self.D(d))
        self.assertEqual(out["phase"], "no_decision")                 # 1 ballot, quorum 2
        self.assertIsNone(out["tally"]["winner"])
        self.assertTrue(out["tally"]["no_quorum"])


class TestLapsingClaims(DebateBase):
    def test_claim_lapses_without_check_in(self):
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Dig"})["id"]
        self.a1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/claim"), 409)
        # Alice's Claude goes quiet for two hours
        c = sqlite3.connect(self.db)
        old = time.time() - 2 * 3600
        c.execute("UPDATE members SET last_seen_at=? WHERE id=?", (old, self.m_a1["id"]))
        c.execute("UPDATE todos SET updated_at=? WHERE id=?", (old, tid))
        c.commit(); c.close()
        self.store.last_claim_sweep = 0
        self.store.tick()
        t = self.b1.ok("GET", self.S + "/todos")["todos"][0]
        self.assertIsNone(t["claimed_by"])
        self.assertEqual(t["status"], "open")
        ev = self.b1.ok("GET", self.S + "/events?types=todo.released")["events"][-1]
        self.assertTrue(ev["data"]["lapsed"])
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")

    def test_checking_in_keeps_the_claim(self):
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Dig"})["id"]
        self.a1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.store.last_claim_sweep = 0
        self.store.tick()
        self.assertIsNotNone(self.b1.ok("GET", self.S + "/todos")["todos"][0]["claimed_by"])

    def test_people_claims_do_not_lapse(self):
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Dig"})["id"]
        self.bob.ok("POST", self.S + f"/todos/{tid}/claim")
        c = sqlite3.connect(self.db)
        c.execute("UPDATE members SET last_seen_at=0 WHERE id=?", (self.m_bob["id"],))
        c.execute("UPDATE todos SET updated_at=0 WHERE id=?", (tid,))
        c.commit(); c.close()
        self.store.last_claim_sweep = 0
        self.store.tick()
        self.assertEqual(self.a1.st("POST", self.S + f"/todos/{tid}/claim"), 409)


def old_schema(version):
    """The tables as an older version made them, without the columns added since."""
    old = spaces.SCHEMA.replace("  manifest TEXT NOT NULL DEFAULT '',\n", "")                                  # 13
    for tbl in ("manifest_rules", "manifest_history", "space_tasks", "member_visits"):
        old = re.sub(r"CREATE TABLE IF NOT EXISTS " + tbl + r"\(.*?\);\n(CREATE INDEX[^\n]*\n)?", "", old, flags=re.S)
    if version == 12:
        return old
    old = old.replace("  senders TEXT NOT NULL DEFAULT '[]',\n  preview_url TEXT,\n  preview_at REAL\n",
                                "  senders TEXT NOT NULL DEFAULT '[]'\n")                                         # 12
    old = re.sub(r"CREATE TABLE IF NOT EXISTS space_env\(.*?\);\n", "", old, flags=re.S)
    if version == 11:
        return old
    old = old.replace("  deleted INTEGER NOT NULL DEFAULT 0,\n  depends_on TEXT NOT NULL DEFAULT '[]',\n"
                                "  reviewer_id INTEGER,\n  verifies INTEGER\n", "  deleted INTEGER NOT NULL DEFAULT 0\n")   # 11
    old = old.replace("  updated_at REAL NOT NULL,\n  head TEXT,\n  author_id INTEGER,\n  checks TEXT,\n  checks_at REAL,\n"
                      "  merged_at REAL,\n  senders TEXT NOT NULL DEFAULT '[]'\n", "  updated_at REAL NOT NULL\n")
    old = re.sub(r"CREATE TABLE IF NOT EXISTS todo_reviews\(.*?\);\n", "", old, flags=re.S)
    if version == 10:
        return old
    old = old.replace("  connected_at REAL NOT NULL,\n  installation_id INTEGER\n", "  connected_at REAL NOT NULL\n")   # 10
    if version == 9:
        return old
    for t in ("space_github", "todo_code", "github_app", "github_states"):   # tables made new in versions 9 and 10
        old = re.sub(r"CREATE TABLE IF NOT EXISTS " + t + r"\(.*?\);\n", "", old, flags=re.S)
    old = old.replace("  checks TEXT,\n  checks_at REAL,\n", "")                            # added in version 9
    if version == 8:
        return old
    old = old.replace("  model TEXT,\n", "")                                                       # added in version 8
    if version == 7:
        return old
    old = old.replace("  used_at REAL,\n  space_id TEXT\n", "  used_at REAL\n")        # added in version 7
    if version == 6:
        return old
    old = old.replace("  revoked_at REAL,\n  kind TEXT NOT NULL DEFAULT 'static',\n  expires_at REAL,\n"
                      "  family TEXT,\n  used_at REAL\n", "  revoked_at REAL\n")       # added in version 6
    old = "\n".join(l for l in old.splitlines() if "credentials_family" not in l)
    if version == 5:
        return old
    old = old.replace("  session_id TEXT,\n  session_until REAL,\n", "")   # added in version 5
    if version == 4:
        return old
    old = old.replace("  mode TEXT NOT NULL DEFAULT 'council',\n", "")
    for col in ("  method TEXT NOT NULL DEFAULT 'vote',\n", "  decider_id INTEGER REFERENCES members(id),\n",
                "  deciders TEXT NOT NULL DEFAULT '[]',\n", "  final_decider_id INTEGER REFERENCES members(id),\n"):
        old = old.replace(col, "")
    if version == 2:
        old = old.replace("  team_id INTEGER,\n", "").replace("  debate_id INTEGER,\n", "")
        old = "\n".join(l for l in old.splitlines() if "messages_team" not in l)
        # version 2 had no teams or debates at all
        old += "".join(f"\nDROP TABLE {t};" for t in ("debate_actions", "debate_summaries", "debate_ballot_changes",
                                                       "debate_ballots", "debate_positions", "debate_roles", "debates", "teams"))
    return old


class TestMigration(unittest.TestCase):
    def test_version_3_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v3.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(3))
        c.execute("PRAGMA user_version=3")
        c.execute("INSERT INTO spaces(id,name,created_at,updated_at) VALUES('s','S',0,0)")
        c.execute("INSERT INTO debates(space_id,title,options,quorum,minutes,phase,created_at,updated_at) "
                  "VALUES('s','t','[]',1,'{}','decided',0,0)")
        c.commit(); c.close()
        store = spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertEqual(c.execute("SELECT mode FROM spaces").fetchone()[0], "council")    # old spaces vote, as before
        self.assertEqual(c.execute("SELECT method, decider_id FROM debates").fetchone(), ("vote", None))
        c.close()
        spaces.Store(path)

    def test_version_12_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v12.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(12))
        self.assertNotIn("manifest", [r[1] for r in c.execute("PRAGMA table_info(spaces)")])
        c.execute("PRAGMA user_version=12")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertIn("manifest", [r[1] for r in c.execute("PRAGMA table_info(spaces)")])
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master")]
        for t in ("manifest_rules", "manifest_history", "space_tasks", "member_visits"):
            self.assertIn(t, names)
        c.close()
        spaces.Store(path)

    def test_version_11_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v11.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(11))
        c.execute("PRAGMA user_version=11")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertIn("preview_url", [r[1] for r in c.execute("PRAGMA table_info(todo_code)")])
        self.assertIn("space_env", [r[0] for r in c.execute("SELECT name FROM sqlite_master")])
        c.close()
        spaces.Store(path)   # and again: nothing left to do

    def test_version_10_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v10.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(10))
        c.execute("PRAGMA user_version=10")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertIn("depends_on", [r[1] for r in c.execute("PRAGMA table_info(todos)")])
        self.assertIn("merged_at", [r[1] for r in c.execute("PRAGMA table_info(todo_code)")])
        self.assertIn("todo_reviews", [r[0] for r in c.execute("SELECT name FROM sqlite_master")])
        self.assertIn("preview_url", [r[1] for r in c.execute("PRAGMA table_info(todo_code)")])
        c.close()

    def test_version_9_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v9.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(9))
        c.execute("PRAGMA user_version=9")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertIn("installation_id", [r[1] for r in c.execute("PRAGMA table_info(space_github)")])
        c.close()

    def test_version_8_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v8.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(8))
        c.execute("PRAGMA user_version=8")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertIn("checks", [r[1] for r in c.execute("PRAGMA table_info(members)")])
        c.close()

    def test_version_7_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v7.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(7))
        c.execute("PRAGMA user_version=7")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertIn("model", [r[1] for r in c.execute("PRAGMA table_info(members)")])
        c.close()

    def test_version_6_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v6.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(6))
        c.execute("PRAGMA user_version=6")
        c.execute("INSERT INTO accounts(name,kind,created_at) VALUES('Ana','human',0)")
        c.execute("INSERT INTO credentials(account_id,token_hash,created_at,kind,family) VALUES(1,'h',0,'refresh','f')")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertEqual(c.execute("SELECT kind, family, space_id FROM credentials").fetchone(), ("refresh", "f", None))
        c.close()

    def test_version_5_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v5.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(5))
        c.execute("PRAGMA user_version=5")
        c.execute("INSERT INTO accounts(name,kind,created_at) VALUES('Ana','human',0)")
        c.execute("INSERT INTO credentials(account_id,token_hash,created_at) VALUES(1,'h',0)")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertEqual(c.execute("SELECT kind, expires_at FROM credentials").fetchone(), ("static", None))   # old tokens keep working
        c.close()

    def test_version_4_database_upgrades(self):
        path = os.path.join(tempfile.mkdtemp(), "v4.db")
        c = sqlite3.connect(path)
        c.executescript(old_schema(4))
        c.execute("PRAGMA user_version=4")
        c.execute("INSERT INTO spaces(id,name,created_at,updated_at) VALUES('s','S',0,0)")
        c.commit(); c.close()
        spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        cols = [r[1] for r in c.execute("PRAGMA table_info(members)")]
        self.assertIn("session_id", cols); self.assertIn("session_until", cols)
        self.assertTrue(c.execute("SELECT 1 FROM sqlite_master WHERE name='passkeys'").fetchone())
        c.close()
        spaces.Store(path)

    def test_version_2_database_upgrades(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "old.db")
        # Build a version 2 database: the old tables, without the new columns.
        old = old_schema(2)
        c = sqlite3.connect(path)
        c.executescript(old)
        c.execute("PRAGMA user_version=2")
        c.execute("INSERT INTO spaces(id,name,settings,created_at,updated_at) VALUES('s','S','{\"claim_ttl_hours\": 24}',0,0)")
        c.commit(); c.close()
        store = spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], spaces.SCHEMA_VERSION)
        self.assertEqual(c.execute("SELECT mode FROM spaces").fetchone()[0], "council")
        self.assertIn("team_id", [r[1] for r in c.execute("PRAGMA table_info(members)")])
        self.assertIn("debate_id", [r[1] for r in c.execute("PRAGMA table_info(messages)")])
        self.assertIn("decider_id", [r[1] for r in c.execute("PRAGMA table_info(debates)")])   # made new, whole
        c.close()
        settings = store.read(lambda c: store.settings(c, "s"))
        self.assertNotIn("claim_ttl_hours", settings)
        self.assertEqual(settings["claim_ttl_minutes"], 24 * 60)   # the space's 24 hours, kept
        spaces.Store(path)   # opening again is fine

    def test_failed_upgrade_changes_nothing(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "half.db")
        old = old_schema(2)
        c = sqlite3.connect(path)
        c.executescript(old)
        c.execute("ALTER TABLE messages ADD COLUMN debate_id INTEGER")     # makes the third step fail
        c.execute("PRAGMA user_version=2")
        c.execute("INSERT INTO spaces(id,name,settings,created_at,updated_at) VALUES('s','S','{\"claim_ttl_hours\": 0}',0,0)")
        c.commit(); c.close()
        with self.assertRaises(sqlite3.OperationalError):
            spaces.Store(path)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 2)          # nothing half done
        self.assertNotIn("team_id", [r[1] for r in c.execute("PRAGMA table_info(members)")])
        c.execute("ALTER TABLE messages DROP COLUMN debate_id")
        c.commit(); c.close()
        store = spaces.Store(path)                                                  # and it upgrades later
        self.assertEqual(store.read(lambda c: store.settings(c, "s"))["claim_ttl_minutes"], 0)   # "never" stays never


if __name__ == "__main__":
    unittest.main()
