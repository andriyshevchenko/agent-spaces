"""Search contract across recipient, channel, thread and pagination filters."""
from urllib.parse import urlencode

from test_spaces import Base


class TestChatSearch(Base):
    def post(self, client, body, **fields):
        return client.ok("POST", self.S + "/messages", {"body": body, **fields})["id"]

    def matches(self, client, query, **filters):
        url = self.S + "/messages?" + urlencode({"q": query, **filters})
        return [message["id"] for message in client.ok("GET", url)["messages"]]

    def test_recipients(self):
        public = self.post(self.a1, "Пошук у чаті")
        private = self.post(self.a1, "пошук у гілці", to=[self.m_b1["id"]])
        self.post(self.b1, "Інша тема")
        self.assertEqual(self.matches(self.b1, "ПОШУК"), [public, private])
        self.assertEqual(self.matches(self.helper, "ПОШУК"), [public])

    def test_channel_and_thread(self):
        team = self.alice.ok("POST", self.S + "/teams", {"name": "Search", "lead_id": self.m_a1["id"]})
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_b1["id"]})
        main = self.post(self.a1, "topic")
        root = self.post(self.a1, "topic", team_id=team["id"])
        reply = self.post(self.a1, "topic again", reply_to=root)
        self.post(self.a1, "unrelated", reply_to=root)
        for reader in [self.a1, self.b1, self.alice]:
            self.assertEqual(self.matches(reader, "topic", channel=team["id"], thread=root), [root, reply])
        self.assertEqual(self.matches(self.helper, "topic", channel=team["id"]), [])
        self.assertEqual(self.matches(self.helper, "topic", thread=root), [])
        self.assertEqual(self.matches(self.helper, "topic"), [main])

    def test_literal_characters_and_backward_pages(self):
        ids = [self.post(self.a1, body) for body in ["100%_first", "100%_second", "100%_third"]]
        self.post(self.a1, "100X_third")
        self.post(self.a1, "100%Xthird")
        page = self.matches(self.b1, "%_", limit=2)
        self.assertEqual(page, ids[1:])
        self.assertEqual(self.matches(self.b1, "%_", before=page[0], limit=2), ids[:1])
