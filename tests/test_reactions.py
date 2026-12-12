"""Reaction writes, message visibility, and per-reader event pagination."""
from test_spaces import Base


class TestReactions(Base):
    def message(self, **fields):
        return self.a1.ok("POST", self.S + "/messages", {"body": "Ready?", **fields})["id"]

    def react(self, client, mid, emoji):
        path = self.S + f"/messages/{mid}/reaction"
        if emoji is None:
            return client.ok("DELETE", path)
        return client.ok("PUT", path, {"emoji": emoji})

    def events(self, client, cursor, limit=50):
        return client.ok("GET", self.S + f"/events?since={cursor}&types=reaction&limit={limit}")

    def test_set_replace_remove(self):
        mid = self.message()
        cursor = self.a1.ok("GET", self.S)["cursor"]
        for emoji in ("👍", "❤️", "😂", "🎉", "👀"):
            for _ in range(2):
                self.react(self.b1, mid, emoji)
            msg, = self.a1.ok("GET", self.S + f"/messages?thread={mid}")["messages"]
            self.assertEqual(msg["reactions"], [{"member_id": self.m_b1["id"], "name": self.m_b1["name"], "emoji": emoji}])
        self.assertEqual(self.b1.st("PUT", self.S + f"/messages/{mid}/reaction", {"emoji": "?"}), 400)
        self.react(self.a1, mid, "👀")
        self.react(self.b1, mid, None)
        self.react(self.b1, mid, None)
        evs = self.events(self.a1, cursor)["events"]
        self.assertEqual([e["data"]["emoji"] for e in evs], ["👍", "❤️", "😂", "🎉", "👀", "👀", None])
        msg, = self.a1.ok("GET", self.S + f"/messages?thread={mid}")["messages"]
        self.assertEqual([r["member_id"] for r in msg["reactions"]], [self.m_a1["id"]])

    def test_private_reply_and_team_events(self):
        team = self.alice.ok("POST", self.S + "/teams", {"name": "Design", "lead_id": self.m_a1["id"]})
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_b1["id"]})
        private = self.message(to=[self.m_b1["id"]])
        reply = self.b1.ok("POST", self.S + "/messages", {"body": "Yes", "reply_to": private})["id"]
        team_msg = self.message(team_id=team["id"])
        public = self.message()
        cursor = self.a1.ok("GET", self.S)["cursor"]
        for mid in (reply, team_msg, public):
            self.react(self.a1, mid, "👀")
        self.assertEqual(len(self.events(self.b1, cursor)["events"]), 3)
        for hidden in (reply, team_msg):
            path = self.S + f"/messages/{hidden}/reaction"
            self.assertEqual(self.helper.st("PUT", path, {"emoji": "👀"}), 404)
            self.assertEqual(self.helper.st("DELETE", path), 404)
            page = self.events(self.helper, cursor, 1)
            self.assertEqual(page["events"], [])
            self.assertGreater(page["cursor"], cursor)
            cursor = page["cursor"]
        self.assertEqual([e["data"]["message_id"] for e in self.events(self.helper, cursor)["events"]], [public])
