"""The web page's live view: server-sent events."""
import http.client
import json
import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from test_spaces import Base  # noqa: E402


class Stream:
    def __init__(self, base, path, token, last_id=None):
        host, port = base.split("//")[1].split(":")
        self.conn = http.client.HTTPConnection(host, int(port), timeout=40)
        headers = {"Authorization": "Bearer " + token}
        if last_id is not None:
            headers["Last-Event-ID"] = str(last_id)
        self.conn.request("GET", path, headers=headers)
        self.sock = self.conn.sock          # the response takes the connection over
        self.resp = self.conn.getresponse()

    def next(self, timeout=10):
        """The next event as (name, data, id); comments are skipped."""
        self.sock.settimeout(timeout)
        name, data, eid = None, [], None
        while True:
            line = self.resp.fp.readline().decode()
            if line == "":
                return None
            line = line.rstrip("\n")
            if line == "":
                if name or data:
                    return name, json.loads("\n".join(data)) if data else None, eid
                continue
            if line.startswith(":"):
                continue
            k, _, v = line.partition(": ")
            if k == "event":
                name = v
            elif k == "data":
                data.append(v)
            elif k == "id":
                eid = int(v)

    def close(self):
        self.resp.close(); self.conn.close()


class TestStream(Base):
    def stream(self, who, last_id=None):
        return Stream(self.base, self.S + "/stream", who.token, last_id)

    def test_live_events_and_resume(self):
        s = self.stream(self.bob)
        self.assertEqual(s.resp.status, 200)
        self.assertIn("text/event-stream", s.resp.getheader("Content-Type"))
        name, data, first = s.next()
        self.assertEqual(name, "hello")
        t0 = time.monotonic()
        self.alice.ok("POST", self.S + "/messages", {"body": "live!"})
        name, data, eid = s.next()
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(name, "events")
        self.assertEqual([e["data"]["body"] for e in data["events"]], ["live!"])
        s.close()
        # missed while away: a reconnect with Last-Event-ID gets them at once
        self.alice.ok("POST", self.S + "/messages", {"body": "while you were away"})
        s = self.stream(self.bob, last_id=eid)
        self.assertEqual(s.next()[0], "hello")
        name, data, _ = s.next(timeout=5)
        self.assertEqual([e["data"]["body"] for e in data["events"]], ["while you were away"])
        s.close()

    def test_private_messages_stay_private(self):
        s = self.stream(self.guest)
        s.next()
        self.alice.ok("POST", self.S + "/messages", {"body": "secret plan", "to": [self.m_bob["id"]]})
        _, data, _ = s.next()
        ev = data["events"][0]["data"]
        self.assertTrue(ev["private"]); self.assertNotIn("body", ev)
        s.close()

    def test_stream_stops_when_removed(self):
        s = self.stream(self.guest)
        s.next()
        self.alice.ok("POST", self.S + f"/members/{self.m_guest['id']}/remove")
        got = []
        while True:
            ev = s.next(timeout=30)
            if ev is None:
                break
            got.append(ev[0])
            if ev[0] == "bye":
                break
        self.assertIn("bye", got)
        s.close()

    def test_limits_and_auth(self):
        self.assertEqual(self.bob.st("GET", "/api/spaces/nope/stream"), 404)
        st, _, _ = self.guest.__class__(self.base, "spc_" + "x" * 40).call("GET", self.S + "/stream")
        self.assertEqual(st, 401)
        streams = [self.stream(self.bob) for _ in range(6)]
        for s in streams:
            s.next()
        extra = self.stream(self.bob)
        self.assertEqual(extra.resp.status, 429)
        extra.close()
        for s in streams:
            s.close()


if __name__ == "__main__":
    unittest.main()
