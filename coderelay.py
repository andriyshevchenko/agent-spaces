"""Code through the space: the server holds one GitHub token per space, so agents need no GitHub
access at all. Agents download the code as a git bundle and send their work back as a patch; the
server applies it on an `agent/...` branch, pushes it and opens (or updates) the pull request.
The server never pushes to the default branch and never merges.

Only git (the command) and the standard library are used. Every git call runs with no system or
user configuration and no hooks, and the token reaches git through the environment, never argv.
"""
import base64
import json
import os
import re
import resource
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request

GITHUB_WEB = os.environ.get("SPACES_GITHUB_WEB", "https://github.com")      # tests point these at fakes
GITHUB_API = os.environ.get("SPACES_GITHUB_API", "https://api.github.com")
GITHUB_OAUTH = os.environ.get("SPACES_GITHUB_OAUTH", "https://github.com")   # where a sign-in code becomes a token
MAX_PATCH = 2 * 1024 * 1024
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
FETCH_EVERY = 30                   # seconds: a mirror is fetched at most this often for downloads
MAX_FILE = 100 * 1024 * 1024       # no file git writes for a patch may grow past this (a tiny patch can inflate)
MAX_NEW = 50 * 1024 * 1024         # the new objects a patch adds, in all
LOCK_WAIT = 60                     # seconds to wait for another git job in the same space

_locks = {}
_locks_guard = threading.Lock()
_fetched = {}


class RelayError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class _Held:
    """The space's git lock, or 503 after LOCK_WAIT seconds: one slow job never stalls the others for good."""
    def __init__(self, key):
        with _locks_guard:
            self.lock = _locks.setdefault(key, threading.Lock())

    def __enter__(self):
        if not self.lock.acquire(timeout=LOCK_WAIT):
            raise RelayError(503, "another code job in this space is still running; try again in a minute")

    def __exit__(self, *a):
        self.lock.release()


def lock_for(key):
    return _Held(key)


def _limit_files():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE, MAX_FILE))


def check_repo(repo):
    if not isinstance(repo, str) or not REPO_RE.match(repo) or repo.split("/")[1] in (".", ".."):
        raise RelayError(400, "repo is owner/name, like andriyshevchenko/agent-spaces")
    return repo


def _env(token, home):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "LC_ALL": "C",
           "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/dev/null",
           "GIT_CONFIG_KEY_1": "protocol.ext.allow", "GIT_CONFIG_VALUE_1": "never"}
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env["GIT_CONFIG_COUNT"] = "3"
        env["GIT_CONFIG_KEY_2"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_2"] = f"Authorization: Basic {basic}"
    return env


def git(args, cwd, token=None, stdin=None, timeout=120, env=None):
    home = tempfile.mkdtemp(prefix="relay-home-")
    try:
        r = subprocess.run(["git", *args], cwd=cwd, env={**_env(token, home), **(env or {})}, input=stdin,
                           capture_output=True, timeout=timeout, preexec_fn=_limit_files)
    except subprocess.TimeoutExpired:
        raise RelayError(504, f"git {args[0]} took too long")
    finally:
        shutil.rmtree(home, ignore_errors=True)
    return r


def _tail(r, token=None):
    text = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-6:]
    out = "\n".join(text)
    return out.replace(token, "***") if token else out


def remote_url(repo):
    return f"{GITHUB_WEB}/{repo}.git"


def api(method, path, token, body=None, timeout=30):
    auth = {} if token is None else {"Authorization": "Bearer " + (token[4:] if token.startswith("jwt:") else token)}
    req = urllib.request.Request(GITHUB_API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={**auth, "Accept": "application/vnd.github+json",
                                          "User-Agent": "agent-spaces", "X-GitHub-Api-Version": "2022-11-28",
                                          **({"Content-Type": "application/json"} if body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            try:
                return r.status, json.loads(r.read() or b"null")
            except ValueError:
                raise RelayError(502, "GitHub answered something that isn't JSON")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except (urllib.error.URLError, OSError) as e:
        raise RelayError(502, f"GitHub can't be reached: {e}")


def check_access(repo, token):
    """What the token may do with the repository: {"default_branch", "private"}; raises unless it can push."""
    st, d = api("GET", f"/repos/{repo}", token)
    if st == 401:
        raise RelayError(400, "GitHub refused the token (wrong or expired)")
    if st == 404:
        raise RelayError(400, f"GitHub shows no repository {repo} to this token")
    if st != 200 or not isinstance(d, dict):
        raise RelayError(502, f"GitHub answered {st}")
    if not (d.get("permissions") or {}).get("push"):
        raise RelayError(400, f"the token can read {repo} but not push to it; give it Contents and "
                              "Pull requests: read and write")
    return {"default_branch": d.get("default_branch") or "main", "private": bool(d.get("private"))}


def mirror(root, space_id, repo, token, force=False):
    """A bare copy of the repository's branches, fetched now (or within FETCH_EVERY seconds for downloads)."""
    path = os.path.join(root, re.sub(r"[^A-Za-z0-9_.-]", "_", space_id) + ".git")
    import time
    if not os.path.isdir(path):
        os.makedirs(root, exist_ok=True)
        r = git(["init", "--bare", "-q", path], cwd=root)
        if r.returncode:
            raise RelayError(500, "can't make the local copy: " + _tail(r))
        force = True
    git(["remote", "remove", "origin"], cwd=path)
    git(["remote", "add", "origin", remote_url(repo)], cwd=path)
    if force or time.time() - _fetched.get(path, 0) > FETCH_EVERY:
        r = git(["fetch", "-q", "--prune", "origin", "+refs/heads/*:refs/heads/*"], cwd=path, token=token, timeout=300)
        if r.returncode:
            raise RelayError(502, "can't fetch from GitHub: " + _tail(r, token))
        _fetched[path] = time.time()
    return path


def bundle(root, space_id, repo, token, branches):
    """A git bundle of the given branches (those that exist), as a temporary file the caller deletes."""
    with lock_for(space_id):
        path = mirror(root, space_id, repo, token)
        refs = [b for b in branches if git(["rev-parse", "-q", "--verify", f"refs/heads/{b}"], cwd=path).returncode == 0]
        if not refs:
            raise RelayError(404, "the repository has none of those branches")
        fd, out = tempfile.mkstemp(prefix="bundle-", suffix=".bundle")
        os.close(fd)
        try:
            r = git(["bundle", "create", "-q", out, *[f"refs/heads/{b}" for b in refs]], cwd=path, timeout=300)
            if r.returncode:
                raise RelayError(500, "can't make the bundle: " + _tail(r))
        except BaseException:
            os.unlink(out)
            raise
        return out


def touches_protected(names):
    """Paths a person changes, not an agent: .github itself or anything under it (CI runs with secrets)."""
    return [f for f in names if f.lower() == ".github" or f.lower().startswith(".github/")]


def _changed(work, a, b):
    """Every path a..b adds, changes or removes, raw (no quoting, no rename pairing)."""
    out = git(["-c", "core.quotePath=false", "diff", "--name-only", "-z", "--no-renames", f"{a}..{b}"], cwd=work).stdout
    return [f.decode("utf-8", "surrogateescape") for f in out.split(b"\0") if f]


def _new_size(work, a, b):
    objs = git(["rev-list", "--objects", f"{a}..{b}"], cwd=work).stdout.decode().split()
    ids = "\n".join(o for o in objs if re.fullmatch(r"[0-9a-f]{40,64}", o)).encode()
    sizes = git(["cat-file", "--batch-check=%(objectsize)"], cwd=work, stdin=ids).stdout.decode().split()
    return sum(int(x) for x in sizes if x.isdigit())


def apply_patch(root, space_id, repo, token, base, branch, patch, author, note):
    """Apply a `git format-patch` mailbox (bytes) on top of the branch (or the base branch when it is
    new) and push it. The commits are made again with the agent as their author (a patch can claim
    anyone), with `note` added to each message. Sending the same patch again after a lost reply
    changes nothing and succeeds. Returns {"branch", "commits", "head", "files"}."""
    if not isinstance(patch, bytes) or not patch.strip():
        raise RelayError(400, "send the patch: the output of git format-patch --stdout")
    if len(patch) > MAX_PATCH:
        raise RelayError(413, f"the patch is over {MAX_PATCH // 1024 // 1024} MB; split the work")
    if not patch.startswith(b"From "):
        raise RelayError(400, "the patch must be the output of git format-patch --stdout (it starts with 'From ')")
    with lock_for(space_id):
        path = mirror(root, space_id, repo, token, force=True)
        exists = git(["rev-parse", "-q", "--verify", f"refs/heads/{branch}"], cwd=path).returncode == 0
        start = f"refs/heads/{branch}" if exists else f"refs/heads/{base}"
        if git(["rev-parse", "-q", "--verify", start], cwd=path).returncode:
            raise RelayError(409, f"the repository has no branch {base}")
        work = tempfile.mkdtemp(prefix="relay-work-")
        try:
            r = git(["worktree", "add", "-q", "--detach", work, start], cwd=path)
            if r.returncode:
                raise RelayError(500, "can't prepare the work tree: " + _tail(r))
            before = git(["rev-parse", "HEAD"], cwd=work).stdout.decode().strip()
            ident = {"GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": "agent-spaces@users.noreply.github.com",
                     "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": "agent-spaces@users.noreply.github.com"}
            r = git(["am", "-q", "--3way", "--keep-cr"], cwd=work, stdin=patch, env=ident)
            if r.returncode:
                git(["am", "--abort"], cwd=work)
                if exists and git(["apply", "--check", "--reverse"], cwd=work, stdin=patch).returncode == 0:
                    return {"branch": branch, "commits": 0, "head": before, "files": []}   # sent before: already there
                raise RelayError(409, "the patch doesn't apply to " + (branch if exists else base) + ": " + _tail(r)
                                 + "\nGet the code again (it may have changed), redo the change on it, and send again.")
            head = git(["rev-parse", "HEAD"], cwd=work).stdout.decode().strip()
            if head == before:
                if exists:
                    return {"branch": branch, "commits": 0, "head": before, "files": []}
                raise RelayError(400, "the patch has no commits")
            files = _changed(work, before, head)
            touched = touches_protected(files)
            if touched:
                raise RelayError(403, "the patch changes " + ", ".join(touched[:5]) + ": workflow and CI files run with "
                                      "the repository's secrets, so a person changes them, not an agent")
            if _new_size(work, before, head) > MAX_NEW:
                raise RelayError(413, f"the patch adds over {MAX_NEW // 1024 // 1024} MB; keep big files out of the repository")
            # the same commits again, authored by the agent, each saying where it came from
            parent = before
            for sha in git(["rev-list", "--reverse", f"{before}..{head}"], cwd=work).stdout.decode().split():
                tree = git(["rev-parse", f"{sha}^{{tree}}"], cwd=work).stdout.decode().strip()
                msg = git(["log", "-1", "--format=%B", sha], cwd=work).stdout.decode("utf-8", "replace").rstrip()
                r = git(["commit-tree", tree, "-p", parent], cwd=work, env=ident, stdin=(msg + "\n\n" + note + "\n").encode())
                if r.returncode:
                    raise RelayError(500, "can't record the commits: " + _tail(r))
                parent = r.stdout.decode().strip()
            head = parent
            git(["checkout", "-q", "--detach", head], cwd=work)
            n = int(git(["rev-list", "--count", f"{before}..{head}"], cwd=work).stdout.decode().strip() or 0)
            r = git(["push", "-q", "origin", f"HEAD:refs/heads/{branch}"], cwd=work, token=token, timeout=300)
            if r.returncode:
                raise RelayError(502, "GitHub refused the push: " + _tail(r, token))
            git(["fetch", "-q", "origin", f"+refs/heads/{branch}:refs/heads/{branch}"], cwd=path, token=token)
            return {"branch": branch, "commits": n, "head": head, "files": files}
        finally:
            git(["worktree", "remove", "--force", work], cwd=path)
            shutil.rmtree(work, ignore_errors=True)


def open_pr(repo, token, base, branch, title, body):
    """Open the pull request for the branch, or find the one already open. Returns {"number", "url"}."""
    owner = repo.split("/")[0]
    st, d = api("GET", f"/repos/{repo}/pulls?state=open&head={owner}:{branch}", token)
    if st == 200 and isinstance(d, list) and d:
        return {"number": d[0]["number"], "url": d[0]["html_url"]}
    st, d = api("POST", f"/repos/{repo}/pulls", token, {"title": title[:240], "head": branch, "base": base,
                                                         "body": body[:60000], "maintainer_can_modify": True})
    if st not in (200, 201) or not isinstance(d, dict):
        msg = (d or {}).get("message") if isinstance(d, dict) else None
        raise RelayError(502, f"GitHub didn't open the pull request ({st}{': ' + msg if msg else ''})")
    return {"number": d["number"], "url": d["html_url"]}


# -- the server's GitHub App: no tokens to copy ---------------------------------------------------
# The server admin creates the app once from a manifest (GitHub shows a filled-in page: one click);
# each space owner installs it on a repository (one click). The server then asks GitHub for
# short-lived installation tokens whenever it needs one.

_inst_tokens = {}          # installation id -> (token, expires at)
_inst_guard = threading.Lock()


def manifest(origin, host):
    name = ("Agent Spaces " + re.sub(r"[^A-Za-z0-9-]", "-", host.split(".")[0] if host.count(".") > 1 else host))[:34]
    return {"name": name, "url": origin, "public": False, "redirect_url": origin + "/api/github/created",
            "setup_url": origin + "/api/github/installed", "setup_on_update": True,
            # GitHub signs the installer in on the way back, so the server can check who installed what
            "request_oauth_on_install": True, "callback_urls": [origin + "/api/github/installed"],
            "hook_attributes": {"url": origin + "/api/github/hook", "active": False},
            "default_permissions": {"contents": "write", "pull_requests": "write", "metadata": "read",
                                    "checks": "read", "statuses": "read"},
            "default_events": [], "description": "Opens pull requests for the agents of an Agent Spaces server."}


def app_jwt(app_id, pem):
    import time
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")
    now = int(time.time())
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    body = b64(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode())
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    sig = key.sign(head + b"." + body, padding.PKCS1v15(), hashes.SHA256())
    return (head + b"." + body + b"." + b64(sig)).decode()


def convert_manifest(code):
    """GitHub's answer once the admin pressed Create: the app's id, slug and private key."""
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", code):
        raise RelayError(400, "bad code")
    st, d = api("POST", f"/app-manifests/{code}/conversions", None, {})
    if st != 201 or not isinstance(d, dict) or not d.get("pem"):
        raise RelayError(502, f"GitHub didn't create the app ({st})")
    if not d.get("client_id") or not d.get("client_secret"):
        raise RelayError(502, "GitHub created the app without its sign-in details")
    return {"app_id": d["id"], "slug": d["slug"], "pem": d["pem"], "html_url": d.get("html_url", ""),
            "client_id": d["client_id"], "client_secret": d["client_secret"]}


def user_installations(client_id, client_secret, code, with_repos=False):
    """The installations the person who just came back from GitHub can reach: their sign-in code is
    traded for a user token (used only now). With with_repos, {installation id: [owner/name, ...]}."""
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", code):
        raise RelayError(400, "GitHub sent no sign-in code: connect again from the space's settings")
    req = urllib.request.Request(GITHUB_OAUTH + "/login/oauth/access_token", method="POST",
                                 data=json.dumps({"client_id": client_id, "client_secret": client_secret, "code": code}).encode(),
                                 headers={"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "agent-spaces"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tok = json.loads(r.read() or b"{}").get("access_token")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RelayError(502, f"GitHub can't be reached: {e}")
    if not tok:
        raise RelayError(400, "GitHub didn't confirm who you are; connect again from the space's settings")
    ids, page = set(), 1
    while page <= 10:
        st, d = api("GET", f"/user/installations?per_page=100&page={page}", tok)
        if st != 200 or not isinstance(d, dict):
            raise RelayError(502, f"GitHub didn't list your installations ({st})")
        ids |= {i["id"] for i in d.get("installations", [])}
        if len(d.get("installations", [])) < 100:
            break
        page += 1
    if not with_repos:
        return ids
    out = {}
    for inst in ids:
        repos, page = [], 1
        while page <= 10:
            st, d = api("GET", f"/user/installations/{inst}/repositories?per_page=100&page={page}", tok)
            if st != 200 or not isinstance(d, dict):
                raise RelayError(502, f"GitHub didn't list the repositories of installation {inst} ({st})")
            got = d.get("repositories", [])
            # push: what this person may do there, so read access alone never connects a repository
            repos += [{"repo": r["full_name"], "default_branch": r.get("default_branch") or "main",
                       "private": bool(r.get("private")),
                       "push": bool((r.get("permissions") or {}).get("push") or (r.get("permissions") or {}).get("admin"))}
                      for r in got]
            if len(got) < 100:
                break
            page += 1
        out[inst] = repos
    return out


def installation(app_id, pem, inst_id):
    st, d = api("GET", f"/app/installations/{int(inst_id)}", "jwt:" + app_jwt(app_id, pem))
    if st != 200 or not isinstance(d, dict):
        raise RelayError(400, "that installation isn't this server's GitHub App")
    return d


def installation_token(app_id, pem, inst_id, repo=None):
    """A short-lived token for the installation, for just one repository when given."""
    import time
    key = (app_id, inst_id, repo)
    with _inst_guard:
        tok = _inst_tokens.get(key)
        if tok and tok[1] - time.time() > 300:
            return tok[0]
    # one repository only; the permissions are the installation's (asking for more than it has fails)
    body = {"repositories": [repo.split("/", 1)[1]]} if repo else {}
    st, d = api("POST", f"/app/installations/{int(inst_id)}/access_tokens", "jwt:" + app_jwt(app_id, pem), body)
    if st != 201 or not isinstance(d, dict) or not d.get("token"):
        raise RelayError(502, f"GitHub gave no token for the installation ({st}); is the app still installed on "
                              "the repository? A space owner can connect GitHub again in the settings")
    with _inst_guard:
        _inst_tokens[key] = (d["token"], time.time() + 3000)
    return d["token"]


def installation_repos(token):
    out, page = [], 1
    while page <= 10:
        st, d = api("GET", f"/installation/repositories?per_page=100&page={page}", token)
        if st != 200 or not isinstance(d, dict):
            raise RelayError(502, f"GitHub didn't list the repositories ({st})")
        got = d.get("repositories", [])
        out += [{"repo": r["full_name"], "default_branch": r.get("default_branch") or "main", "private": bool(r.get("private"))}
                for r in got]
        if len(got) < 100:
            break
        page += 1
    return out


# -- the workflow: pull request state, CI checks, reviews, merging --------------------------------
def pr_state(repo, token, number):
    """{"open", "merged", "mergeable"} of a pull request (mergeable may be None while GitHub works it out)."""
    st, d = api("GET", f"/repos/{repo}/pulls/{int(number)}", token)
    if st != 200 or not isinstance(d, dict):
        raise RelayError(502, f"GitHub didn't show pull request {number} ({st})")
    return {"open": d.get("state") == "open", "merged": bool(d.get("merged")), "mergeable": d.get("mergeable"),
            "head": (d.get("head") or {}).get("sha")}


def checks_state(repo, token, sha):
    """The CI result for a commit: success, pending, failure, none (the repository runs no checks), or
    unknown (GitHub wouldn't say: the token can't read checks)."""
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha or ""):
        return "unknown"
    states = []
    st, d = api("GET", f"/repos/{repo}/commits/{sha}/check-runs?per_page=100", token)
    if st != 200:
        return "unknown"
    if isinstance(d, dict):
        for run in d.get("check_runs", []):
            if run.get("status") != "completed":
                states.append("pending")
            elif run.get("conclusion") in ("success", "neutral", "skipped"):
                states.append("success")
            else:
                states.append("failure")
    st, d = api("GET", f"/repos/{repo}/commits/{sha}/status", token)
    if st != 200:
        return "unknown"
    if isinstance(d, dict) and d.get("statuses"):
        states.append({"success": "success", "pending": "pending"}.get(d.get("state"), "failure"))
    if not states:
        return "none"
    return "failure" if "failure" in states else "pending" if "pending" in states else "success"


def merge_pr(repo, token, number, sha, title):
    """Squash-merge the pull request, if its branch is still at sha. Returns the merge commit."""
    st, d = api("PUT", f"/repos/{repo}/pulls/{int(number)}/merge", token,
                {"merge_method": "squash", "sha": sha, "commit_title": title[:240]})
    if st != 200 or not isinstance(d, dict) or not d.get("merged"):
        msg = (d or {}).get("message") if isinstance(d, dict) else None
        raise RelayError(409, f"GitHub didn't merge it ({st}{': ' + msg if msg else ''})")
    return d.get("sha")


def pr_comment_review(repo, token, number, body):
    """A review's text on the pull request too, so people reading GitHub see it (best effort)."""
    try:
        api("POST", f"/repos/{repo}/pulls/{int(number)}/reviews", token, {"event": "COMMENT", "body": body[:60000]})
    except RelayError:
        pass


WANTED = {"contents": "write", "pull_requests": "write", "checks": "read", "statuses": "read"}
_inst_info = {}


def missing_permissions(app_id, pem, inst_id):
    """What the space's workflow needs that the installation hasn't granted (asked at most every 10 minutes)."""
    import time
    hit = _inst_info.get((app_id, inst_id))
    if hit and time.time() - hit[1] < 600:
        perms = hit[0]
    else:
        perms = installation(app_id, pem, inst_id).get("permissions") or {}
        _inst_info[(app_id, inst_id)] = (perms, time.time())
    rank = {"read": 1, "write": 2}
    return [k for k, need in WANTED.items() if rank.get(perms.get(k), 0) < rank[need]]
