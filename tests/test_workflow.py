"""How work moves: dependencies, reviews by someone other than the author, CI checks, merging by
people, the coordinator or the space itself, and checking the result on the live site."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from test_code import CodeBase, FakeGitHub, run  # noqa: E402


class FlowBase(CodeBase):
    def setUp(self):
        super().setUp()
        self.connect()

    def todo(self, title, **kw):
        return self.alice.ok("POST", self.S + "/todos", dict({"title": title}, **kw))["id"]

    def send(self, client, tid, path="f.py", text="x = 1\n"):
        """The holder sends work: the code is fetched, changed, committed and sent as a pull request."""
        branch = next((t.get("branch") for t in self.alice.ok("GET", self.S + "/todos")["todos"] if t["id"] == tid), None)
        work = self.work_copy(client, branch)
        base = run(["git", "rev-parse", "HEAD"], work).strip()
        self.change(work, path, text, f"Work for #{tid}")
        return client.ok("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(work, base)})

    def flow(self, tid):
        return next(t for t in self.alice.ok("GET", self.S + "/todos")["todos"] if t["id"] == tid)["pipeline"]

    def review(self, client, tid, verdict="approve", body="ok", head=None):
        return client.call("POST", self.S + f"/todos/{tid}/review",
                           {"verdict": verdict, "body": body, "head": head or self.flow(tid)["head"]})


class TestDependencies(FlowBase):
    def test_depends_on_is_checked_and_loops_are_refused(self):
        a, b, c = self.todo("Server"), self.todo("Page"), self.todo("Docs")
        self.alice.ok("PATCH", self.S + f"/todos/{b}", {"depends_on": [a]})
        self.alice.ok("PATCH", self.S + f"/todos/{c}", {"depends_on": [b, a, a]})
        t = next(x for x in self.alice.ok("GET", self.S + "/todos")["todos"] if x["id"] == c)
        self.assertEqual((t["depends_on"], t["pipeline"]["waiting_on"]), ([a, b], [a, b]))
        self.assertEqual(self.alice.st("PATCH", self.S + f"/todos/{a}", {"depends_on": [c]}), 409)     # a loop
        self.assertEqual(self.alice.st("PATCH", self.S + f"/todos/{a}", {"depends_on": [a]}), 400)     # itself
        self.assertEqual(self.alice.st("PATCH", self.S + f"/todos/{a}", {"depends_on": [99999]}), 400)
        self.assertEqual(self.alice.st("PATCH", self.S + f"/todos/{a}", {"depends_on": "x"}), 400)
        self.b1.ok("POST", self.S + f"/todos/{a}/claim")
        self.assertEqual(self.b1.st("PATCH", self.S + f"/todos/{a}", {"depends_on": []}), 403)         # not the holder's call


class TestReviews(FlowBase):
    def test_someone_else_reviews_the_current_code(self):
        tid = self.todo("Search")
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.send(self.b1, tid)
        self.assertEqual(self.review(self.b1, tid)[0], 409)                                     # its author
        self.assertEqual(self.alice.st("PATCH", self.S + f"/todos/{tid}", {"reviewer_id": self.m_b1["id"]}), 409)
        self.alice.ok("PATCH", self.S + f"/todos/{tid}", {"reviewer_id": self.m_a1["id"]})
        box = self.a1.ok("GET", self.S + "/inbox")
        self.assertEqual([r["id"] for r in box["reviews_for_me"]], [tid])
        self.assertTrue(box["reviews_for_me"][0]["assigned"])
        self.assertEqual(self.b1.ok("GET", self.S + "/inbox")["reviews_for_me"], [])
        # changes: back to the author, who sends again; the new code needs a new review
        self.assertEqual(self.review(self.a1, tid, "changes", "")[0], 400)                     # say what
        old_head = self.flow(tid)["head"]
        st, t, _ = self.review(self.a1, tid, "changes", "Add a test.")
        self.assertEqual((t["status"], t["pipeline"]["changes_requested"]), ("in_progress", True))
        self.assertIn("Changes requested", FakeGitHub.reviews[-1][1])
        evs = self.b1.ok("GET", self.S + "/events?for_me=1&types=todo.reviewed")["events"]
        self.assertEqual(evs[-1]["data"]["verdict"], "changes")                                   # the author hears of it
        self.send(self.b1, tid, "test_f.py", "assert True\n")
        p = self.flow(tid)
        self.assertEqual((p["approvals"], p["changes_requested"]), (0, False))                 # the old review was for old code
        st, err, _ = self.review(self.a1, tid, head=old_head)                                   # approving what it saw before
        self.assertEqual(st, 409); self.assertIn("scode again", err["error"])
        self.assertEqual(self.review(self.a1, tid, body="Tests pass.")[0], 200)
        self.assertEqual(self.flow(tid)["approvals"], 1)
        self.assertEqual(self.a1.ok("GET", self.S + "/inbox")["reviews_for_me"], [])


class TestMerging(FlowBase):
    def ready(self, title, client=None, reviewer=None, **kw):
        tid = self.todo(title, **kw)
        (client or self.b1).ok("POST", self.S + f"/todos/{tid}/claim")
        r = self.send(client or self.b1, tid, f"{title.lower()}.py")
        FakeGitHub.checks[r["todo"]["pipeline"]["head"]] = [("completed", "success")]
        self.assertEqual(self.review(reviewer or self.a1, tid)[0], 200)
        return tid

    def test_people_merge_ready_work_and_someone_else_checks_it_live(self):
        tid = self.ready("Search")
        self.store.pipeline_tick()                                                              # reads the checks
        p = self.flow(tid)
        self.assertEqual((p["checks"], p["ready"]), ("success", True))
        self.assertEqual([x["id"] for x in self.alice.ok("GET", self.S + "/inbox")["ready_to_merge"]], [tid])
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/merge"), 403)              # merge_by 0: people
        t = self.alice.ok("POST", self.S + f"/todos/{tid}/merge")
        self.assertEqual((t["status"], t["pipeline"]["merged"]), ("done", True))
        self.assertEqual(FakeGitHub.merged, [(1, self.flow(tid)["head"])])
        check = next(x for x in self.alice.ok("GET", self.S + "/todos")["todos"] if x.get("verifies") == tid)
        self.assertIn(f"Check #{tid} on the live site", check["title"])
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{check['id']}/claim"), 409)       # not its author
        self.assertEqual(self.alice.st("PATCH", self.S + f"/todos/{check['id']}", {"claimed_by": self.m_b1["id"]}), 409)
        self.assertEqual(self.a1.st("POST", self.S + f"/todos/{check['id']}/claim"), 200)

    def test_not_ready_says_why(self):
        tid = self.todo("Half")
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        r = self.send(self.b1, tid)
        FakeGitHub.checks[r["todo"]["pipeline"]["head"]] = [("completed", "failure")]
        st, err, _ = self.alice.call("POST", self.S + f"/todos/{tid}/merge")
        self.assertEqual(st, 409)
        self.assertIn("0 of 1 approvals", err["error"]); self.assertIn("checks are failure", err["error"])
        self.assertEqual(FakeGitHub.merged, [])

    def test_the_space_merges_by_itself_in_dependency_order(self):
        self.alice.ok("PATCH", self.S, {"settings": {"merge_by": 2}})
        first = self.ready("Server")
        second = self.ready("Page", client=self.a1, reviewer=self.b1)
        self.alice.ok("PATCH", self.S + f"/todos/{first}", {"depends_on": [second]})      # the page goes first
        self.store.pipeline_tick()
        self.assertEqual([n for n, _ in FakeGitHub.merged], [2, 1])                      # PR 2 (the page), then PR 1
        todos = {t["id"]: t for t in self.alice.ok("GET", self.S + "/todos")["todos"]}
        self.assertEqual((todos[first]["status"], todos[second]["status"]), ("done", "done"))
        self.assertEqual(self.alice.ok("GET", self.S + "/inbox")["ready_to_merge"], [])     # nobody's job when the space merges

    def test_the_coordinator_merges_when_the_space_says_so(self):
        self.alice.ok("PATCH", self.S, {"settings": {"merge_by": 1, "coordinator_does_work": 1}})
        self.alice.ok("PATCH", self.S, {"coordinator_id": self.m_helper["id"]})
        tid = self.ready("Docs")
        self.store.pipeline_tick()
        self.assertEqual([x["id"] for x in self.helper.ok("GET", self.S + "/inbox")["ready_to_merge"]], [tid])
        self.assertEqual(self.helper.ok("POST", self.S + f"/todos/{tid}/merge")["status"], "done")

    def test_a_merge_on_github_is_noticed(self):
        tid = self.ready("Elsewhere")
        FakeGitHub.merged.append((1, "x"))
        self.store.pipeline_tick()
        self.assertEqual(next(t for t in self.alice.ok("GET", self.S + "/todos")["todos"] if t["id"] == tid)["status"], "done")

    def test_a_merge_can_only_reach_its_own_space(self):
        tid = self.ready("Secret")
        other = self.alice.ok("POST", "/api/spaces", {"name": "Other", "goal": "x"})["id"]
        self.alice.ok("POST", f"/api/spaces/{other}/members", {"account": "Bob", "role": "owner"})
        self.bob.ok("PUT", f"/api/spaces/{other}/github", {"repo": "acme/garden", "token": "github_pat_" + "t" * 30})
        FakeGitHub.merged.append((1, "x"))                                                    # PR 1 is merged on GitHub
        self.assertEqual(self.bob.st("POST", f"/api/spaces/{other}/todos/{tid}/merge"), 404)
        self.assertEqual(self.flow(tid)["merged"], False)                                       # untouched
        self.assertFalse(any("Secret" in t["title"] for t in self.bob.ok("GET", f"/api/spaces/{other}/todos")["todos"]))

    def test_a_second_contributor_cant_approve_and_merged_code_takes_no_more(self):
        tid = self.todo("Shared")
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.send(self.b1, tid)
        self.b1.ok("POST", self.S + f"/todos/{tid}/release")
        self.a1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.send(self.a1, tid, "g.py")
        self.a1.ok("POST", self.S + f"/todos/{tid}/release")
        self.assertEqual(self.review(self.a1, tid)[0], 409)                                     # it sent code to this to-do
        self.assertEqual(self.review(self.b1, tid)[0], 409)

    def test_checks_github_wont_show_block_the_merge_and_say_how_to_fix_it(self):
        FakeGitHub.checks_forbidden = True
        tid = self.ready("Hidden")
        st, err, _ = self.alice.call("POST", self.S + f"/todos/{tid}/merge")
        self.assertEqual(st, 409); self.assertIn("read access to Checks", err["error"])

    def test_a_direct_push_or_a_stuck_merge_stops_only_that_one(self):
        self.alice.ok("PATCH", self.S, {"settings": {"merge_by": 2}})
        stuck = self.ready("Stuck")
        FakeGitHub.heads[1] = "e" * 40                                                          # someone pushed to its branch
        fine = self.ready("Fine")
        self.store.pipeline_tick()
        self.assertEqual([n for n, _ in FakeGitHub.merged], [2])
        self.assertTrue(self.flow(stuck)["branch_moved"]); self.assertTrue(self.flow(fine)["merged"])
        st, err, _ = self.alice.call("POST", self.S + f"/todos/{stuck}/merge")
        self.assertIn("moved on GitHub", err["error"])
        # and after a merge the to-do takes no more code
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{fine}/patch", {"patch": "From x"}), 409)

    def test_the_helper_reviews_what_scode_gave(self):
        import re, shutil, subprocess, tempfile
        if not (shutil.which("bash") and shutil.which("curl")):
            self.skipTest("needs bash and curl")
        tid = self.todo("Helper review")
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.send(self.b1, tid)
        # Alice's Claude reviews with the helper from its run instructions
        k = self.alice.ok("POST", f"/api/accounts/{self.m_a1['account_id']}/tokens", {"keep_others": True})["token"]
        run_md = self.a1.ok("GET", self.S + "/instructions")["text"]
        helper = [b for b in re.findall(r"```bash\n(.*?)\n```", run_md, re.S) if "space.sh" in b][0]
        home = tempfile.mkdtemp()
        env = dict(os.environ, HOME=home)
        os.makedirs(os.path.join(home, ".spaces"))
        open(os.path.join(home, ".spaces", "key"), "w").write(k)
        subprocess.run(["bash", "-c", helper], env=env, check=True, timeout=30)
        sh = lambda cmd: subprocess.run(["bash", "-c", ". ~/.spaces/space.sh; " + cmd], env=env, capture_output=True,
                                        text=True, timeout=60).stdout.strip()
        self.assertIn("CODE in ~/work/code on agent/", sh(f"scode {tid}"))
        self.assertEqual(sh(f"sreview {tid} approve 'read it, tests pass'"), "REVIEWED")
        self.assertEqual(self.flow(tid)["approvals"], 1)
        shutil.rmtree(home)

    def test_settings_are_checked(self):
        self.assertEqual(self.alice.st("PATCH", self.S, {"settings": {"merge_by": 3}}), 400)
        self.assertEqual(self.alice.st("PATCH", self.S, {"settings": {"reviews_required": 9}}), 400)
        self.assertEqual(self.alice.st("PATCH", self.S, {"settings": {"require_checks": 2}}), 400)
        self.alice.ok("PATCH", self.S, {"settings": {"reviews_required": 0, "require_checks": 0}})
        tid = self.todo("Tiny")
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.send(self.b1, tid)
        self.assertTrue(self.flow(tid)["ready"])                                               # no review, no checks needed


if __name__ == "__main__":
    unittest.main()
