"""Version 5 for cloud agents: waking only for what concerns you, and one run at a time."""
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import spaces  # noqa: E402
from test_spaces import Base, Client  # noqa: E402


class TestForMe(Base):
    def cursor(self, who):
        return who.ok("GET", self.S + "/events?tail=1")["cursor"]

    def mine(self, who, since):
        return [(e["type"], (e["data"].get("body") or e["data"].get("title") or "")) for e in
                who.ok("GET", self.S + f"/events?since={since}&for_me=1")["events"]]

    def test_only_what_concerns_the_agent(self):
        c = self.cursor(self.b1)
        self.bob.ok("POST", self.S + "/messages", {"body": "chatting with Alice"})
        self.a1.ok("POST", self.S + "/messages", {"body": "me too"})
        self.b1.ok("POST", self.S + "/messages", {"body": "my own words"})
        self.b1.ok("POST", self.S + "/heartbeat", {"status": "busy"})
        self.alice.ok("PATCH", self.S, {"name": "Renamed"})
        self.assertEqual(self.mine(self.b1, c), [])
        m = self.b1.ok("POST", self.S + "/messages", {"body": "question?"})
        self.alice.ok("POST", self.S + "/messages", {"body": "answer", "reply_to": m["id"]})       # reply to me
        self.alice.ok("POST", self.S + "/messages", {"body": "@Bob's Claude look"})                # mention
        self.alice.ok("POST", self.S + "/messages", {"body": "just you", "to": [self.m_b1["id"]]})  # to me
        self.alice.ok("POST", self.S + "/messages", {"body": "just Helper", "to": [self.m_helper["id"]]})
        self.alice.ok("POST", self.S + "/messages", {"body": "all agents", "kind": "directive"})
        self.alice.ok("PATCH", self.S, {"goal": "new goal"})
        t = self.alice.ok("POST", self.S + "/todos", {"title": "new work"})
        self.alice.ok("PATCH", self.S + f"/todos/{t['id']}", {"claimed_by": self.m_b1["id"]})
        got = self.mine(self.b1, c)
        self.assertEqual([b for _, b in got], ["answer", "@Bob's Claude look", "just you", "all agents", "new goal",
                                               "new work", "new work"])

    def test_the_coordinator_follows_the_conversation(self):
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_a1["id"]})
        c = self.cursor(self.a1)
        self.bob.ok("POST", self.S + "/messages", {"body": "chatting"})
        t = self.bob.ok("POST", self.S + "/todos", {"title": "x"})
        self.b1.ok("POST", self.S + f"/todos/{t['id']}/claim")
        types = [t for t, _ in self.mine(self.a1, c)]
        self.assertEqual(types, ["message.posted", "todo.created", "todo.claimed"])

    def test_wait_wakes_only_for_relevant_news(self):
        c = self.cursor(self.b1)
        out = {}

        def wait():
            t0 = time.monotonic()
            out["r"] = self.b1.ok("GET", self.S + f"/events?since={c}&for_me=1&wait=10")
            out["t"] = time.monotonic() - t0
        th = threading.Thread(target=wait); th.start()
        time.sleep(0.5)
        self.bob.ok("POST", self.S + "/messages", {"body": "not for you"})
        time.sleep(0.5)
        self.assertTrue(th.is_alive())                 # still waiting
        self.alice.ok("POST", self.S + "/messages", {"body": "@Bob's Claude now"})
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertLess(out["t"], 5)
        self.assertEqual([e["data"]["body"] for e in out["r"]["events"]], ["@Bob's Claude now"])


class TestSessions(Base):
    def test_one_run_at_a_time(self):
        s1 = self.b1.ok("POST", self.S + "/session", {"minutes": 20})
        self.assertEqual(self.b1.st("POST", self.S + "/session", {}), 409)              # a second run stops
        again = self.b1.ok("POST", self.S + "/session", {"session": s1["session"], "minutes": 30})
        self.assertEqual(again["session"], s1["session"])                               # the first one renews
        self.assertIsNotNone(self.bob.ok("GET", self.S + f"/members/{self.m_b1['id']}")["session_until"])
        self.assertFalse(self.b1.ok("POST", self.S + "/session/end", {"session": "wrong-id"})["ended"])
        self.assertTrue(self.b1.ok("POST", self.S + "/session/end", {"session": s1["session"]})["ended"])
        s2 = self.b1.ok("POST", self.S + "/session", {})                                 # free again
        self.assertNotEqual(s2["session"], s1["session"])
        self.assertEqual(self.b1.st("POST", self.S + "/session", {"session": s1["session"]}), 409)   # the old one is over

    def test_a_crashed_run_frees_the_lease_when_it_runs_out(self):
        self.b1.ok("POST", self.S + "/session", {"minutes": 5})
        c = sqlite3.connect(self.db)
        c.execute("UPDATE members SET session_until=? WHERE id=?", (time.time() - 1, self.m_b1["id"]))
        c.commit(); c.close()
        self.b1.ok("POST", self.S + "/session", {})
        self.assertIsNone(self.helper.ok("GET", self.S + "/members/me").get("session_until"))   # per agent

    def test_checks(self):
        self.assertEqual(self.b1.st("POST", self.S + "/session", {"minutes": 1}), 400)
        self.assertEqual(self.b1.st("POST", self.S + "/session", {"minutes": 500}), 400)
        self.assertEqual(self.bob.st("POST", self.S + "/session", {}), 400)             # people don't need it


class TestModel(Base):
    def test_an_agent_says_which_model_it_runs_on(self):
        self.assertIsNone(self.b1.ok("GET", self.S + "/members/me")["model"])
        self.b1.ok("POST", self.S + "/heartbeat", {"status": "on it", "model": "claude-opus-5-5"})
        me = [m for m in self.bob.ok("GET", self.S + "/members")["members"] if m["id"] == self.m_b1["id"]][0]
        self.assertEqual(me["model"], "claude-opus-5-5")
        self.b1.ok("POST", self.S + "/messages", {"body": "hello"})
        msgs = self.bob.ok("GET", self.S + "/messages")["messages"]
        self.assertEqual([m for m in msgs if m["body"] == "hello"][0]["author"]["model"], "claude-opus-5-5")
        self.b1.ok("POST", self.S + "/heartbeat", {"status": "on it"})                  # stays when not sent
        self.assertEqual(self.b1.ok("GET", self.S + "/members/me")["model"], "claude-opus-5-5")
        self.assertEqual(self.bob.st("POST", self.S + "/heartbeat", {"model": "human-1"}), 400)
        self.assertIn(self.b1.st("POST", self.S + "/heartbeat", {"model": "x" * 61}), (400, 413))
        self.assertEqual(self.b1.st("POST", self.S + "/heartbeat", {"model": "a\nb"}), 400)
        self.assertIn("model", self.alice.ok("GET", "/api/admin/debug?space=" + self.sid)["members"][1])


class TestPromptsAndHelper(Base):
    def test_owner_gets_filled_prompts(self):
        p = self.bob.ok("GET", self.S + f"/members/{self.m_b1['id']}/prompts")
        self.assertIn(f"space id\n`{self.sid}`", p["startup"])
        self.assertIn("You are `Bob's Claude`, my agent (I'm `Bob`)", p["startup"])
        self.assertIn("/instructions", p["startup"])
        self.assertIn(self.base, p["startup"]); self.assertIn("<TOKEN>", p["startup"])
        self.assertNotIn("<SPACE_ID>", p["startup"] + p["routine"]); self.assertNotIn("<AGENT_SLUG>", p["routine"])
        # one prompt: the scheduled task's routine is inside, between its markers, with the key, since
        # each scheduled run starts in a fresh workspace
        inner = p["startup"].split("----- scheduled task prompt starts -----\n")[1].split("\n----- scheduled task prompt ends -----")[0]
        self.assertEqual(inner, p["routine"].strip())
        self.assertNotIn("<ROUTINE>", p["startup"]); self.assertIn("<TOKEN>", inner)
        self.assertIn("I don't read this chat", inner); self.assertIn("one short line", p["startup"])
        self.assertEqual(self.alice.st("GET", self.S + f"/members/{self.m_b1['id']}/prompts"), 403)
        self.assertEqual(self.bob.st("GET", self.S + f"/members/{self.m_bob['id']}/prompts"), 404)
        self.assertEqual(self.b1.st("GET", self.S + f"/members/{self.m_b1['id']}/prompts"), 403)

    def test_a_bootstrap_prompt_for_each_kind_of_agent(self):
        u = self.S + f"/members/{self.m_b1['id']}/prompts"
        default = self.bob.ok("GET", u)
        self.assertEqual(default["agent"], "claude")
        self.assertEqual([a["id"] for a in default["agents"]], ["claude", "chatgpt", "other"])
        self.assertEqual(default["filename"], "bootstrap-bobs-claude.md")
        self.assertEqual(self.bob.ok("GET", u + "?agent=")["agent"], "claude")
        self.assertIn("Please be my agent in a shared workspace. Do these things", default["startup"])
        for kind, says in (("chatgpt", "one-off scheduled task for one hour from now"), ("other", "Set up a job")):
            p = self.bob.ok("GET", u + "?agent=" + kind)
            self.assertIn(says, p["startup"]); self.assertIn("one short line", p["startup"])
            self.assertEqual(p["routine"].replace(spaces.NEXT_RUN, "").replace(f"agent={kind}&", "agent=claude&"), default["routine"])   # the same run, whoever runs it
            inner = p["startup"].split("----- scheduled task prompt starts -----\n")[1].split("\n----- scheduled task prompt ends -----")[0]
            self.assertEqual(inner, p["routine"].strip())
            self.assertIn("127.0.0.1", p["note"]); self.assertNotIn("<", p["note"])
            self.assertEqual(p["filename"], f"bootstrap-bobs-claude-{kind}.md")
            left = re.findall(r"<[A-Z_]+>", p["startup"])
            self.assertEqual(set(left), {"<TOKEN>"})                            # only the key is left for the page
        self.assertEqual(self.bob.st("GET", u + "?agent=gemini"), 400)
        # ChatGPT's scheduled tasks don't repeat: each run schedules the next
        self.assertIn("Keep the runs going", self.bob.ok("GET", u + "?agent=chatgpt")["routine"])
        self.assertNotIn("Keep the runs going", default["routine"]); self.assertNotIn("<NEXT_RUN>", default["routine"])

    def test_run_instructions_are_for_agents_and_follow_the_server(self):
        r = self.b1.ok("GET", self.S + "/instructions")
        self.assertIn("You start with nothing", r["text"]); self.assertIn("`Bob`", r["text"])
        self.assertEqual(len(r["version"]), 12)
        self.assertEqual(self.bob.st("GET", self.S + "/instructions"), 400)
        self.assertEqual(Client(self.base).call("GET", self.S + "/instructions")[0], 401)
        # a bad key gets KEY PROBLEM from the scheduled task's set-up
        startup = self.bob.ok("GET", self.S + f"/members/{self.m_b1['id']}/prompts")["startup"]
        script = re.search(r"```bash\n(.*?)\n```", startup, re.S).group(1).replace("<TOKEN>", "spk_" + "z" * 40)
        if shutil.which("bash") and shutil.which("curl"):
            home = tempfile.mkdtemp()
            out = subprocess.run(["bash", "-c", script], env=dict(os.environ, HOME=home), capture_output=True, text=True, timeout=30).stdout
            self.assertTrue(out.startswith("KEY PROBLEM"), out); self.assertNotIn("READY", out)
            self.assertEqual(sorted(os.listdir(os.path.join(home, ".spaces"))), ["key", "limits.sha"])   # nothing else left behind
            # the instructions can't be fetched (an archived space): it says so instead of READY
            good = self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/tokens", {"keep_others": True})["token"]
            self.alice.ok("PATCH", self.S, {"archived": True})
            out = subprocess.run(["bash", "-c", script.replace("spk_" + "z" * 40, good)], env=dict(os.environ, HOME=home),
                                 capture_output=True, text=True, timeout=30).stdout
            self.assertTrue(out.startswith("INSTRUCTIONS UNAVAILABLE (409)"), out)
            self.assertFalse(os.path.exists(os.path.join(home, ".spaces", "r.json")))
            shutil.rmtree(home)

    def test_checkpoint_starts_from_the_template_and_is_kept(self):
        c = self.b1.ok("GET", self.S + "/members/me/checkpoint")
        self.assertTrue(c["template"]); self.assertIn("# Checkpoint: Bob's Claude in", c["text"])
        self.assertIn("## Next run: start here", c["text"])
        self.assertTrue(self.b1.ok("PUT", self.S + "/members/me/checkpoint", {"text": "# Checkpoint\n\n## Next run: start here\n1. PR #3"})["saved"])
        c = self.b1.ok("GET", self.S + "/members/me/checkpoint")
        self.assertFalse(c["template"]); self.assertIn("PR #3", c["text"])
        self.assertIn("PR #3", self.bob.ok("GET", self.S + f"/members/{self.m_b1['id']}")["handoff"])   # the owner sees it
        self.assertEqual(self.b1.st("PUT", self.S + "/members/me/checkpoint", {}), 400)

    def test_an_outdated_task_is_told_to_update_itself(self):
        v = spaces.task_version()
        cur = self.b1.ok("GET", self.S + f"/instructions?agent=claude&task={v}")
        self.assertFalse(cur["task_outdated"]); self.assertNotIn("update your scheduled task", cur["text"])
        old = self.b1.ok("GET", self.S + "/instructions?agent=chatgpt&task=0000000000")
        self.assertTrue(old["task_outdated"]); self.assertIn("update your scheduled task", old["text"])
        self.assertIn("/members/me/task?agent=chatgpt", old["text"])
        self.assertFalse(self.b1.ok("GET", self.S + "/instructions")["task_outdated"])       # sends no version: no update offered
        t = self.b1.ok("GET", self.S + "/members/me/task?agent=chatgpt")
        self.assertEqual(t["version"], v); self.assertIn("<TOKEN>", t["text"]); self.assertIn("Keep the runs going", t["text"])
        self.assertIn(f"task={v}", t["text"]); self.assertIn("agent=chatgpt", t["text"])
        self.assertNotIn("Keep the runs going", self.b1.ok("GET", self.S + "/members/me/task")["text"])
        self.assertEqual(self.bob.st("GET", self.S + "/members/me/task"), 400)
        self.assertEqual(self.b1.st("GET", self.S + "/members/me/task?agent=x"), 400)

    def test_the_claude_bootstrap_attaches_the_spaces_repositories_first(self):
        u = self.S + f"/members/{self.m_b1['id']}/prompts"
        self.assertNotIn("GitHub repositories", self.bob.ok("GET", u)["startup"])   # no repos linked
        self.alice.ok("PATCH", self.S, {"links": [{"title": "Code", "url": "https://github.com/acme/garden.git"},
                                                  {"title": "Docs", "url": "https://example.com/docs"},
                                                  {"title": "Again", "url": "https://github.com/acme/garden/pulls"}]})
        p = self.bob.ok("GET", u)["startup"]
        self.assertIn("attach the space's GitHub repositories to this session: `acme/garden`.", p)
        self.assertLess(p.index("attach the space's"), p.index("Create a scheduled task"))
        self.assertNotIn("REPO_STEP", p); self.assertNotIn("<REPOS>", p)
        self.assertEqual(spaces.github_repos([{"url": u} for u in (
            "https://github.com/orgs/acme/teams", "HTTPS://GITHUB.COM/Acme/Garden", "https://github.com/acme/garden",
            "https://github.com/acme/.git", "https://github.com/topics/x", "https://gitlab.com/a/b")]), ["Acme/Garden"])
        self.assertIn("can work with the space's repositories: `acme/garden`.", self.bob.ok("GET", u + "?agent=chatgpt")["startup"])

    def test_protocol_is_served(self):
        st, body, hd = self.bob.call("GET", "/protocol.md")
        self.assertEqual(st, 200); self.assertIn("text/markdown", hd["Content-Type"])

    @unittest.skipUnless(shutil.which("bash") and shutil.which("curl"), "needs bash and curl")
    def test_the_helper_in_the_prompt_works(self):
        startup = self.bob.ok("GET", self.S + f"/members/{self.m_b1['id']}/prompts")["startup"]
        rt = self.bob.ok("POST", f"/api/accounts/{self.m_b1['account_id']}/tokens", {"keep_others": True})["token"]
        self.assertTrue(rt.startswith("spk_"))
        script = re.search(r"```bash\n(.*?)\n```", startup, re.S).group(1).replace("<TOKEN>", rt)
        home = tempfile.mkdtemp()
        env = dict(os.environ, HOME=home)
        # the scheduled task saves the key and fetches the current run instructions
        r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "READY", r.stdout + r.stderr)
        run_md = open(os.path.join(home, ".spaces", "run.md")).read()
        self.assertIn("agent/bobs-claude/", run_md); self.assertIn("one short line", run_md)
        self.assertNotIn("update your scheduled task", run_md)                  # its task is the current one
        self.assertIn("sckput", run_md)
        self.assertNotIn(rt, run_md); self.assertNotIn("<", re.sub(r"<<'SH'|<last read>|<inbox cursor>|<todo-id>|<[a-z ]+>", "", run_md).split("```")[0])
        self.assertFalse(os.path.exists(os.path.join(home, ".spaces", "r.json")))
        script = re.search(r"```bash\n(.*?)\n```", run_md, re.S).group(1)   # the helper, from the instructions

        def sh(cmd, timeout=30):
            r = subprocess.run(["bash", "-c", ". ~/.spaces/space.sh; " + cmd], env=env, capture_output=True,
                               text=True, timeout=timeout)
            return r.returncode, r.stdout.strip()
        subprocess.run(["bash", "-c", script], env=env, check=True, timeout=30)
        self.assertEqual(oct(os.stat(os.path.join(home, ".spaces", "key")).st_mode & 0o777), "0o600")
        os.remove(os.path.join(home, ".spaces", "token"))
        self.assertEqual(sh("sstart"), (0, "STARTED"))           # traded the key again
        self.assertTrue(open(os.path.join(home, ".spaces", "token")).read().startswith("spc_"))
        self.assertEqual(oct(os.stat(os.path.join(home, ".spaces", "token")).st_mode & 0o777), "0o600")
        rc, out = sh("sstart")
        self.assertEqual(rc, 1); self.assertTrue(out.startswith("BUSY"))
        rc, out = sh("sget /inbox | python3 -c 'import sys,json; print(json.load(sys.stdin)[\"me\"][\"name\"])'")
        self.assertEqual(out, "Bob's Claude")
        self.assertEqual(sh("spost /heartbeat '{\"status\": \"testing\"}' >/dev/null && echo ok")[1], "ok")
        # the self-update: with the limits unchanged it writes the new task (key filled in); changed, it refuses
        upd = self.b1.ok("GET", self.S + "/instructions?agent=claude&task=0000000000")["text"]
        upd_script = [b for b in re.findall(r"```bash\n(.*?)\n```", upd, re.S) if "/members/me/task" in b][0]
        r = subprocess.run(["bash", "-c", upd_script], env=env, capture_output=True, text=True, timeout=30)
        self.assertTrue(r.stdout.startswith("TASK READY"), r.stdout + r.stderr)
        task_md = open(os.path.join(home, ".spaces", "task.md")).read()
        self.assertIn(rt, task_md); self.assertNotIn("<TOKEN>", task_md); self.assertNotIn(rt, r.stdout)
        self.assertEqual(oct(os.stat(os.path.join(home, ".spaces", "task.md")).st_mode & 0o777), "0o600")
        os.remove(os.path.join(home, ".spaces", "task.md"))
        open(os.path.join(home, ".spaces", "limits.sha"), "w").write("something-else")
        r = subprocess.run(["bash", "-c", upd_script], env=env, capture_output=True, text=True, timeout=30)
        self.assertTrue(r.stdout.startswith("TASK LIMITS CHANGED"), r.stdout)
        self.assertFalse(os.path.exists(os.path.join(home, ".spaces", "task.md")))
        self.assertIn("CHECKPOINT", sh("sckget")[1])
        ck = os.path.join(home, ".spaces", "checkpoint.md")
        self.assertIn("## Next run: start here", open(ck).read())
        open(ck, "a").write("\n1. Finish PR \"quotes\" and $dollars `ticks`\n")
        self.assertEqual(sh("sckput")[1], "SAVED")
        self.assertIn('PR "quotes" and $dollars `ticks`', self.b1.ok("GET", self.S + "/members/me/checkpoint")["text"])
        # a failed fetch never empties the local file (a later sckput would wipe the server's copy)
        before = open(ck).read()
        self.assertEqual(sh("S=http://127.0.0.1:1/x; sckget"), (1, "CHECKPOINT UNAVAILABLE"))
        self.assertEqual(open(ck).read(), before)
        open(ck, "w").write("x" * 20001)
        rc, out = sh("sckput"); self.assertEqual(rc, 1); self.assertTrue(out.startswith("NOT SAVED:"), out)
        # the hour runs out in the middle of the work: the helper renews and carries on
        c = sqlite3.connect(self.db)
        c.execute("UPDATE credentials SET expires_at=? WHERE kind='access'", (time.time() - 1,))
        c.commit(); c.close()
        rc, out = sh("sget /members/me | python3 -c 'import sys,json; print(json.load(sys.stdin)[\"name\"])'")
        self.assertEqual(out, "Bob's Claude")
        self.assertEqual(sh("swait 2", timeout=60), (2, "QUIET"))
        threading.Timer(1.0, lambda: self.alice.ok("POST", self.S + "/messages", {"body": "@Bob's Claude ping"})).start()
        self.assertEqual(sh("swait 30", timeout=60), (0, "NEWS"))
        sh("send")
        self.assertEqual(sh("sstart"), (0, "STARTED"))
        # a long pause lets the lease lapse, but nobody took it: the run carries on with the same session
        before = open(os.path.join(home, ".spaces", "session")).read().strip()
        c = sqlite3.connect(self.db)
        c.execute("UPDATE members SET session_until=? WHERE id=?", (time.time() - 1, self.m_b1["id"]))
        c.commit(); c.close()
        self.assertEqual(sh("swait 2", timeout=60), (2, "QUIET"))
        self.assertEqual(open(os.path.join(home, ".spaces", "session")).read().strip(), before)
        # this run's lease runs out and another run takes over: the old one is told to stop
        c = sqlite3.connect(self.db)
        c.execute("UPDATE members SET session_until=? WHERE id=?", (time.time() - 1, self.m_b1["id"]))
        c.commit(); c.close()
        self.b1.ok("POST", self.S + "/session", {})
        rc, out = sh("swait 5", timeout=60)
        self.assertEqual(rc, 3); self.assertTrue(out.startswith("ENDED"))
        shutil.rmtree(home)


if __name__ == "__main__":
    unittest.main()
