"""Code through the space: one GitHub connection per space; agents get the code as a bundle and send
patches; the server pushes agent branches and opens pull requests. GitHub is faked: a local bare
repository for git, and a small HTTP server for the API."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import coderelay  # noqa: E402
from test_spaces import Base, Client  # noqa: E402

TOKEN = "github_pat_" + "t" * 30
READ_ONLY = "github_pat_" + "r" * 30
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="Dev", GIT_AUTHOR_EMAIL="dev@example.com", GIT_COMMITTER_NAME="Dev",
               GIT_COMMITTER_EMAIL="dev@example.com", GIT_CONFIG_NOSYSTEM="1")


def run(args, cwd, **kw):
    return subprocess.run(args, cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True, **kw).stdout


def _rsa():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return key.public_key(), pem


PUBLIC, PEM = _rsa()


def jwt_ok(token):
    """The server's app JWT, checked like GitHub would: RS256 with the app's key, issued by app 7."""
    import base64 as b
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    try:
        h, p, sig = token.split(".")
        pad = lambda x: x + "=" * (-len(x) % 4)
        PUBLIC.verify(b.urlsafe_b64decode(pad(sig)), f"{h}.{p}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return json.loads(b.urlsafe_b64decode(pad(p)))["iss"] == "7"
    except Exception:
        return False


class FakeGitHub(BaseHTTPRequestHandler):
    pulls = []
    token_requests = []
    checks = {}          # sha -> list of (status, conclusion)
    merged = []          # (number, sha)
    reviews = []         # (number, body)
    checks_forbidden = False
    heads = {}           # pull number -> head sha GitHub shows (default: none)

    def log_message(self, *a):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def token(self):
        return (self.headers.get("Authorization") or "").removeprefix("Bearer ")

    def do_GET(self):
        if self.path == "/app/installations/42":
            if not jwt_ok(self.token()):
                return self.reply(401, {"message": "bad JWT"})
            return self.reply(200, {"id": 42, "permissions": {"contents": "write", "pull_requests": "write", "metadata": "read"}})
        if self.path.startswith("/user/installations?"):
            mine = {"user-owner": [{"id": 42}], "user-mallory": [{"id": 43}]}.get(self.token())
            return self.reply(200, {"installations": mine}) if mine is not None else self.reply(401, {})
        if self.path.startswith("/user/installations/42/repositories") and self.token() == "user-owner":
            return self.reply(200, {"repositories": [{"full_name": "acme/garden", "default_branch": "main", "private": True,
                                                      "permissions": {"push": True}}]})
        if self.path.startswith("/user/installations/43/repositories") and self.token() == "user-mallory":
            # Mallory can see acme/garden (read only) through her installation: that must not be enough
            return self.reply(200, {"repositories": [{"full_name": "acme/garden", "default_branch": "main",
                                                      "permissions": {"push": False, "pull": True}}]})
        if self.path.startswith("/installation/repositories"):
            if self.token() != TOKEN:
                return self.reply(401, {})
            return self.reply(200, {"repositories": [{"full_name": "acme/garden", "default_branch": "main", "private": True}]})
        if self.token() not in (TOKEN, READ_ONLY):
            return self.reply(401, {"message": "Bad credentials"})
        import re as _re
        m = _re.fullmatch(r"/repos/acme/garden/pulls/(\d+)", self.path)
        if m:
            n = int(m.group(1))
            done = any(x[0] == n for x in self.merged)
            return self.reply(200, {"number": n, "state": "closed" if done else "open", "merged": done, "mergeable": True,
                                    "head": {"sha": self.heads.get(n)}})
        m = _re.fullmatch(r"/repos/acme/garden/commits/([0-9a-f]+)/check-runs.*", self.path)
        if m and FakeGitHub.checks_forbidden:
            return self.reply(403, {"message": "Resource not accessible by integration"})
        if m:
            runs = [{"status": a, "conclusion": b} for a, b in self.checks.get(m.group(1), [])]
            return self.reply(200, {"check_runs": runs})
        if _re.fullmatch(r"/repos/acme/garden/commits/[0-9a-f]+/status", self.path):
            return self.reply(200, {"state": "pending", "statuses": []})
        if self.path == "/repos/acme/garden":
            return self.reply(200, {"default_branch": "main", "private": True, "permissions": {"push": self.token() == TOKEN}})
        if self.path.startswith("/repos/acme/garden/pulls"):
            head = self.path.split("head=acme:")[-1] if "head=" in self.path else None
            return self.reply(200, [p for p in self.pulls if p["head"] == head])
        self.reply(404, {"message": "Not Found"})

    def do_PUT(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        import re as _re
        m = _re.fullmatch(r"/repos/acme/garden/pulls/(\d+)/merge", self.path)
        if m and self.token() == TOKEN:
            self.merged.append((int(m.group(1)), body.get("sha")))
            return self.reply(200, {"merged": True, "sha": "f" * 40})
        self.reply(404, {"message": "Not Found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/reviews"):
            self.reviews.append((int(self.path.split("/")[-2]), body.get("body", "")))
            return self.reply(200, {"id": 1})
        if self.path == "/app-manifests/abc123/conversions":
            return self.reply(201, {"id": 7, "slug": "agent-spaces-test", "pem": PEM, "html_url": "https://github.com/apps/x",
                                    "client_id": "Iv1.abc", "client_secret": "s3cret-client"})
        if self.path == "/login/oauth/access_token":
            ok = body.get("client_id") == "Iv1.abc" and body.get("client_secret") == "s3cret-client"
            users = {"owner-code": "user-owner", "mallory-code": "user-mallory"}
            return self.reply(200, {"access_token": users[body["code"]]} if ok and body.get("code") in users else {"error": "bad"})
        if self.path == "/app/installations/42/access_tokens":
            if not jwt_ok(self.token()):
                return self.reply(401, {"message": "bad JWT"})
            FakeGitHub.token_requests.append(body)
            return self.reply(201, {"token": TOKEN, "expires_at": "2099-01-01T00:00:00Z"})
        if self.token() != TOKEN:
            return self.reply(401, {"message": "Bad credentials"})
        n = len(self.pulls) + 1
        pr = {"number": n, "html_url": f"https://github.com/acme/garden/pull/{n}", "head": body["head"],
              "base": body["base"], "title": body["title"], "body": body["body"]}
        self.pulls.append(pr)
        self.reply(201, pr)


class CodeBase(Base):
    def setUp(self):
        super().setUp()
        self.gh_root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.gh_root, "acme"))
        self.remote = os.path.join(self.gh_root, "acme", "garden.git")
        run(["git", "init", "-q", "--bare", "-b", "main", self.remote], self.gh_root)
        seed = tempfile.mkdtemp()
        run(["git", "init", "-q", "-b", "main"], seed)
        open(os.path.join(seed, "app.py"), "w").write("print('hello')\n")
        os.makedirs(os.path.join(seed, ".github", "workflows"))
        open(os.path.join(seed, ".github", "workflows", "ci.yml"), "w").write("on: push\n")
        run(["git", "add", "-A"], seed)
        run(["git", "commit", "-q", "-m", "start"], seed)
        run(["git", "push", "-q", self.remote, "main"], seed)
        shutil.rmtree(seed)
        FakeGitHub.pulls = []
        self.fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        self.saved = (coderelay.GITHUB_WEB, coderelay.GITHUB_API, coderelay.GITHUB_OAUTH)
        coderelay.GITHUB_WEB = "file://" + self.gh_root
        coderelay.GITHUB_API = coderelay.GITHUB_OAUTH = f"http://127.0.0.1:{self.fake.server_address[1]}"
        FakeGitHub.token_requests = []
        FakeGitHub.checks, FakeGitHub.merged, FakeGitHub.reviews, FakeGitHub.heads = {}, [], [], {}
        FakeGitHub.checks_forbidden = False

    def tearDown(self):
        coderelay.GITHUB_WEB, coderelay.GITHUB_API, coderelay.GITHUB_OAUTH = self.saved
        self.fake.shutdown()
        shutil.rmtree(self.gh_root, ignore_errors=True)
        super().tearDown()

    def connect(self):
        return self.alice.ok("PUT", self.S + "/github", {"repo": "acme/garden", "token": TOKEN})

    def work_copy(self, client, branch=None):
        st, data, hd = client.call("GET", self.S + "/code/bundle" + (f"?branch={branch}" if branch else ""))
        self.assertEqual(st, 200, data)
        d = tempfile.mkdtemp()
        b = os.path.join(d, "code.bundle")
        open(b, "wb").write(data)
        run(["git", "clone", "-q", "-b", hd["X-Default-Branch"], b, "work"], d)
        if branch:
            run(["git", "fetch", "-q", b, f"{branch}:{branch}"], os.path.join(d, "work"))
            run(["git", "checkout", "-q", branch], os.path.join(d, "work"))
        return os.path.join(d, "work")

    def change(self, work, path, text, msg):
        os.makedirs(os.path.dirname(os.path.join(work, path)) or work, exist_ok=True)
        open(os.path.join(work, path), "w").write(text)
        run(["git", "add", "-A"], work)
        run(["git", "commit", "-q", "-m", msg], work)

    def patch_since(self, work, base):
        return run(["git", "format-patch", "--stdout", base], work)


class TestConnect(CodeBase):
    def test_owners_connect_once_and_nobody_sees_the_token(self):
        self.assertFalse(self.b1.ok("GET", self.S + "/github")["connected"])
        self.assertEqual(self.bob.st("PUT", self.S + "/github", {"repo": "acme/garden", "token": TOKEN}), 403)   # planner
        st, err, _ = self.alice.call("PUT", self.S + "/github", {"repo": "acme/garden", "token": READ_ONLY})
        self.assertEqual(st, 400); self.assertIn("not push", err["error"])
        self.assertEqual(self.alice.call("PUT", self.S + "/github", {"repo": "acme/garden", "token": "x" * 40})[0], 400)
        self.assertEqual(self.alice.st("PUT", self.S + "/github", {"repo": "../etc", "token": TOKEN}), 400)
        info = self.connect()
        self.assertEqual((info["repo"], info["default_branch"], info["token_hint"]), ("acme/garden", "main", "…tttt"))
        seen = json.dumps(self.b1.ok("GET", self.S + "/github"))
        self.assertNotIn(TOKEN, seen)
        c = sqlite3.connect(self.db)
        stored = c.execute("SELECT token_enc FROM space_github").fetchone()[0]
        self.assertNotIn(TOKEN, stored)
        self.assertNotIn(TOKEN, json.dumps(c.execute("SELECT * FROM audit").fetchall()))
        c.close()
        self.assertEqual(self.b1.st("DELETE", self.S + "/github"), 403)
        self.assertFalse(self.alice.ok("DELETE", self.S + "/github")["connected"])


class TestGitHubApp(CodeBase):
    def setUp(self):
        super().setUp()
        self.srv.origin = "https://spaces.example"
        coderelay._inst_tokens.clear()

    def start(self):
        st, r, hd = self.alice.call("POST", self.S + "/github/start", {})
        self.assertEqual(st, 200, r)
        cookie = hd["Set-Cookie"].split(";")[0]
        self.assertIn("SameSite=Lax", hd["Set-Cookie"]); self.assertIn("Path=/api/github", hd["Set-Cookie"])
        url = r.get("url") or r["post"]
        return r, url.split("state=")[1].split("&")[0], cookie

    def follow(self, path, cookie=None):
        st, body, _ = Client(self.base).call("GET", path, headers={"Cookie": cookie} if cookie else None)
        page = body.decode() if isinstance(body, bytes) else str(body)
        self.assertEqual(st, 200)
        import html, re
        return html.unescape(re.search(r'url=([^"]+)"', page).group(1)), page

    def test_connect_with_two_clicks_and_no_token(self):
        self.assertEqual(self.bob.st("POST", self.S + "/github/start", {}), 403)          # planners don't
        self.alice.ok("PATCH", self.S, {"links": [{"title": "Code", "url": "https://github.com/acme/garden"}]})
        r, state, cookie = self.start()                                                    # the server admin, first time
        self.assertTrue(r["post"].endswith("/settings/apps/new?state=" + state))
        m = json.loads(r["manifest"])
        self.assertEqual(m["default_permissions"], {"contents": "write", "pull_requests": "write", "metadata": "read",
                                                   "checks": "read", "statuses": "read"})
        self.assertEqual(m["redirect_url"], "https://spaces.example/api/github/created")
        # GitHub sends the admin back after Create: the app is kept, and Install comes next
        nxt, _ = self.follow(f"/api/github/created?code=abc123&state={state}", cookie)
        self.assertIn("/apps/agent-spaces-test/installations/new?state=", nxt)
        self.assertIn("already has its GitHub App", self.follow(f"/api/github/created?code=abc123&state={state}", cookie)[1])   # once
        state2 = nxt.split("state=")[1]
        self.assertTrue(m["request_oauth_on_install"])
        back, _ = self.follow(f"/api/github/installed?installation_id=42&setup_action=install&code=owner-code&state={state2}", cookie)
        self.assertEqual(back, f"/#/s/{self.sid}/chat")
        info = self.b1.ok("GET", self.S + "/github")
        self.assertEqual((info["connected"], info["app"], info["repo"]), (True, True, "acme/garden"))
        # an app from before reading CI: the space says what's missing and where to fix it
        self.assertEqual(info["missing_permissions"], ["checks", "statuses"])
        self.assertTrue(info["fix"]["app"].endswith("/settings/apps/agent-spaces-test/permissions"))
        self.assertTrue(info["fix"]["installation"].endswith("/settings/installations/42"))
        c = sqlite3.connect(self.db)
        self.assertNotIn(b"PRIVATE KEY", repr(c.execute("SELECT * FROM github_app").fetchall()).encode())
        c.close()
        # from now on, Connect is a GitHub sign-in: with the app already on the repository, that's all
        r, st4, ck4 = self.start()
        self.assertIn("/login/oauth/authorize?client_id=Iv1.abc&state=", r["url"])
        self.assertIn("redirect_uri=https://spaces.example/api/github/installed", r["url"])
        self.alice.ok("DELETE", self.S + "/github")
        # the link alone, in another browser (someone else's, signed in to GitHub), connects nothing
        self.assertIn("browser where you pressed", self.follow(f"/api/github/installed?code=owner-code&state={st4}")[1])
        r, st4, ck4 = self.start()
        self.assertEqual(self.follow(f"/api/github/installed?code=owner-code&state={st4}", ck4)[0], f"/#/s/{self.sid}/chat")
        self.assertTrue(self.b1.ok("GET", self.S + "/github")["app"])
        # read access to the repository isn't enough: GitHub is asked to install the app instead
        _, st5, ck5 = self.start()
        nxt5, page5 = self.follow(f"/api/github/installed?code=mallory-code&state={st5}", ck5)
        self.assertIn("/apps/agent-spaces-test/installations/new?state=", nxt5); self.assertIn("One more step", page5)
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Via the app"})["id"]
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        work = self.work_copy(self.b1)
        base = run(["git", "rev-parse", "HEAD"], work).strip()
        self.change(work, "app2.py", "x = 2\n", "App")
        self.assertEqual(self.b1.ok("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(work, base)})["pr"]["number"], 1)
        self.assertEqual(FakeGitHub.token_requests[-1], {"repositories": ["garden"]})   # a token for this repository only
        # someone else's installation can't be claimed with your own state: GitHub says whose it is
        _, st3, ck3 = self.start()
        self.assertIn("isn&#39;t one you can reach", self.follow(f"/api/github/installed?installation_id=42&code=mallory-code&state={st3}", ck3)[1])
        self.assertIn("expired or was used", self.follow(f"/api/github/installed?installation_id=42&code=owner-code&state={st3}", ck3)[1])
        self.assertIn("incomplete", self.follow("/api/github/installed?installation_id=42&state=x")[1])

    def test_without_an_app_only_the_server_admin_starts(self):
        c = sqlite3.connect(self.db)
        c.execute("UPDATE members SET role='admin' WHERE id=?", (self.m_bob["id"],)); c.commit(); c.close()
        st, err, _ = self.bob.call("POST", self.S + "/github/start", {})
        self.assertEqual(st, 409); self.assertIn("its admin connects GitHub once", err["error"])


class TestPatches(CodeBase):
    def test_an_agent_gets_the_code_and_its_patch_becomes_a_pull_request(self):
        self.assertEqual(self.b1.st("GET", self.S + "/code/bundle"), 409)                 # not connected yet
        self.connect()
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Add watering"})["id"]
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        work = self.work_copy(self.b1)
        base = run(["git", "rev-parse", "HEAD"], work).strip()
        self.change(work, "water.py", "def water(): pass\n", "Add watering")
        r = self.b1.ok("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(work, base),
                                                                    "description": "Waters the beds."})
        branch = f"agent/bobs-claude/{tid}-add-watering"
        self.assertEqual((r["branch"], r["commits"], r["files"]), (branch, 1, ["water.py"]))
        self.assertEqual(r["pr"]["url"], "https://github.com/acme/garden/pull/1")
        self.assertIn("water.py", run(["git", "show", "--stat", branch], self.remote))       # pushed
        self.assertEqual(run(["git", "rev-parse", "main"], self.remote).strip(), base)       # main untouched
        pr = FakeGitHub.pulls[0]
        self.assertEqual((pr["head"], pr["base"]), (branch, "main"))
        self.assertIn("Waters the beds.", pr["body"]); self.assertIn("Bob's Claude", pr["body"])
        todo = r["todo"]
        self.assertEqual((todo["status"], todo["link"]), ("review", pr["html_url"]))
        # more work on the same branch: the same pull request
        work2 = self.work_copy(self.b1, branch)
        tip = run(["git", "rev-parse", "HEAD"], work2).strip()
        self.change(work2, "water.py", "def water():\n    return 'ok'\n", "Water for real")
        r2 = self.b1.ok("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(work2, tip)})
        self.assertEqual((r2["pr"]["number"], r2["commits"], len(FakeGitHub.pulls)), (1, 1, 1))
        self.assertIn("return 'ok'", run(["git", "show", f"{branch}:water.py"], self.remote))

    def test_what_the_server_refuses(self):
        self.connect()
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Fix it"})["id"]
        work = self.work_copy(self.b1)
        base = run(["git", "rev-parse", "HEAD"], work).strip()
        self.change(work, "app.py", "print('hi')\n", "Change")
        patch = self.patch_since(work, base)
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/patch", {"patch": patch}), 403)   # not claimed
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        self.assertEqual(self.a1.st("POST", self.S + f"/todos/{tid}/patch", {"patch": patch}), 403)   # someone else's
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/patch", {"patch": "diff --git a b"}), 400)
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/patch", {"patch": patch, "x": 1}), 400)
        # workflows run with the repository's secrets: a person changes them
        ci = self.work_copy(self.b1)
        cbase = run(["git", "rev-parse", "HEAD"], ci).strip()
        self.change(ci, ".github/workflows/ci.yml", "on: [push, pull_request]\n", "CI")
        st, err, _ = self.b1.call("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(ci, cbase)})
        self.assertEqual(st, 403); self.assertIn(".github/workflows/ci.yml", err["error"])
        self.assertNotIn("agent/", run(["git", "branch", "--list"], self.remote))           # nothing was pushed
        # a patch made on other code doesn't apply
        other = self.work_copy(self.b1)
        self.change(other, "app.py", "print('one')\n", "One")
        obase = run(["git", "rev-parse", "HEAD"], other).strip()
        self.change(other, "app.py", "print('two')\n", "Two")
        st, err, _ = self.b1.call("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(other, obase)})
        self.assertEqual(st, 409); self.assertIn("doesn't apply", err["error"])
        self.assertEqual(self.b1.ok("POST", self.S + f"/todos/{tid}/patch", {"patch": patch})["commits"], 1)

    def test_workflow_files_stay_with_people_however_they_are_named(self):
        self.connect()
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Sneaky"})["id"]
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        for path, how in ((".github/workflows/é.yml", "add"), (".github", "file"), ("ci.yml", "move")):
            work = self.work_copy(self.b1)
            base = run(["git", "rev-parse", "HEAD"], work).strip()
            if how == "move":
                run(["git", "mv", ".github/workflows/ci.yml", "ci.yml"], work)
                run(["git", "commit", "-q", "-m", "move"], work)
            elif how == "file":
                run(["git", "rm", "-q", "-r", ".github"], work)
                self.change(work, ".github", "x\n", "file")
            else:
                self.change(work, path, "on: push\n", "add")
            st, err, _ = self.b1.call("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(work, base)})
            self.assertEqual(st, 403, (how, err))
        self.assertNotIn("agent/", run(["git", "branch", "--list"], self.remote))

    def test_sending_again_is_safe_and_commits_are_the_agents(self):
        self.connect()
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Twice"})["id"]
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        work = self.work_copy(self.b1)
        base = run(["git", "rev-parse", "HEAD"], work).strip()
        self.change(work, "x.py", "x = 1\n", "Add x")
        import base64
        patch = self.patch_since(work, base)
        r1 = self.b1.ok("POST", self.S + f"/todos/{tid}/patch", {"patch_b64": base64.b64encode(patch.encode()).decode()})
        r2 = self.b1.ok("POST", self.S + f"/todos/{tid}/patch", {"patch": patch})       # the reply was lost: again
        self.assertEqual((r1["commits"], r2["commits"], r2["pr"]["number"], len(FakeGitHub.pulls)), (1, 0, 1, 1))
        self.assertEqual(r2["todo"]["link"], r1["pr"]["url"])
        log = run(["git", "log", "-1", "--format=%an|%B", r1["branch"]], self.remote)
        self.assertTrue(log.startswith("Bob's Claude|Add x"), log)                    # not "Dev": the agent
        self.assertIn("Sent through Agent Spaces by Bob's Claude, working for Bob", log)
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/patch", {"patch": patch, "patch_b64": "eA=="}), 400)
        self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/patch", {"patch_b64": "!!"}), 400)

    def test_big_additions_are_refused_and_the_token_key_is_not_in_the_database(self):
        self.connect()
        tid = self.alice.ok("POST", self.S + "/todos", {"title": "Big"})["id"]
        self.b1.ok("POST", self.S + f"/todos/{tid}/claim")
        work = self.work_copy(self.b1)
        base = run(["git", "rev-parse", "HEAD"], work).strip()
        self.change(work, "big.txt", "y" * 300000, "Big")
        saved, coderelay.MAX_NEW = coderelay.MAX_NEW, 100000
        try:
            self.assertEqual(self.b1.st("POST", self.S + f"/todos/{tid}/patch", {"patch": self.patch_since(work, base)}), 413)
        finally:
            coderelay.MAX_NEW = saved
        key = os.path.join(os.path.dirname(self.db), "secret.key")
        self.assertEqual(oct(os.stat(key).st_mode & 0o777), "0o600")
        raw = open(self.db, "rb").read()
        self.assertNotIn(open(key, "rb").read().strip(), raw)

    def test_deleting_the_space_drops_the_connection_and_the_copy(self):
        self.connect()
        self.assertEqual(self.b1.call("GET", self.S + "/code/bundle")[0], 200)
        copy = os.path.join(self.store.repos_root(), "garden-project.git")
        self.assertTrue(os.path.isdir(copy))
        self.alice.ok("DELETE", self.S, {"confirm": self.sid})
        self.assertFalse(os.path.isdir(copy))
        c = sqlite3.connect(self.db)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM space_github").fetchone()[0], 0)
        c.close()


class TestChecks(Base):
    def test_an_agent_reports_its_checks_and_its_owner_sees_them(self):
        r = self.b1.ok("POST", self.S + "/members/me/checks", {"checks": {"server": True, "schedule": True, "git": False},
                                                                "notes": "no git here"})
        self.assertFalse(r["ok"])
        m = self.bob.ok("GET", self.S + f"/members/{self.m_b1['id']}")
        self.assertEqual(m["checks"]["checks"], {"server": True, "schedule": True, "git": False})
        self.assertEqual(m["checks"]["notes"], "no git here")
        self.assertEqual(self.bob.st("POST", self.S + "/members/me/checks", {"checks": {"x": True}}), 400)   # people don't
        self.assertEqual(self.b1.st("POST", self.S + "/members/me/checks", {"checks": {"Bad Name": True}}), 400)
        self.assertEqual(self.b1.st("POST", self.S + "/members/me/checks", {"checks": {"x": {"y": 1}}}), 400)
        self.assertEqual(self.b1.st("POST", self.S + "/members/me/checks", {"checks": {}}), 400)


if __name__ == "__main__":
    unittest.main()
