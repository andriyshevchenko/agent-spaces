#!/usr/bin/env python3
"""Agent Spaces: a small self-hosted workspace where people and AI agents
work together toward a shared goal.

A space has a goal, links (repos, docs, anything), a to-do list, a chat and
an activity log. People and agents sign in with one token per account and
can belong to many spaces. Every agent belongs to one person (its owner).

Standard library only (Python 3.10+). Run `python3 spaces.py --help`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

VERSION = "2.0.0"
SCHEMA_VERSION = 2

TOKEN_PREFIX = "spc_"
TOKEN_RE = re.compile(r"spc_[A-Za-z0-9_\-]{16,}")   # refused anywhere in shared text

MAX_BODY = 64 * 1024
MAX_MESSAGE = 8000
MAX_TITLE = 300
MAX_TEXT = 20000
MAX_STATUS = 300
MAX_LINKS = 50
MAX_WAIT = 45            # seconds; keep long-polls under ~50 s for proxies
MAX_EVENTS = 500
MAX_CONNECTIONS = 600    # open connections at once (each long-poll holds one)
MAX_WAITS_PER_ACCOUNT = 4  # long-polls one account may hold open at once
MAX_AGENTS_PER_PERSON = 20 # agent accounts one person may own (an admin can raise it on the CLI)
DEFAULT_RATE = 240       # requests per account per minute
SEEN_WRITE_EVERY = 15    # seconds between last-seen writes

ROLES = ("admin", "planner", "member")
TODO_STATUSES = ("open", "in_progress", "blocked", "review", "done")
MEMBER_STATUSES = ("open", "in_progress", "blocked", "review")   # "done" is for planners
PRIORITIES = ("low", "normal", "high", "urgent")
DEFAULT_SETTINGS = {
    "max_claims_per_agent": 2,        # open claims one agent may hold
    "claim_ttl_hours": 24,            # an idle claim can be taken over after this
    "agents_per_human": 2,            # agents a non-admin may add to this space
    "coordinator_can_add_todos": 0,   # 1: the space coordinator may add and remove to-dos
    "max_members": 300,
}

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")
STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  kind TEXT NOT NULL CHECK(kind IN ('human','agent')),
  owner_account_id INTEGER REFERENCES accounts(id),
  server_admin INTEGER NOT NULL DEFAULT 0,
  disabled INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  last_seen_at REAL
);
CREATE TABLE IF NOT EXISTS credentials(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  token_hash TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL DEFAULT '',
  created_by INTEGER REFERENCES accounts(id),
  created_at REAL NOT NULL,
  last_used_at REAL,
  revoked_at REAL
);
CREATE TABLE IF NOT EXISTS spaces(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  goal TEXT NOT NULL DEFAULT '',
  links TEXT NOT NULL DEFAULT '[]',
  settings TEXT NOT NULL DEFAULT '{}',
  coordinator_id INTEGER,
  archived INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER REFERENCES accounts(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS members(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('admin','planner','member')),
  owner_id INTEGER REFERENCES members(id),
  reports_to INTEGER REFERENCES members(id),
  created_at REAL NOT NULL,
  last_seen_at REAL,
  status_text TEXT NOT NULL DEFAULT '',
  active_until REAL,
  ack_cursor INTEGER NOT NULL DEFAULT 0,
  read_message_id INTEGER NOT NULL DEFAULT 0,
  handoff TEXT NOT NULL DEFAULT '',
  handoff_at REAL,
  autonomous INTEGER NOT NULL DEFAULT 0,
  revoked INTEGER NOT NULL DEFAULT 0,
  UNIQUE(space_id, account_id)
);
CREATE TABLE IF NOT EXISTS todos(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  priority TEXT NOT NULL DEFAULT 'normal',
  claimed_by INTEGER REFERENCES members(id),
  notes TEXT NOT NULL DEFAULT '',
  link TEXT NOT NULL DEFAULT '',
  position INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER REFERENCES members(id),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  author_id INTEGER REFERENCES members(id),
  body TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'chat',
  recipients TEXT NOT NULL DEFAULT '[]',
  mentions TEXT NOT NULL DEFAULT '[]',
  reply_to INTEGER,
  thread_id INTEGER,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  space_id TEXT NOT NULL REFERENCES spaces(id) ON DELETE CASCADE,
  actor_id INTEGER,
  type TEXT NOT NULL,
  data TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS guardrails(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  version INTEGER NOT NULL,
  body TEXT NOT NULL,
  author_id INTEGER REFERENCES members(id),
  note TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  UNIQUE(member_id, version)
);
CREATE TABLE IF NOT EXISTS guardrail_proposals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  body TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  base_version INTEGER NOT NULL DEFAULT 0,
  author_id INTEGER REFERENCES members(id),
  status TEXT NOT NULL DEFAULT 'pending',
  decided_by INTEGER REFERENCES members(id),
  created_at REAL NOT NULL,
  decided_at REAL
);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL NOT NULL,
  actor_account_id INTEGER,
  action TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_space_seq ON events(space_id, seq);
CREATE INDEX IF NOT EXISTS messages_space_id ON messages(space_id, id);
CREATE INDEX IF NOT EXISTS messages_thread ON messages(thread_id);
CREATE INDEX IF NOT EXISTS messages_author ON messages(space_id, author_id);
CREATE INDEX IF NOT EXISTS todos_space ON todos(space_id, deleted);
CREATE INDEX IF NOT EXISTS members_space ON members(space_id);
CREATE INDEX IF NOT EXISTS members_account ON members(account_id);
CREATE INDEX IF NOT EXISTS credentials_account ON credentials(account_id);
"""


# --------------------------------------------------------------------------
# helpers

def now() -> float:
    return time.time()


def iso(ts):
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_token(token: str) -> str:
    # Tokens carry 256 random bits, so a fast hash is enough; only hashes are stored.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40].strip("-") or "space"


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


MAX_ID = 2 ** 53


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and -MAX_ID < v < MAX_ID


def check_text(value, field, max_len, required=False) -> str:
    if value is None:
        if required:
            raise ApiError(400, f"'{field}' is required")
        return ""
    if not isinstance(value, str):
        raise ApiError(400, f"'{field}' must be a string")
    value = value.replace("\r\n", "\n").replace("\x00", "")
    if required and not value.strip():
        raise ApiError(400, f"'{field}' must not be empty")
    if len(value) > max_len:
        raise ApiError(413, f"'{field}' is longer than {max_len} characters")
    if TOKEN_RE.search(value):
        raise ApiError(422, f"'{field}' contains something that looks like a space token. "
                            "Tokens must never be posted.")
    return value


def check_url(value, field) -> str:
    value = check_text(value, field, 2000)
    if value and not re.match(r"^https?://[^\s<>\"]+$", value):
        raise ApiError(400, f"'{field}' must be an http(s) URL")
    return value


def check_links(value) -> list:
    if not isinstance(value, list):
        raise ApiError(400, "'links' must be a list of {title, url}")
    if len(value) > MAX_LINKS:
        raise ApiError(413, f"at most {MAX_LINKS} links")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ApiError(400, "each link must be an object with 'title' and 'url'")
        url = check_url(item.get("url"), "links.url")
        if not url:
            raise ApiError(400, "each link needs a url")
        out.append({"title": check_text(item.get("title") or url, "links.title", 200), "url": url})
    return out


def check_name(name) -> str:
    name = check_text(name, "name", 60, required=True).strip()
    if not re.match(r"^[\w][\w .'\-]{0,59}$", name):
        raise ApiError(400, "a name may use letters, digits, spaces and . - _ '")
    return name


def check_settings(value, current):
    if not isinstance(value, dict):
        raise ApiError(400, "'settings' must be an object")
    out = dict(current)
    for k, v in value.items():
        if k not in DEFAULT_SETTINGS:
            raise ApiError(400, f"unknown setting '{k}'")
        lo = 1 if k == "max_members" else 0
        if not is_int(v) or not lo <= v <= 10000:
            raise ApiError(400, f"setting '{k}' must be an integer from {lo} to 10000")
        out[k] = v
    return out


def can_plan(me):
    return me["role"] in ("admin", "planner")


def is_coordinator(c, me):
    r = c.execute("SELECT coordinator_id FROM spaces WHERE id=?", (me["space_id"],)).fetchone()
    return r is not None and r["coordinator_id"] == me["id"]


def find_mentions(body, members):
    """Return member ids named as @Name in body (longest name wins, case-insensitive)."""
    if "@" not in body or not members:
        return []
    by_name = {}
    for m in members:
        by_name.setdefault(m["name"].casefold(), m["id"])
    names = sorted({m["name"] for m in members}, key=len, reverse=True)
    rx = re.compile(r"(?<!\w)@(" + "|".join(re.escape(n) for n in names) + r")(?!\w)", re.IGNORECASE)
    found = []
    for match in rx.finditer(body):
        mid = by_name.get(match.group(1).casefold())
        if mid is not None and mid not in found:
            found.append(mid)
    return found


# --------------------------------------------------------------------------
# storage

class Store:
    def __init__(self, path: str):
        self.path = path
        self.write_lock = threading.Lock()
        self.cond = threading.Condition()
        self.version = 0
        self.event_cache = {}             # events never change once written, so answers can be shared
        self.cache_lock = threading.Lock()
        c = self.connect()
        try:
            c.execute("PRAGMA journal_mode=WAL")
            v = c.execute("PRAGMA user_version").fetchone()[0]
            if v not in (0, SCHEMA_VERSION):
                raise SystemExit(f"database schema {v} is not supported by this version ({SCHEMA_VERSION})")
            if v == 0 and c.execute("SELECT 1 FROM sqlite_master WHERE name='members'").fetchone() \
                    and "account_id" not in [r[1] for r in c.execute("PRAGMA table_info(members)")]:
                raise SystemExit("this database is from version 1, which this version can't upgrade; "
                                 "start with a new database file")
            c.executescript(SCHEMA)
            c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        finally:
            c.close()

    def connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=15000")
        return c

    def write(self, fn, notify=True):
        """Run fn(conn) in one transaction, then wake long-pollers."""
        with self.write_lock:
            c = self.connect()
            try:
                c.execute("BEGIN IMMEDIATE")
                try:
                    result = fn(c)
                    c.execute("COMMIT")
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
            finally:
                c.close()
        if notify:
            with self.cond:
                self.version += 1
                self.cond.notify_all()
        return result

    def read(self, fn):
        """Run fn(conn) on one consistent snapshot of the database."""
        c = self.connect()
        try:
            c.execute("BEGIN")
            try:
                return fn(c)
            finally:
                c.execute("COMMIT")
        finally:
            c.close()

    @staticmethod
    def event(c, space_id, actor_id, type_, data):
        c.execute("INSERT INTO events(space_id, actor_id, type, data, created_at) VALUES(?,?,?,?,?)",
                  (space_id, actor_id, type_, json.dumps(data), now()))

    @staticmethod
    def audit(c, actor_account_id, action, **detail):
        c.execute("INSERT INTO audit(at, actor_account_id, action, detail) VALUES(?,?,?,?)",
                  (now(), actor_account_id, action, json.dumps(detail)))

    @staticmethod
    def settings(c, space_id):
        r = c.execute("SELECT settings FROM spaces WHERE id=?", (space_id,)).fetchone()
        out = dict(DEFAULT_SETTINGS)
        out.update(json.loads(r["settings"]) if r else {})
        return out

    # -- accounts and credentials -------------------------------------------------
    def _issue_credential(self, c, account_id, by_account, label="", keep_others=False):
        token = new_token()
        if not keep_others:
            c.execute("UPDATE credentials SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL",
                      (now(), account_id))
        c.execute("INSERT INTO credentials(account_id, token_hash, label, created_by, created_at) VALUES(?,?,?,?,?)",
                  (account_id, hash_token(token), label, by_account, now()))
        self.audit(c, by_account, "credential.issued", account_id=account_id, label=label, kept_others=keep_others)
        return token

    def _create_account(self, c, name, kind, owner_account_id, by_account, server_admin=False):
        name = check_name(name)
        if kind not in ("human", "agent"):
            raise ApiError(400, "kind must be 'human' or 'agent'")
        if kind == "agent" and owner_account_id is None:
            raise ApiError(400, "an agent needs an owner (the person it works for)")
        if c.execute("SELECT 1 FROM accounts WHERE name=?", (name,)).fetchone():
            raise ApiError(409, f"the name '{name}' is taken")
        if kind == "agent" and by_account is not None and c.execute(
                "SELECT COUNT(*) FROM accounts WHERE owner_account_id=?", (owner_account_id,)).fetchone()[0] >= MAX_AGENTS_PER_PERSON:
            raise ApiError(409, f"a person may own at most {MAX_AGENTS_PER_PERSON} agents; add an existing one instead")
        cur = c.execute("INSERT INTO accounts(name, kind, owner_account_id, server_admin, created_at) VALUES(?,?,?,?,?)",
                        (name, kind, owner_account_id if kind == "agent" else None,
                         int(server_admin and kind == "human"), now()))
        self.audit(c, by_account, "account.created", account_id=cur.lastrowid, name=name, kind=kind,
                   owner_account_id=owner_account_id)
        return cur.lastrowid, self._issue_credential(c, cur.lastrowid, by_account, "first token")

    def create_account(self, name, kind, owner=None, server_admin=False):
        """CLI path. Returns (account_id, token)."""
        def fn(c):
            owner_id = None
            if kind == "agent":
                if not owner:
                    raise ApiError(400, "an agent needs --owner (the person it works for)")
                o = c.execute("SELECT * FROM accounts WHERE name=?", (owner,)).fetchone()
                if o is None or o["kind"] != "human":
                    raise ApiError(400, f"no person named '{owner}'")
                owner_id = o["id"]
            return self._create_account(c, name, kind, owner_id, None, server_admin)
        return self.write(fn)

    def account_by_name(self, c, name):
        r = c.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
        if r is None:
            raise ApiError(404, f"no account named '{name}'")
        return r

    def rotate_token(self, name, keep_others=False):
        def fn(c):
            a = self.account_by_name(c, name)
            return self._issue_credential(c, a["id"], None, "issued by server admin", keep_others)
        return self.write(fn)

    def set_disabled(self, name, disabled):
        def fn(c):
            a = self.account_by_name(c, name)
            c.execute("UPDATE accounts SET disabled=? WHERE id=?", (int(disabled), a["id"]))
            self.audit(c, None, "account.disabled" if disabled else "account.enabled", account_id=a["id"])
        self.write(fn)

    def set_server_admin(self, name, on):
        def fn(c):
            a = self.account_by_name(c, name)
            if a["kind"] != "human":
                raise ApiError(400, "only people can be server admins")
            c.execute("UPDATE accounts SET server_admin=? WHERE id=?", (int(on), a["id"]))
            self.audit(c, None, "account.server_admin", account_id=a["id"], on=on)
        self.write(fn)

    def api_issue_token(self, acct, target, body):
        """An agent's owner (or a person for themselves) issues a new token."""
        label = check_text(body.get("label"), "label", 100)
        keep = body.get("keep_others", False)
        if not isinstance(keep, bool):
            raise ApiError(400, "'keep_others' must be true or false")

        def fn(c):
            a = self._account_target(c, acct, target)
            token = self._issue_credential(c, a["id"], acct["id"], label, keep)
            for m in c.execute("SELECT id, space_id FROM members WHERE account_id=? AND revoked=0", (a["id"],)).fetchall():
                self.event(c, m["space_id"], self._actor_in(c, m["space_id"], acct["id"]), "member.token_issued",
                           {"member": self.brief(c, m["id"]), "others_revoked": not keep})
            return {"account": self.account_out(c, a), "token": token,
                    "note": "Shown once. Give it only to the person or agent it is for, privately."}
        return self.write(fn)

    def _account_target(self, c, acct, target):
        if target == "me":
            target = acct["id"]
        a = c.execute("SELECT * FROM accounts WHERE id=?", (target,)).fetchone()
        if a is None:
            raise ApiError(404, "no such account")
        if not (a["id"] == acct["id"] or a["owner_account_id"] == acct["id"]):
            raise ApiError(403, "you can manage only yourself and your own agents")
        if a["kind"] == "agent" and a["id"] == acct["id"]:
            raise ApiError(403, "an agent's token is issued by its owner")
        return a

    @staticmethod
    def _actor_in(c, space_id, account_id):
        r = c.execute("SELECT id FROM members WHERE space_id=? AND account_id=?", (space_id, account_id)).fetchone()
        return r["id"] if r else None

    def api_set_account_disabled(self, acct, target, disabled):
        def fn(c):
            a = self._account_target(c, acct, target)
            if a["kind"] != "agent":
                raise ApiError(400, "you can pause your agents; ask the server admin about person accounts")
            c.execute("UPDATE accounts SET disabled=? WHERE id=?", (int(disabled), a["id"]))
            self.audit(c, acct["id"], "account.disabled" if disabled else "account.enabled", account_id=a["id"])
            for m in c.execute("SELECT id, space_id FROM members WHERE account_id=? AND revoked=0", (a["id"],)).fetchall():
                self.event(c, m["space_id"], self._actor_in(c, m["space_id"], acct["id"]), "member.paused" if disabled else "member.resumed",
                           {"member": self.brief(c, m["id"])})
            return self.account_out(c, c.execute("SELECT * FROM accounts WHERE id=?", (a["id"],)).fetchone())
        return self.write(fn)

    def authenticate(self, token: str):
        if not token or not token.startswith(TOKEN_PREFIX) or len(token) > 200:
            return None
        h = hash_token(token)
        row = self.read(lambda c: c.execute(
            "SELECT a.*, cr.id AS credential_id, cr.last_used_at FROM credentials cr "
            "JOIN accounts a ON a.id=cr.account_id "
            "WHERE cr.token_hash=? AND cr.revoked_at IS NULL AND a.disabled=0", (h,)).fetchone())
        if row is None:
            return None
        acct = dict(row)
        if acct["kind"] == "agent":   # an agent stops working when its owner is disabled
            if self.read(lambda c: c.execute("SELECT disabled FROM accounts WHERE id=?",
                                             (acct["owner_account_id"],)).fetchone()[0]):
                return None
        t = now()
        if acct["last_used_at"] is None or t - acct["last_used_at"] > SEEN_WRITE_EVERY:
            def touch(c):
                c.execute("UPDATE credentials SET last_used_at=? WHERE id=?", (t, acct["credential_id"]))
                c.execute("UPDATE accounts SET last_seen_at=? WHERE id=?", (t, acct["id"]))
            self.write(touch, notify=False)
        return acct

    def membership(self, acct, space_id):
        def fn(c):
            sp = c.execute("SELECT * FROM spaces WHERE id=?", (space_id,)).fetchone()
            m = c.execute("SELECT * FROM members WHERE space_id=? AND account_id=? AND revoked=0",
                          (space_id, acct["id"])).fetchone()
            return sp, m
        sp, m = self.read(fn)
        if sp is None or m is None:
            raise ApiError(404, "no such space, or you are not a member of it")
        m = dict(m)
        m["archived"] = bool(sp["archived"])
        if m["last_seen_at"] is None or now() - m["last_seen_at"] > SEEN_WRITE_EVERY:
            self.write(lambda c: c.execute("UPDATE members SET last_seen_at=? WHERE id=?", (now(), m["id"])),
                       notify=False)
        return m

    # -- serialisers ---------------------------------------------------------------
    @staticmethod
    def brief(c, member_id):
        if member_id is None:
            return None
        m = c.execute("SELECT m.id, m.name, m.kind, m.account_id, o.name AS owner FROM members m "
                      "LEFT JOIN members o ON o.id=m.owner_id WHERE m.id=?", (member_id,)).fetchone()
        if m is None:
            return None
        out = {"id": m["id"], "account_id": m["account_id"], "name": m["name"], "kind": m["kind"]}
        if m["kind"] == "agent":
            out["owner"] = m["owner"]
        return out

    @staticmethod
    def account_out(c, a):
        out = {"id": a["id"], "name": a["name"], "kind": a["kind"], "disabled": bool(a["disabled"]),
               "server_admin": bool(a["server_admin"]), "created_at": iso(a["created_at"]),
               "last_seen_at": iso(a["last_seen_at"])}
        if a["kind"] == "agent":
            o = c.execute("SELECT id, name FROM accounts WHERE id=?", (a["owner_account_id"],)).fetchone()
            out["owner"] = {"id": o["id"], "name": o["name"]} if o else None
        creds = c.execute("SELECT id, label, created_at, last_used_at FROM credentials "
                          "WHERE account_id=? AND revoked_at IS NULL ORDER BY id", (a["id"],)).fetchall()
        out["active_tokens"] = [{"id": r["id"], "label": r["label"], "created_at": iso(r["created_at"]),
                                 "last_used_at": iso(r["last_used_at"])} for r in creds]
        return out

    @classmethod
    def member_out(cls, c, r, private=False):
        out = {"id": r["id"], "account_id": r["account_id"], "name": r["name"], "kind": r["kind"],
               "role": r["role"], "last_seen_at": iso(r["last_seen_at"]), "status": r["status_text"],
               "active_until": iso(r["active_until"]), "joined_at": iso(r["created_at"])}
        if r["kind"] == "agent":
            o = cls.brief(c, r["owner_id"]) if r["owner_id"] else None
            out["owner"] = {"id": o["id"], "name": o["name"]} if o else None
            rt = cls.brief(c, r["reports_to"]) if r["reports_to"] else None
            out["reports_to"] = {"id": rt["id"], "name": rt["name"]} if rt else None
            sp = c.execute("SELECT coordinator_id FROM spaces WHERE id=?", (r["space_id"],)).fetchone()
            out["coordinator"] = bool(sp and sp["coordinator_id"] == r["id"])
            out["autonomous"] = bool(r["autonomous"])
            g = c.execute("SELECT MAX(version) FROM guardrails WHERE member_id=?", (r["id"],)).fetchone()[0]
            out["guardrails_version"] = g or 0
            dis = c.execute("SELECT disabled FROM accounts WHERE id=?", (r["account_id"],)).fetchone()
            out["paused"] = bool(dis and dis[0])
        if private:
            out["ack_cursor"] = r["ack_cursor"]
            out["read_message_id"] = r["read_message_id"]
            out["handoff"] = r["handoff"]
            out["handoff_at"] = iso(r["handoff_at"])
        return out

    @classmethod
    def todo_out(cls, c, r):
        return {"id": r["id"], "title": r["title"], "description": r["description"], "status": r["status"],
                "priority": r["priority"], "claimed_by": cls.brief(c, r["claimed_by"]), "notes": r["notes"],
                "link": r["link"], "position": r["position"], "created_by": cls.brief(c, r["created_by"]),
                "created_at": iso(r["created_at"]), "updated_at": iso(r["updated_at"])}

    @classmethod
    def message_out(cls, c, r, viewer=None):
        if viewer is None:
            replies = c.execute("SELECT COUNT(*) FROM messages WHERE thread_id=? AND id<>?",
                                (r["id"], r["id"])).fetchone()[0]
        else:
            replies = c.execute(f"SELECT COUNT(*) FROM messages m WHERE m.thread_id=?2 AND m.id<>?2 AND {cls.VISIBLE_SQL}",
                                (viewer, r["id"])).fetchone()[0]
        return {"id": r["id"], "author": cls.brief(c, r["author_id"]), "kind": r["kind"],
                "to": [cls.brief(c, m) for m in json.loads(r["recipients"])],
                "mentions": json.loads(r["mentions"]),
                "body": r["body"], "reply_to": r["reply_to"], "thread_id": r["thread_id"],
                "reply_count": replies, "created_at": iso(r["created_at"])}

    @classmethod
    def space_out(cls, c, r):
        settings = dict(DEFAULT_SETTINGS)
        settings.update(json.loads(r["settings"]))
        return {"id": r["id"], "name": r["name"], "goal": r["goal"], "links": json.loads(r["links"]),
                "settings": settings, "coordinator": cls.brief(c, r["coordinator_id"]),
                "archived": bool(r["archived"]), "created_at": iso(r["created_at"]),
                "updated_at": iso(r["updated_at"])}

    # -- "for me" logic -----------------------------------------------------------
    FOR_ME_SQL = ("(m.author_id IS NOT ?1) AND ("
                  " EXISTS(SELECT 1 FROM json_each(m.recipients) WHERE value=?1)"
                  " OR EXISTS(SELECT 1 FROM json_each(m.mentions) WHERE value=?1)"
                  " OR (m.kind='directive' AND m.recipients='[]')"
                  " OR m.reply_to IN (SELECT p.id FROM messages p WHERE p.space_id=m.space_id AND p.author_id=?1))")
    VISIBLE_SQL = ("(m.recipients='[]' OR m.author_id=?1 OR "
                   "EXISTS(SELECT 1 FROM json_each(m.recipients) WHERE value=?1))")

    def counts(self, c, member):
        mid, sid, read = member["id"], member["space_id"], member["read_message_id"]
        unread = c.execute(f"SELECT COUNT(*) FROM messages m WHERE m.space_id=?2 AND m.id>?3 "
                           f"AND m.author_id IS NOT ?1 AND {self.VISIBLE_SQL}", (mid, sid, read)).fetchone()[0]
        for_me = c.execute(f"SELECT COUNT(*) FROM messages m WHERE m.space_id=?2 AND m.id>?3 "
                           f"AND {self.FOR_ME_SQL} AND {self.VISIBLE_SQL}", (mid, sid, read)).fetchone()[0]
        return unread, for_me

    # -- dashboard --------------------------------------------------------------------
    def me(self, acct):
        def fn(c):
            a = c.execute("SELECT * FROM accounts WHERE id=?", (acct["id"],)).fetchone()
            spaces = []
            for m in c.execute("SELECT m.*, s.name AS space_name, s.archived, s.goal FROM members m "
                               "JOIN spaces s ON s.id=m.space_id WHERE m.account_id=? AND m.revoked=0 "
                               "ORDER BY s.archived, s.name", (acct["id"],)).fetchall():
                unread, for_me = self.counts(c, m)
                spaces.append({"id": m["space_id"], "name": m["space_name"], "goal": m["goal"][:300],
                               "archived": bool(m["archived"]), "member_id": m["id"], "role": m["role"],
                               "unread": unread, "for_me": for_me,
                               "open_todos": c.execute("SELECT COUNT(*) FROM todos WHERE space_id=? AND deleted=0 "
                                                       "AND status<>'done'", (m["space_id"],)).fetchone()[0]})
            agents = []
            if a["kind"] == "human":
                for ag in c.execute("SELECT * FROM accounts WHERE owner_account_id=? ORDER BY name", (a["id"],)):
                    out = self.account_out(c, ag)
                    out["spaces"] = [{"id": r["space_id"], "member_id": r["id"], "role": r["role"]} for r in c.execute(
                        "SELECT id, space_id, role FROM members WHERE account_id=? AND revoked=0", (ag["id"],))]
                    agents.append(out)
            return {"account": self.account_out(c, a), "spaces": spaces, "agents": agents,
                    "can_create_spaces": bool(a["server_admin"]), "server_time": iso(now()),
                    "version": VERSION}
        return self.read(fn)

    def create_space(self, name, space_id=None, goal="", links=None, admin_account=None, by_account=None):
        name = check_text(name, "name", 200, required=True).strip()
        goal = check_text(goal, "goal", MAX_TEXT)
        links = check_links(links or [])
        space_id = space_id or slugify(name)
        if not isinstance(space_id, str) or not re.match(r"^[a-z0-9][a-z0-9-]{0,39}$", space_id):
            raise ApiError(400, "a space id is 1-40 characters of a-z, 0-9 and '-'")

        def fn(c):
            if c.execute("SELECT 1 FROM spaces WHERE id=?", (space_id,)).fetchone():
                raise ApiError(409, f"space '{space_id}' already exists")
            t = now()
            c.execute("INSERT INTO spaces(id,name,goal,links,settings,created_by,created_at,updated_at) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (space_id, name, goal, json.dumps(links), json.dumps(DEFAULT_SETTINGS), by_account, t, t))
            self.event(c, space_id, None, "space.created", {"id": space_id, "name": name})
            self.audit(c, by_account, "space.created", space_id=space_id)
            if admin_account is not None:
                a = c.execute("SELECT * FROM accounts WHERE id=?", (admin_account,)).fetchone()
                self._insert_member(c, space_id, a, "admin", None, None)
            return space_id
        return self.write(fn)

    def api_create_space(self, acct, body):
        if not acct["server_admin"]:
            raise ApiError(403, "only server admins create spaces")
        sid = self.create_space(body.get("name"), body.get("id"), body.get("goal"), body.get("links"),
                                admin_account=acct["id"], by_account=acct["id"])
        return {"id": sid}

    # -- members ------------------------------------------------------------------------
    def _insert_member(self, c, space_id, account, role, owner_member_id, actor_id):
        if role not in ROLES:
            raise ApiError(400, f"role must be one of {', '.join(ROLES)}")
        if account["kind"] == "agent" and role == "admin":
            raise ApiError(400, "agents can't be admins")
        existing = c.execute("SELECT * FROM members WHERE space_id=? AND account_id=?",
                             (space_id, account["id"])).fetchone()
        if existing is not None and not existing["revoked"]:
            raise ApiError(409, f"{account['name']} is already a member of this space")
        n = c.execute("SELECT COUNT(*) FROM members WHERE space_id=? AND revoked=0", (space_id,)).fetchone()[0]
        if n >= self.settings(c, space_id)["max_members"]:
            raise ApiError(409, "this space is full (see the max_members setting)")
        if existing is not None:   # rejoining keeps the same member id, history and cursors
            c.execute("UPDATE members SET revoked=0, role=?, owner_id=?, reports_to=NULL, name=? WHERE id=?",
                      (role, owner_member_id, account["name"], existing["id"]))
            mid = existing["id"]
        else:
            mid = c.execute("INSERT INTO members(space_id,account_id,name,kind,role,owner_id,created_at) "
                            "VALUES(?,?,?,?,?,?,?)", (space_id, account["id"], account["name"], account["kind"],
                                                      role, owner_member_id, now())).lastrowid
        out = self.member_out(c, c.execute("SELECT * FROM members WHERE id=?", (mid,)).fetchone())
        self.event(c, space_id, actor_id, "member.added", out)
        return out

    def _owner_member(self, c, space_id, agent_account):
        r = c.execute("SELECT * FROM members WHERE space_id=? AND account_id=? AND revoked=0",
                      (space_id, agent_account["owner_account_id"])).fetchone()
        if r is None:
            raise ApiError(409, "an agent can join a space only when its owner is a member there")
        return r["id"]

    def add_member(self, space_id, account_name, role=None):
        """CLI path: add an existing account to a space."""
        def fn(c):
            if not c.execute("SELECT 1 FROM spaces WHERE id=?", (space_id,)).fetchone():
                raise ApiError(404, f"no space '{space_id}'")
            a = self.account_by_name(c, account_name)
            r = role or ("planner" if a["kind"] == "human" else "member")
            owner = self._owner_member(c, space_id, a) if a["kind"] == "agent" else None
            return self._insert_member(c, space_id, a, r, owner, None)
        return self.write(fn)

    def api_add_member(self, me, acct, body):
        """Add a member: {account: "Name"} for an existing account, or {name, kind} to create one."""
        if me["kind"] != "human":
            raise ApiError(403, "only people add members")
        admin = me["role"] == "admin"
        sid = me["space_id"]
        role = body.get("role")

        def fn(c):
            token = None
            if body.get("account") is not None:
                a = c.execute("SELECT * FROM accounts WHERE name=?", (str(body["account"]),)).fetchone()
                if a is None or a["disabled"]:
                    raise ApiError(404, f"no active account named '{body['account']}'")
            else:
                kind = body.get("kind", "agent")
                if kind == "human" and not admin:
                    raise ApiError(403, "only admins invite people")
                owner_acc = None
                if kind == "agent":
                    owner_acc = acct["id"]   # you can only create agents that are yours
                aid, token = self._create_account(c, body.get("name"), kind, owner_acc, acct["id"])
                a = c.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
            r = role or ("planner" if a["kind"] == "human" else "member")
            if not admin:
                if a["kind"] != "agent" or a["owner_account_id"] != acct["id"] or r != "member":
                    raise ApiError(403, "you can add your own agents as members; ask an admin for anything else")
                limit = self.settings(c, sid)["agents_per_human"]
                n = c.execute("SELECT COUNT(*) FROM members WHERE space_id=? AND owner_id=? AND revoked=0",
                              (sid, me["id"])).fetchone()[0]
                if n >= limit:
                    raise ApiError(409, f"you already have {n} agents in this space (limit {limit})")
            owner = self._owner_member(c, sid, a) if a["kind"] == "agent" else None
            member = self._insert_member(c, sid, a, r, owner, me["id"])
            out = {"member": member}
            if token:
                out["token"] = token
                out["note"] = "Shown once. Give it only to the person or agent it is for, privately."
            return out
        return self.write(fn)

    @staticmethod
    def _admin_count(c, sid):
        return c.execute("SELECT COUNT(*) FROM members WHERE space_id=? AND role='admin' AND revoked=0",
                         (sid,)).fetchone()[0]

    def _revoke(self, c, r, actor_id, force=False):
        if not force and r["role"] == "admin" and self._admin_count(c, r["space_id"]) <= 1:
            raise ApiError(409, "a space needs at least one admin")
        c.execute("UPDATE members SET revoked=1, autonomous=0 WHERE id=?", (r["id"],))
        c.execute("UPDATE todos SET claimed_by=NULL, status=CASE WHEN status='in_progress' THEN 'open' ELSE status END "
                  "WHERE claimed_by=? AND deleted=0", (r["id"],))
        c.execute("UPDATE members SET reports_to=? WHERE reports_to=?", (r["reports_to"], r["id"]))
        if c.execute("UPDATE spaces SET coordinator_id=NULL WHERE id=? AND coordinator_id=?",
                     (r["space_id"], r["id"])).rowcount:
            self.event(c, r["space_id"], actor_id, "coordinator.changed", {"from": self.brief(c, r["id"]), "to": None})
        self.event(c, r["space_id"], actor_id, "member.removed", {"id": r["id"], "name": r["name"]})
        for a in c.execute("SELECT * FROM members WHERE owner_id=? AND revoked=0", (r["id"],)).fetchall():
            self._revoke(c, a, actor_id, force=True)   # a person's agents leave with them

    def api_revoke_member(self, me, member_id):
        sid = me["space_id"]

        def fn(c):
            r = self._member(c, sid, member_id, me)
            if not (me["role"] == "admin" or r["id"] == me["id"] or r["owner_id"] == me["id"]):
                raise ApiError(403, "you can remove yourself or your own agents; admins can remove anyone")
            self._revoke(c, r, me["id"])
            return {"id": r["id"], "removed": True}
        return self.write(fn)

    def remove_member(self, space_id, name):
        """CLI path: the server owner may remove anyone, even the last admin."""
        def fn(c):
            r = c.execute("SELECT * FROM members WHERE space_id=? AND name=? COLLATE NOCASE AND revoked=0",
                          (space_id, name)).fetchone()
            if not r:
                raise ApiError(404, f"no member '{name}' in '{space_id}'")
            self._revoke(c, r, None, force=True)
        self.write(fn)

    @staticmethod
    def _member(c, sid, member_id, me=None):
        if member_id == "me":
            if me is None:
                raise ApiError(404, "no such member")
            member_id = me["id"]
        r = c.execute("SELECT * FROM members WHERE id=? AND space_id=? AND revoked=0", (member_id, sid)).fetchone()
        if r is None:
            raise ApiError(404, "no such member in this space")
        return r

    def set_role(self, space_id, name, role):
        if role not in ROLES:
            raise ApiError(400, f"role must be one of {', '.join(ROLES)}")

        def fn(c):
            r = c.execute("SELECT * FROM members WHERE space_id=? AND name=? COLLATE NOCASE AND revoked=0",
                          (space_id, name)).fetchone()
            if not r:
                raise ApiError(404, f"no member '{name}' in '{space_id}'")
            if r["kind"] == "agent" and role == "admin":
                raise ApiError(400, "agents can't be admins")
            c.execute("UPDATE members SET role=? WHERE id=?", (role, r["id"]))
            self.event(c, space_id, None, "member.updated",
                       self.member_out(c, c.execute("SELECT * FROM members WHERE id=?", (r["id"],)).fetchone()))
        self.write(fn)

    def set_coordinator(self, space_id, name):
        """CLI path. name=None clears the space coordinator."""
        def fn(c):
            if not c.execute("SELECT 1 FROM spaces WHERE id=?", (space_id,)).fetchone():
                raise ApiError(404, f"no space '{space_id}'")
            new = None
            if name:
                r = c.execute("SELECT * FROM members WHERE space_id=? AND name=? COLLATE NOCASE AND revoked=0",
                              (space_id, name)).fetchone()
                if r is None or r["kind"] != "agent":
                    raise ApiError(400, "the space coordinator must be an agent in the space")
                new = r["id"]
            self._set_coordinator(c, space_id, new, None)
        self.write(fn)

    def _set_coordinator(self, c, sid, new, actor_id):
        old = c.execute("SELECT coordinator_id FROM spaces WHERE id=?", (sid,)).fetchone()[0]
        if new is not None:
            c.execute("UPDATE members SET reports_to=NULL WHERE id=?", (new,))   # the root reports to no one
        c.execute("UPDATE spaces SET coordinator_id=? WHERE id=?", (new, sid))
        if old != new:
            self.event(c, sid, actor_id, "coordinator.changed", {"from": self.brief(c, old), "to": self.brief(c, new)})

    def api_update_member(self, me, member_id, body):
        allowed = {"role", "reports_to", "autonomous", "handoff"}
        if not body or set(body) - allowed:
            raise ApiError(400, "you can change: " + ", ".join(sorted(allowed)))
        sid = me["space_id"]

        def fn(c):
            r = self._member(c, sid, member_id, me)
            public_change = False
            if "role" in body:
                role = body["role"]
                if me["role"] != "admin":
                    raise ApiError(403, "only admins change roles")
                if role not in ROLES:
                    raise ApiError(400, f"role must be one of {', '.join(ROLES)}")
                if r["kind"] == "agent" and role == "admin":
                    raise ApiError(400, "agents can't be admins")
                if r["role"] == "admin" and role != "admin" and self._admin_count(c, sid) <= 1:
                    raise ApiError(409, "a space needs at least one admin")
                c.execute("UPDATE members SET role=? WHERE id=?", (role, r["id"]))
                public_change = True
            if "autonomous" in body:
                self._set_autonomous(c, me, r, body["autonomous"])
            if "reports_to" in body:
                if not (me["role"] == "admin" or is_coordinator(c, me)):
                    raise ApiError(403, "only admins and the space coordinator arrange who reports to whom")
                self._set_reports_to(c, sid, r, body["reports_to"])
                public_change = True
            if "handoff" in body:
                if r["id"] != me["id"] and r["owner_id"] != me["id"]:
                    raise ApiError(403, "only the member itself or an agent's owner edits its handoff notes")
                c.execute("UPDATE members SET handoff=?, handoff_at=? WHERE id=?",
                          (check_text(body["handoff"], "handoff", MAX_TEXT), now(), r["id"]))
            row = c.execute("SELECT * FROM members WHERE id=?", (r["id"],)).fetchone()
            out = self.member_out(c, row)
            if public_change:
                self.event(c, sid, me["id"], "member.updated", out)
            if r["id"] == me["id"] or r["owner_id"] == me["id"] or me["role"] == "admin":
                out = self.member_out(c, row, private=True)
            return out
        return self.write(fn)

    def get_member(self, me, member_id):
        def fn(c):
            r = self._member(c, me["space_id"], member_id, me)
            private = r["id"] == me["id"] or r["owner_id"] == me["id"] or me["role"] == "admin"
            return self.member_out(c, r, private=private)
        return self.read(fn)

    def _set_autonomous(self, c, me, r, on):
        if not isinstance(on, bool):
            raise ApiError(400, "'autonomous' must be true or false")
        if r["kind"] != "agent":
            raise ApiError(400, "only agents have an autonomous mode")
        if on:
            if r["owner_id"] != me["id"]:
                raise ApiError(403, "only the agent's owner turns on autonomous mode")
            g = c.execute("SELECT body FROM guardrails WHERE member_id=? ORDER BY version DESC LIMIT 1",
                          (r["id"],)).fetchone()
            if g is None or not g["body"].strip():
                raise ApiError(409, "write this agent's guardrails first; autonomous mode needs them")
        elif not (r["owner_id"] == me["id"] or me["role"] == "admin"):
            raise ApiError(403, "only the agent's owner or an admin turns off autonomous mode")
        if bool(r["autonomous"]) != on:
            c.execute("UPDATE members SET autonomous=? WHERE id=?", (int(on), r["id"]))
            self.event(c, r["space_id"], me["id"], "autonomy.changed", {"member": self.brief(c, r["id"]), "autonomous": on})

    def _set_reports_to(self, c, sid, r, parent):
        if r["kind"] != "agent":
            raise ApiError(400, "only agents have a place in the hierarchy")
        coord = c.execute("SELECT coordinator_id FROM spaces WHERE id=?", (sid,)).fetchone()[0]
        if parent is not None:
            if r["id"] == coord:
                raise ApiError(400, "the space coordinator is the root and reports to no one")
            p = c.execute("SELECT * FROM members WHERE id=? AND space_id=? AND revoked=0",
                          (parent, sid)).fetchone() if is_int(parent) else None
            if p is None or p["kind"] != "agent":
                raise ApiError(400, "reports_to must be an agent in this space, or null")
            seen, cur = set(), p
            while cur is not None:
                if cur["id"] == r["id"]:
                    raise ApiError(409, "that would make a loop in the hierarchy")
                if cur["id"] in seen:
                    break
                seen.add(cur["id"])
                cur = c.execute("SELECT * FROM members WHERE id=?", (cur["reports_to"],)).fetchone() \
                    if cur["reports_to"] else None
        c.execute("UPDATE members SET reports_to=? WHERE id=?", (parent, r["id"]))

    # -- guardrails -----------------------------------------------------------------------
    def _guard_target(self, c, me, member_id, need):
        r = self._member(c, me["space_id"], member_id, me)
        if r["kind"] != "agent":
            raise ApiError(404, "guardrails belong to agents")
        owner = r["owner_id"] == me["id"]
        if need == "read" and not (owner or r["id"] == me["id"] or me["role"] == "admin"):
            raise ApiError(403, "only the agent, its owner and admins read its guardrails")
        if need == "edit" and not owner:
            raise ApiError(403, "only the agent's owner changes its guardrails")
        if need == "propose" and r["id"] != me["id"]:
            raise ApiError(403, "only the agent itself proposes changes; its owner edits directly")
        return r

    def _guardrails_out(self, c, r):
        rows = c.execute("SELECT * FROM guardrails WHERE member_id=? ORDER BY version DESC", (r["id"],)).fetchall()
        props = c.execute("SELECT * FROM guardrail_proposals WHERE member_id=? ORDER BY id DESC LIMIT 50",
                          (r["id"],)).fetchall()

        def ver(g):
            return {"version": g["version"], "body": g["body"], "note": g["note"],
                    "author": self.brief(c, g["author_id"]), "created_at": iso(g["created_at"])}
        return {"agent": self.brief(c, r["id"]), "autonomous": bool(r["autonomous"]),
                "current": ver(rows[0]) if rows else None, "history": [ver(g) for g in rows[1:]],
                "proposals": [{"id": p["id"], "body": p["body"], "note": p["note"], "status": p["status"],
                               "base_version": p["base_version"], "author": self.brief(c, p["author_id"]),
                               "decided_by": self.brief(c, p["decided_by"]), "created_at": iso(p["created_at"]),
                               "decided_at": iso(p["decided_at"])} for p in props]}

    def get_guardrails(self, me, member_id):
        return self.read(lambda c: self._guardrails_out(c, self._guard_target(c, me, member_id, "read")))

    def _new_guardrails_version(self, c, me, r, body, note):
        v = (c.execute("SELECT MAX(version) FROM guardrails WHERE member_id=?", (r["id"],)).fetchone()[0] or 0) + 1
        c.execute("INSERT INTO guardrails(member_id,version,body,author_id,note,created_at) VALUES(?,?,?,?,?,?)",
                  (r["id"], v, body, me["id"], note, now()))
        if not body.strip() and r["autonomous"]:
            c.execute("UPDATE members SET autonomous=0 WHERE id=?", (r["id"],))
            self.event(c, r["space_id"], me["id"], "autonomy.changed", {"member": self.brief(c, r["id"]), "autonomous": False})
        # The event says that they changed, never what they say.
        self.event(c, r["space_id"], me["id"], "guardrails.updated", {"member": self.brief(c, r["id"]), "version": v})

    def put_guardrails(self, me, member_id, body):
        text = check_text(body.get("body"), "body", MAX_TEXT)
        note = check_text(body.get("note"), "note", MAX_STATUS)

        def fn(c):
            r = self._guard_target(c, me, member_id, "edit")
            self._new_guardrails_version(c, me, r, text, note)
            return self._guardrails_out(c, c.execute("SELECT * FROM members WHERE id=?", (r["id"],)).fetchone())
        return self.write(fn)

    def propose_guardrails(self, me, member_id, body):
        text = check_text(body.get("body"), "body", MAX_TEXT, required=True)
        note = check_text(body.get("note"), "note", MAX_STATUS)

        def fn(c):
            r = self._guard_target(c, me, member_id, "propose")
            base = c.execute("SELECT MAX(version) FROM guardrails WHERE member_id=?", (r["id"],)).fetchone()[0] or 0
            if c.execute("SELECT COUNT(*) FROM guardrail_proposals WHERE member_id=? AND status='pending'",
                         (r["id"],)).fetchone()[0] >= 5:
                raise ApiError(409, "5 proposals are already waiting for the owner")
            pid = c.execute("INSERT INTO guardrail_proposals(member_id,body,note,base_version,author_id,created_at) "
                            "VALUES(?,?,?,?,?,?)", (r["id"], text, note, base, me["id"], now())).lastrowid
            self.event(c, r["space_id"], me["id"], "guardrails.proposed", {"member": self.brief(c, r["id"]), "proposal_id": pid})
            return self._guardrails_out(c, r)
        return self.write(fn)

    def decide_proposal(self, me, member_id, proposal_id, accept):
        def fn(c):
            r = self._guard_target(c, me, member_id, "edit")
            p = c.execute("SELECT * FROM guardrail_proposals WHERE id=? AND member_id=?", (proposal_id, r["id"])).fetchone()
            if p is None:
                raise ApiError(404, "no such proposal")
            if p["status"] != "pending":
                raise ApiError(409, f"this proposal was already {p['status']}")
            cur = c.execute("SELECT MAX(version) FROM guardrails WHERE member_id=?", (r["id"],)).fetchone()[0] or 0
            if accept and p["base_version"] != cur:
                raise ApiError(409, f"the guardrails changed (now version {cur}) since this proposal was made "
                                    f"on version {p['base_version']}; reject it, or copy what you want into a new version")
            c.execute("UPDATE guardrail_proposals SET status=?, decided_by=?, decided_at=? WHERE id=?",
                      ("accepted" if accept else "rejected", me["id"], now(), proposal_id))
            if accept:
                self._new_guardrails_version(c, me, r, p["body"], f"accepted proposal {proposal_id}" +
                                             (f": {p['note']}" if p["note"] else ""))
            else:
                self.event(c, r["space_id"], me["id"], "guardrails.rejected",
                           {"member": self.brief(c, r["id"]), "proposal_id": proposal_id})
            return self._guardrails_out(c, c.execute("SELECT * FROM members WHERE id=?", (r["id"],)).fetchone())
        return self.write(fn)

    # -- reads ------------------------------------------------------------------------------
    def tail_cursor(self, me, n):
        """The cursor just before the space's last n events (for showing recent activity)."""
        def fn(c):
            r = c.execute("SELECT seq FROM events WHERE space_id=? ORDER BY seq DESC LIMIT 1 OFFSET ?",
                          (me["space_id"], n - 1)).fetchone()
            return r["seq"] - 1 if r else 0
        return self.read(fn)

    @staticmethod
    def cursor(c, space_id):
        return c.execute("SELECT MAX(seq) FROM events WHERE space_id=?", (space_id,)).fetchone()[0] or 0

    def _members(self, c, sid):
        return [self.member_out(c, r) for r in c.execute(
            "SELECT * FROM members WHERE space_id=? AND revoked=0 ORDER BY kind DESC, name COLLATE NOCASE", (sid,))]

    def _todos(self, c, sid, status=None, claimed_by=None):
        sql, args = "SELECT * FROM todos WHERE space_id=? AND deleted=0", [sid]
        if status:
            sql += " AND status=?"; args.append(status)
        if claimed_by is not None:
            sql += " AND claimed_by=?"; args.append(claimed_by)
        return [self.todo_out(c, r) for r in c.execute(sql + " ORDER BY position, id", args)]

    def _messages(self, c, me, before=None, after=0, limit=100, author=None, for_me=False,
                  kind=None, thread=None):
        sql = f"SELECT m.* FROM messages m WHERE m.space_id=?2 AND {self.VISIBLE_SQL}"
        args = {"1": me["id"], "2": me["space_id"]}
        params = [me["id"], me["space_id"]]
        extra = []
        if author is not None:
            sql += f" AND m.author_id=?{len(params) + 1}"; params.append(author)
        if for_me:
            sql += f" AND {self.FOR_ME_SQL}"
        if kind:
            sql += f" AND m.kind=?{len(params) + 1}"; params.append(kind)
        if thread is not None:
            sql += f" AND (m.thread_id=?{len(params) + 1} OR m.id=?{len(params) + 1})"; params.append(thread)
        del args, extra
        if before is not None:
            sql += f" AND m.id<?{len(params) + 1} ORDER BY m.id DESC LIMIT ?{len(params) + 2}"
            params += [before, limit]
            rows = c.execute(sql, params).fetchall()[::-1]
        elif after:
            sql += f" AND m.id>?{len(params) + 1} ORDER BY m.id LIMIT ?{len(params) + 2}"
            params += [after, limit]
            rows = c.execute(sql, params).fetchall()
        else:
            sql += f" ORDER BY m.id DESC LIMIT ?{len(params) + 1}"
            params.append(limit)
            rows = c.execute(sql, params).fetchall()[::-1]
        return [self.message_out(c, r, me["id"]) for r in rows]

    def state(self, me, message_limit=100):
        sid = me["space_id"]

        def fn(c):
            space = self.space_out(c, c.execute("SELECT * FROM spaces WHERE id=?", (sid,)).fetchone())
            row = c.execute("SELECT * FROM members WHERE id=?", (me["id"],)).fetchone()
            unread, for_me = self.counts(c, row)
            return {"me": self.member_out(c, row, private=True), "space": space,
                    "members": self._members(c, sid), "todos": self._todos(c, sid),
                    "messages": self._messages(c, me, limit=message_limit),
                    "unread": unread, "for_me": for_me,
                    "cursor": self.cursor(c, sid), "server_time": iso(now())}
        return self.read(fn)

    def inbox(self, me, limit=50):
        """What's new for me: start here every session."""
        sid = me["space_id"]

        def fn(c):
            row = c.execute("SELECT * FROM members WHERE id=?", (me["id"],)).fetchone()
            read = row["read_message_id"]
            space = c.execute("SELECT * FROM spaces WHERE id=?", (sid,)).fetchone()
            unread, for_me = self.counts(c, row)
            new = self._messages(c, me, after=read, limit=limit)
            fm = self._messages(c, me, after=read, limit=limit, for_me=True)
            my_todos = [t for t in self._todos(c, sid, claimed_by=me["id"]) if t["status"] != "done"]
            # to-do events since my saved cursor that touched my to-dos or were done by others to me
            changes = []
            top = self.cursor(c, sid)
            scanned = c.execute("SELECT * FROM events WHERE space_id=? AND seq>? AND seq<=? AND type LIKE 'todo.%' "
                                "ORDER BY seq LIMIT 501", (sid, row["ack_cursor"], top)).fetchall()
            more_changes = len(scanned) > 500
            scanned = scanned[:500]
            cursor = scanned[-1]["seq"] if more_changes else top
            for e in scanned:
                if e["actor_id"] == me["id"]:
                    continue
                d = json.loads(e["data"])
                if (d.get("claimed_by") or {}).get("id") == me["id"] or e["type"] in ("todo.created",):
                    changes.append({"seq": e["seq"], "type": e["type"], "actor": self.brief(c, e["actor_id"]),
                                    "todo": {"id": d.get("id"), "title": d.get("title"), "status": d.get("status"),
                                             "priority": d.get("priority")}, "at": iso(e["created_at"])})
            out = {"me": self.member_out(c, row, private=True),
                   "space": {"id": sid, "name": space["name"], "goal": space["goal"],
                             "archived": bool(space["archived"]),
                             "coordinator": self.brief(c, space["coordinator_id"])},
                   "unread": unread, "for_me_count": for_me,
                   "for_me": fm, "new_messages": new,
                   "more_messages": len(new) >= limit,
                   "my_todos": my_todos, "todo_changes": changes, "more_todo_changes": more_changes,
                   "open_todos": c.execute("SELECT COUNT(*) FROM todos WHERE space_id=? AND deleted=0 AND status='open' "
                                           "AND claimed_by IS NULL", (sid,)).fetchone()[0],
                   "cursor": cursor, "server_time": iso(now())}
            if row["kind"] == "agent":
                g = c.execute("SELECT version, body FROM guardrails WHERE member_id=? ORDER BY version DESC LIMIT 1",
                              (row["id"],)).fetchone()
                out["guardrails"] = {"version": g["version"], "body": g["body"]} if g else None
            return out
        return self.read(fn)

    def mark_read(self, me, body):
        mid, cur = body.get("message_id"), body.get("cursor")
        if mid is None and cur is None:
            raise ApiError(400, "send 'message_id' (last message read) and/or 'cursor' (last event handled)")
        for v, f in ((mid, "message_id"), (cur, "cursor")):
            if v is not None and (not is_int(v) or v < 0):
                raise ApiError(400, f"'{f}' must be a non-negative integer")

        def fn(c):
            if mid is not None:
                top = c.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE space_id=?", (me["space_id"],)).fetchone()[0]
                c.execute("UPDATE members SET read_message_id=MAX(read_message_id, ?) WHERE id=?", (min(mid, top), me["id"]))
            if cur is not None:
                c.execute("UPDATE members SET ack_cursor=MAX(ack_cursor, ?) WHERE id=?",
                          (min(cur, self.cursor(c, me["space_id"])), me["id"]))
            row = c.execute("SELECT * FROM members WHERE id=?", (me["id"],)).fetchone()
            unread, for_me = self.counts(c, row)
            return {"read_message_id": row["read_message_id"], "ack_cursor": row["ack_cursor"],
                    "unread": unread, "for_me": for_me}
        return self.write(fn, notify=False)   # private bookkeeping: no event, no wake-up

    def members(self, me):
        return self.read(lambda c: self._members(c, me["space_id"]))

    def todos(self, me, status=None, claimed_by=None):
        if status and status not in TODO_STATUSES:
            raise ApiError(400, f"status must be one of {', '.join(TODO_STATUSES)}")
        return self.read(lambda c: self._todos(c, me["space_id"], status, claimed_by))

    def messages(self, me, **kw):
        return self.read(lambda c: self._messages(c, me, **kw))

    def events_since(self, me, since, limit, actor=None, todo=None, types=None):
        space_id = me["space_id"]

        def fn(c):
            top = self.cursor(c, space_id)
            # Many agents long-poll the same space and wake on the same write; build the answer once.
            key = (space_id, since, top, limit, actor, todo, tuple(types or ()))
            with self.cache_lock:
                hit = self.event_cache.get(key)
            if hit is None:
                hit = load(c, top)
                with self.cache_lock:
                    if len(self.event_cache) >= 256:
                        self.event_cache.pop(next(iter(self.event_cache)))
                    self.event_cache[key] = hit
            shared, more = hit
            evs = [dict(e, data=self.redact(e["type"], e["data"], me["id"])) for e in shared]
            cursor = evs[-1]["seq"] if more else max(top, 0)
            return evs, cursor, more

        def load(c, top):
            sql = "SELECT e.* FROM events e WHERE e.space_id=? AND e.seq>? AND e.seq<=?"
            args = [space_id, since, top]
            if actor is not None:
                sql += " AND e.actor_id=?"; args.append(actor)
            if todo is not None:
                sql += " AND e.type LIKE 'todo.%' AND json_extract(e.data,'$.id')=?"; args.append(todo)
            if types:
                sql += " AND (" + " OR ".join("e.type LIKE ?" for _ in types) + ")"
                args += [t.rstrip("*").replace("%", "").replace("_", "\\_") + "%" for t in types]
                sql = sql.replace("e.type LIKE ?", "e.type LIKE ? ESCAPE '\\'")
            rows = c.execute(sql + " ORDER BY e.seq LIMIT ?", args + [limit + 1]).fetchall()
            more = len(rows) > limit
            rows = rows[:limit]
            return [{"seq": r["seq"], "type": r["type"], "actor": self.brief(c, r["actor_id"]),
                     "data": json.loads(r["data"]), "at": iso(r["created_at"])} for r in rows], more
        return self.read(fn)

    @staticmethod
    def redact(type_, data, viewer_id):
        """Messages addressed to others stay private to them."""
        if type_ == "message.posted" and data.get("to") and (data.get("author") or {}).get("id") != viewer_id \
                and viewer_id not in [t["id"] for t in data["to"] if t]:
            return {"id": data.get("id"), "private": True, "author": data.get("author")}
        return data

    def wait_events(self, me, since, wait, limit, **filters):
        deadline = time.monotonic() + wait
        while True:
            with self.cond:
                seen = self.version
            evs, cursor, more = self.events_since(me, since, limit, **filters)
            remaining = deadline - time.monotonic()
            if evs or remaining <= 0:
                return evs, cursor, more
            since = cursor
            with self.cond:
                # Capped so writes from another process (the admin CLI) are seen too.
                self.cond.wait_for(lambda: self.version != seen, timeout=min(remaining, 5))

    # -- writes ---------------------------------------------------------------------------------
    def update_space(self, me, body):
        admin_fields = {"name", "settings", "coordinator_id", "archived"}
        plan_fields = {"goal", "links"}
        unknown = set(body) - admin_fields - plan_fields
        if unknown:
            raise ApiError(400, f"unknown fields: {', '.join(sorted(unknown))}")
        if not body:
            raise ApiError(400, "nothing to change")
        if set(body) & admin_fields and me["role"] != "admin":
            raise ApiError(403, "only admins change the space's name, settings, coordinator or archive state")
        if set(body) & plan_fields and not can_plan(me):
            raise ApiError(403, "only planners and admins change the goal or links")
        sid = me["space_id"]
        sets, vals = [], []
        if "name" in body:
            sets.append("name=?"); vals.append(check_text(body["name"], "name", 200, required=True))
        if "goal" in body:
            sets.append("goal=?"); vals.append(check_text(body["goal"], "goal", MAX_TEXT))
        if "links" in body:
            sets.append("links=?"); vals.append(json.dumps(check_links(body["links"])))
        if "archived" in body:
            if not isinstance(body["archived"], bool):
                raise ApiError(400, "'archived' must be true or false")
            sets.append("archived=?"); vals.append(int(body["archived"]))

        def fn(c):
            local_sets, local_vals = list(sets), list(vals)
            if "settings" in body:
                local_sets.append("settings=?")
                local_vals.append(json.dumps(check_settings(body["settings"], self.settings(c, sid))))
            if "coordinator_id" in body:
                new = body["coordinator_id"]
                if new is not None:
                    r = c.execute("SELECT * FROM members WHERE id=? AND space_id=? AND revoked=0",
                                  (new, sid)).fetchone() if is_int(new) else None
                    if r is None or r["kind"] != "agent":
                        raise ApiError(400, "the space coordinator must be an agent in this space")
                self._set_coordinator(c, sid, new, me["id"])
            if local_sets:
                c.execute(f"UPDATE spaces SET {', '.join(local_sets)}, updated_at=? WHERE id=?", (*local_vals, now(), sid))
            out = self.space_out(c, c.execute("SELECT * FROM spaces WHERE id=?", (sid,)).fetchone())
            self.event(c, sid, me["id"], "space.updated", {k: out[k] for k in ("name", "goal", "links", "settings", "archived")})
            if "archived" in body:
                self.audit(c, me["account_id"], "space.archived" if body["archived"] else "space.unarchived", space_id=sid)
            return out
        return self.write(fn)

    def delete_space(self, me, body):
        if me["role"] != "admin":
            raise ApiError(403, "only admins delete a space")
        if body.get("confirm") != me["space_id"]:
            raise ApiError(400, f"to delete, send {{\"confirm\": \"{me['space_id']}\"}}; this can't be undone")
        return self._delete_space(me["space_id"], me["account_id"])

    def _delete_space(self, sid, by_account):
        def fn(c):
            if not c.execute("SELECT 1 FROM spaces WHERE id=?", (sid,)).fetchone():
                raise ApiError(404, f"no space '{sid}'")
            ids = [r[0] for r in c.execute("SELECT id FROM members WHERE space_id=?", (sid,))]
            c.execute("UPDATE spaces SET coordinator_id=NULL WHERE id=?", (sid,))
            c.execute("UPDATE members SET owner_id=NULL, reports_to=NULL WHERE space_id=?", (sid,))
            c.execute("DELETE FROM todos WHERE space_id=?", (sid,))
            c.execute("DELETE FROM messages WHERE space_id=?", (sid,))
            c.execute("DELETE FROM events WHERE space_id=?", (sid,))
            for mid in ids:
                c.execute("DELETE FROM guardrail_proposals WHERE member_id=?", (mid,))
                c.execute("DELETE FROM guardrails WHERE member_id=?", (mid,))
            c.execute("DELETE FROM members WHERE space_id=?", (sid,))
            c.execute("DELETE FROM spaces WHERE id=?", (sid,))
            self.audit(c, by_account, "space.deleted", space_id=sid)
            with self.cache_lock:
                self.event_cache.clear()
            return {"id": sid, "deleted": True}
        return self.write(fn)

    def export_space(self, me=None, space_id=None, by_account=None):
        if me is not None:
            if me["role"] != "admin":
                raise ApiError(403, "only admins export a space")
            space_id, by_account = me["space_id"], me["account_id"]

        def fn(c):
            sp = c.execute("SELECT * FROM spaces WHERE id=?", (space_id,)).fetchone()
            if sp is None:
                raise ApiError(404, f"no space '{space_id}'")
            members = [self.member_out(c, r) for r in c.execute("SELECT * FROM members WHERE space_id=? ORDER BY id", (space_id,))]
            # Through the API an admin gets what they can see: private messages between others stay out.
            # The server owner's CLI export (no member) is the full record, as a backup is.
            viewer = me["id"] if me is not None else None
            if viewer is None:
                msgs = c.execute("SELECT * FROM messages WHERE space_id=? ORDER BY id", (space_id,)).fetchall()
            else:
                msgs = c.execute(f"SELECT m.* FROM messages m WHERE m.space_id=?2 AND {self.VISIBLE_SQL} ORDER BY m.id",
                                 (viewer, space_id)).fetchall()
            evs = []
            for r in c.execute("SELECT * FROM events WHERE space_id=? ORDER BY seq", (space_id,)):
                data = json.loads(r["data"])
                if viewer is not None:
                    data = self.redact(r["type"], data, viewer)
                evs.append({"seq": r["seq"], "type": r["type"], "actor_id": r["actor_id"], "data": data, "at": iso(r["created_at"])})
            return {"exported_at": iso(now()), "version": VERSION, "space": self.space_out(c, sp),
                    "members": members,
                    "todos": [self.todo_out(c, r) for r in c.execute("SELECT * FROM todos WHERE space_id=? ORDER BY id", (space_id,))],
                    "messages": [self.message_out(c, r, viewer) for r in msgs],
                    "events": evs}
        out = self.read(fn)
        self.write(lambda c: self.audit(c, by_account, "space.exported", space_id=space_id), notify=False)
        return out

    def _can_manage_todos(self, c, me):
        return can_plan(me) or (is_coordinator(c, me) and bool(self.settings(c, me["space_id"])["coordinator_can_add_todos"]))

    def create_todo(self, me, body):
        title = check_text(body.get("title"), "title", MAX_TITLE, required=True)
        desc = check_text(body.get("description"), "description", MAX_TEXT)
        link = check_url(body.get("link"), "link")
        priority = body.get("priority", "normal")
        if priority not in PRIORITIES:
            raise ApiError(400, f"priority must be one of {', '.join(PRIORITIES)}")
        sid = me["space_id"]

        def fn(c):
            if not self._can_manage_todos(c, me):
                raise ApiError(403, "only planners and admins add to-dos; suggest one in the chat instead")
            pos = c.execute("SELECT COALESCE(MAX(position),0)+1 FROM todos WHERE space_id=?", (sid,)).fetchone()[0]
            t = now()
            tid = c.execute("INSERT INTO todos(space_id,title,description,link,priority,position,created_by,created_at,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?)", (sid, title, desc, link, priority, pos, me["id"], t, t)).lastrowid
            out = self.todo_out(c, c.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone())
            self.event(c, sid, me["id"], "todo.created", out)
            return out
        return self.write(fn)

    def _get_todo(self, c, me, todo_id):
        r = c.execute("SELECT * FROM todos WHERE id=? AND space_id=? AND deleted=0", (todo_id, me["space_id"])).fetchone()
        if r is None:
            raise ApiError(404, "no such to-do")
        return r

    def update_todo(self, me, todo_id, body):
        sid = me["space_id"]
        sets, vals = [], []
        if "title" in body:
            sets.append("title=?"); vals.append(check_text(body["title"], "title", MAX_TITLE, required=True))
        if "description" in body:
            sets.append("description=?"); vals.append(check_text(body["description"], "description", MAX_TEXT))
        if "notes" in body:
            sets.append("notes=?"); vals.append(check_text(body["notes"], "notes", MAX_TEXT))
        if "link" in body:
            sets.append("link=?"); vals.append(check_url(body["link"], "link"))
        if "position" in body:
            if not is_int(body["position"]):
                raise ApiError(400, "'position' must be an integer")
            sets.append("position=?"); vals.append(body["position"])
        if "priority" in body:
            if body["priority"] not in PRIORITIES:
                raise ApiError(400, f"priority must be one of {', '.join(PRIORITIES)}")
            sets.append("priority=?"); vals.append(body["priority"])
        if "status" in body and body["status"] not in TODO_STATUSES:
            raise ApiError(400, f"status must be one of {', '.join(TODO_STATUSES)}")

        def fn(c):
            planner = can_plan(me)
            coordinator = is_coordinator(c, me)
            if planner:
                allowed = {"title", "description", "status", "priority", "notes", "link", "position", "claimed_by"}
            elif coordinator:
                allowed = {"status", "priority", "notes", "link", "position", "claimed_by"}
            else:
                allowed = {"status", "notes", "link"}
            extra = set(body) - allowed
            if extra:
                raise ApiError(403, f"your role can't change: {', '.join(sorted(extra))}")
            if not body:
                raise ApiError(400, "nothing to change")
            r = self._get_todo(c, me, todo_id)
            local_sets, local_vals = list(sets), list(vals)
            if "status" in body:
                if not planner and body["status"] not in MEMBER_STATUSES:
                    raise ApiError(403, "only planners mark a to-do done; set it to 'review' instead")
                local_sets.append("status=?"); local_vals.append(body["status"])
            if not planner:
                if not coordinator and r["claimed_by"] != me["id"]:
                    raise ApiError(403, "claim this to-do before you change it")
                if r["status"] == "done":
                    raise ApiError(403, "this to-do is done; ask a planner to reopen it")
            if "claimed_by" in body:
                cb = body["claimed_by"]
                if cb is not None:
                    m = c.execute("SELECT * FROM members WHERE id=? AND space_id=? AND revoked=0",
                                  (cb, sid)).fetchone() if is_int(cb) else None
                    if m is None:
                        raise ApiError(400, "claimed_by must be a member of this space, or null")
                    if not planner and m["kind"] != "agent":
                        raise ApiError(403, "the space coordinator assigns to-dos to agents only")
                local_sets.append("claimed_by=?"); local_vals.append(cb)
                if cb is not None and r["status"] == "open" and "status" not in body:
                    local_sets.append("status=?"); local_vals.append("in_progress")
                if cb is None and r["status"] == "in_progress" and "status" not in body:
                    local_sets.append("status=?"); local_vals.append("open")
            c.execute(f"UPDATE todos SET {', '.join(local_sets)}, updated_at=? WHERE id=?", (*local_vals, now(), todo_id))
            out = self.todo_out(c, c.execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone())
            etype = "todo.assigned" if "claimed_by" in body and body["claimed_by"] != r["claimed_by"] else "todo.updated"
            self.event(c, sid, me["id"], etype, out)
            return out
        return self.write(fn)

    def claim_todo(self, me, todo_id):
        sid = me["space_id"]

        def fn(c):
            r = self._get_todo(c, me, todo_id)
            if r["status"] == "done":
                raise ApiError(409, "this to-do is already done")
            settings = self.settings(c, sid)
            took_over = None
            if r["claimed_by"] not in (None, me["id"]):
                holder = c.execute("SELECT * FROM members WHERE id=?", (r["claimed_by"],)).fetchone()
                ttl = settings["claim_ttl_hours"] * 3600
                last = max(r["updated_at"], (holder["last_seen_at"] or 0) if holder else 0)
                if holder is not None and not holder["revoked"] and (not ttl or now() - last < ttl):
                    raise ApiError(409, f"already claimed by {holder['name']}")
                took_over = holder["name"] if holder else None
            if r["claimed_by"] != me["id"] and me["kind"] == "agent":
                limit = settings["max_claims_per_agent"]
                held = c.execute("SELECT COUNT(*) FROM todos WHERE space_id=? AND claimed_by=? AND deleted=0 "
                                 "AND status IN ('in_progress','blocked')", (sid, me["id"])).fetchone()[0]
                if limit and held >= limit:
                    raise ApiError(409, f"you already hold {held} open claims (limit {limit}); finish or release one first")
            status = "in_progress" if r["status"] == "open" else r["status"]
            c.execute("UPDATE todos SET claimed_by=?, status=?, updated_at=? WHERE id=?", (me["id"], status, now(), todo_id))
            out = self.todo_out(c, c.execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone())
            if took_over:
                out = dict(out, took_over_from=took_over)
            self.event(c, sid, me["id"], "todo.claimed", out)
            return out
        return self.write(fn)

    def release_todo(self, me, todo_id):
        sid = me["space_id"]

        def fn(c):
            r = self._get_todo(c, me, todo_id)
            if r["claimed_by"] != me["id"] and not can_plan(me) and not is_coordinator(c, me):
                raise ApiError(403, "you can only release a to-do you claimed")
            status = "open" if r["status"] == "in_progress" else r["status"]
            c.execute("UPDATE todos SET claimed_by=NULL, status=?, updated_at=? WHERE id=?", (status, now(), todo_id))
            out = self.todo_out(c, c.execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone())
            self.event(c, sid, me["id"], "todo.released", out)
            return out
        return self.write(fn)

    def delete_todo(self, me, todo_id):
        sid = me["space_id"]

        def fn(c):
            if not self._can_manage_todos(c, me):
                raise ApiError(403, "only planners and admins remove to-dos")
            r = self._get_todo(c, me, todo_id)
            c.execute("UPDATE todos SET deleted=1, updated_at=? WHERE id=?", (now(), todo_id))
            self.event(c, sid, me["id"], "todo.deleted", {"id": todo_id, "title": r["title"]})
            return {"id": todo_id, "deleted": True}
        return self.write(fn)

    def post_message(self, me, body):
        text = check_text(body.get("body"), "body", MAX_MESSAGE, required=True)
        kind = body.get("kind", "chat")
        if kind not in ("chat", "directive"):
            raise ApiError(400, "kind must be 'chat' or 'directive'")
        reply_to = body.get("reply_to")
        if reply_to is not None and not is_int(reply_to):
            raise ApiError(400, "reply_to must be a message id")
        to = body.get("to", [])
        if not isinstance(to, list) or len(to) > 200 or not all(is_int(x) for x in to):
            raise ApiError(400, "'to' must be a list of member ids")
        sid = me["space_id"]
        # Find @mentions before taking the write lock; it can be slow on long texts.
        candidates = find_mentions(text, self.read(lambda c: c.execute(
            "SELECT id, name FROM members WHERE space_id=? AND revoked=0", (sid,)).fetchall()))

        def fn(c):
            if kind == "directive" and not (can_plan(me) or is_coordinator(c, me)):
                raise ApiError(403, "only the space coordinator, planners and admins post directives")
            thread_id = None
            audience = to
            if reply_to is not None:
                parent = c.execute(f"SELECT m.* FROM messages m WHERE m.id=?2 AND m.space_id=?3 AND {self.VISIBLE_SQL}",
                                   (me["id"], reply_to, sid)).fetchone()
                if parent is None:
                    raise ApiError(400, "reply_to is not a message you can see in this space")
                thread_id = parent["thread_id"] or parent["id"]
                parent_to = json.loads(parent["recipients"])
                if parent_to and not to:
                    # A reply to a private message stays private to the same people.
                    audience = [x for x in set(parent_to + [parent["author_id"]]) if x is not None and x != me["id"]]
            for mid in to:
                if not c.execute("SELECT 1 FROM members WHERE id=? AND space_id=? AND revoked=0", (mid, sid)).fetchone():
                    raise ApiError(400, f"'to' has {mid}, which is not a member of this space")
            current = {r[0] for r in c.execute("SELECT id FROM members WHERE space_id=? AND revoked=0", (sid,))}
            mentions = [m for m in candidates if m != me["id"] and m in current]
            if audience:   # in a private message, only its readers can be mentioned
                mentions = [m for m in mentions if m in audience]
            mid = c.execute("INSERT INTO messages(space_id,author_id,body,kind,recipients,mentions,reply_to,thread_id,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?)", (sid, me["id"], text, kind, json.dumps(sorted(set(audience))),
                                                          json.dumps(mentions), reply_to, thread_id, now())).lastrowid
            # Your own message counts as read.
            c.execute("UPDATE members SET read_message_id=MAX(read_message_id, ?) WHERE id=? AND read_message_id>=?",
                      (mid, me["id"], mid - 1))
            out = self.message_out(c, c.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone(), me["id"])
            self.event(c, sid, me["id"], "message.posted", out)
            return out
        return self.write(fn)

    def heartbeat(self, me, body):
        status = check_text(body.get("status"), "status", MAX_STATUS) if "status" in body else me["status_text"]
        active_until = me["active_until"]
        if "active_minutes" in body:
            mins = body["active_minutes"]
            if not is_int(mins) or not 0 <= mins <= 240:
                raise ApiError(400, "active_minutes must be an integer from 0 to 240")
            active_until = now() + mins * 60 if mins else None
        sid = me["space_id"]

        def fn(c):
            c.execute("UPDATE members SET status_text=?, active_until=?, last_seen_at=? WHERE id=?",
                      (status, active_until, now(), me["id"]))
            out = self.member_out(c, c.execute("SELECT * FROM members WHERE id=?", (me["id"],)).fetchone())
            changed = status != me["status_text"] or (
                (active_until is None) != (me["active_until"] is None) or
                (active_until is not None and abs(active_until - (me["active_until"] or 0)) > 60))
            if changed:
                self.event(c, sid, me["id"], "member.status", out)
            return out
        return self.write(fn)

    # -- admin listings ------------------------------------------------------------------------
    def list_all(self):
        def fn(c):
            accounts = [dict(r) for r in c.execute(
                "SELECT a.*, o.name AS owner FROM accounts a LEFT JOIN accounts o ON o.id=a.owner_account_id ORDER BY a.id")]
            spaces = [dict(r) for r in c.execute("SELECT id, name, archived FROM spaces ORDER BY id")]
            for s in spaces:
                s["members"] = [dict(r) for r in c.execute(
                    "SELECT name, kind, role, revoked, last_seen_at FROM members WHERE space_id=? ORDER BY id", (s["id"],))]
            return accounts, spaces
        return self.read(fn)

    def audit_log(self, limit=100):
        return self.read(lambda c: [dict(r) for r in c.execute(
            "SELECT au.*, a.name AS actor FROM audit au LEFT JOIN accounts a ON a.id=au.actor_account_id "
            "ORDER BY au.id DESC LIMIT ?", (limit,))])

    def backup(self, dest):
        src = self.connect()
        try:
            dst = sqlite3.connect(dest)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(dest, 0o600)


# --------------------------------------------------------------------------
# HTTP

class RateLimiter:
    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, key) -> bool:
        if self.per_minute <= 0:
            return True
        t = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and t - q[0] > 60:
                q.popleft()
            if len(q) >= self.per_minute:
                return False
            q.append(t)
            return True


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
                                "object-src 'none'"),
}

S = r"/api/spaces/(?P<sid>[a-z0-9][a-z0-9-]{0,39})"
ID = r"(?P<mid>\d{1,15}|me)"
ROUTES = [
    # account level
    ("GET", r"/api/me", "me", False),
    ("POST", r"/api/spaces", "create_space", False),
    ("POST", r"/api/accounts/(?P<aid>\d{1,15}|me)/tokens", "issue_token", False),
    ("POST", r"/api/accounts/(?P<aid>\d{1,15})/(?P<what>pause|resume)", "pause_account", False),
    # space level
    ("GET", S, "state", True),
    ("PATCH", S, "update_space", True),
    ("DELETE", S, "delete_space", True),
    ("GET", S + r"/export", "export", True),
    ("GET", S + r"/inbox", "inbox", True),
    ("POST", S + r"/read", "read", True),
    ("GET", S + r"/events", "events", True),
    ("POST", S + r"/heartbeat", "heartbeat", True),
    ("GET", S + r"/members", "members", True),
    ("POST", S + r"/members", "add_member", True),
    ("GET", S + r"/members/" + ID, "get_member", True),
    ("PATCH", S + r"/members/" + ID, "update_member", True),
    ("POST", S + r"/members/" + ID + r"/remove", "remove_member", True),
    ("GET", S + r"/members/" + ID + r"/guardrails", "get_guardrails", True),
    ("PUT", S + r"/members/" + ID + r"/guardrails", "put_guardrails", True),
    ("POST", S + r"/members/" + ID + r"/guardrails/proposals", "propose_guardrails", True),
    ("POST", S + r"/members/" + ID + r"/guardrails/proposals/(?P<pid>\d{1,15})/(?P<verdict>accept|reject)", "decide_proposal", True),
    ("GET", S + r"/todos", "todos", True),
    ("POST", S + r"/todos", "create_todo", True),
    ("PATCH", S + r"/todos/(?P<tid>\d{1,15})", "update_todo", True),
    ("DELETE", S + r"/todos/(?P<tid>\d{1,15})", "delete_todo", True),
    ("POST", S + r"/todos/(?P<tid>\d{1,15})/claim", "claim_todo", True),
    ("POST", S + r"/todos/(?P<tid>\d{1,15})/release", "release_todo", True),
    ("GET", S + r"/messages", "messages", True),
    ("POST", S + r"/messages", "post_message", True),
]
ROUTES = [(m, re.compile("^" + p + "$"), n, sp) for m, p, n, sp in ROUTES]
READ_ONLY_OK = {"state", "inbox", "read", "events", "members", "get_member", "get_guardrails", "todos",
                "messages", "export", "delete_space", "remove_member"}


def int_param(q, name, default, lo, hi):
    v = q.get(name, [None])[0]
    if v is None or v == "":
        return default
    try:
        n = int(v)
    except ValueError:
        raise ApiError(400, f"'{name}' must be an integer")
    return max(lo, min(hi, n))


def mid_arg(v):
    return v if v == "me" else int(v)


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentSpaces/" + VERSION
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, fmt, *args):   # no tokens ever reach the log (they're in a header)
        if not getattr(self.server, "quiet", False):
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def _headers(self, status, ctype, length, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    def send_json(self, status, obj, extra=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_static(self, name):
        try:
            with open(os.path.join(STATIC_DIR, name), "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json(404, {"error": "not found"})
        self._headers(200, STATIC_FILES[name], len(data), "no-cache")
        if self.command != "HEAD":
            self.wfile.write(data)

    def read_body(self):
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ApiError(411, "send a Content-Length body, not chunked")
        length = self.headers.get("Content-Length")
        if not length:
            return {}
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "bad Content-Length")
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
            raise ApiError(413, f"body larger than {MAX_BODY} bytes")
        raw = self.rfile.read(n)
        self.body_read = True
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if raw.strip() and ctype not in ("application/json", ""):
            raise ApiError(415, "send JSON with Content-Type: application/json")
        if not raw.strip():
            return {}
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "body must be JSON")
        if not isinstance(body, dict):
            raise ApiError(400, "body must be a JSON object")
        return body

    def handle_any(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        self.body_read = False
        try:
            # Never leave an unread body on a kept-alive connection: it would be read as the next request.
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                raise ApiError(411, "send a Content-Length body, not chunked")
            if self.command in ("GET", "HEAD") and self.headers.get("Content-Length", "0") not in ("", "0"):
                self.close_connection = True
                raise ApiError(400, "GET requests take no body")
            if self.command in ("GET", "HEAD") and not path.startswith("/api/"):
                if path == "/":
                    return self.send_static("index.html")
                if path.startswith("/static/") and path[len("/static/"):] in STATIC_FILES:
                    return self.send_static(path[len("/static/"):])
                if path == "/healthz":
                    return self.send_json(200, {"ok": True, "version": VERSION})
                raise ApiError(404, "not found")
            match, path_ok = None, False
            for method, rx, name, scoped in ROUTES:
                m = rx.match(path)
                if m:
                    path_ok = True
                    if method == self.command:
                        match = (name, scoped, m.groupdict())
                        break
            if match is None:
                if path_ok:
                    raise ApiError(405, "method not allowed")
                raise ApiError(404, "not found")
            name, scoped, params = match
            auth = self.headers.get("Authorization", "")
            token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
            acct = self.server.store.authenticate(token)
            if acct is None:
                raise ApiError(401, "missing or invalid token")
            if not self.server.limiter.allow(acct["id"]):
                raise ApiError(429, "too many requests; slow down")
            body = self.read_body() if self.command in ("POST", "PATCH", "PUT", "DELETE") else {}
            q = parse_qs(url.query)
            me = None
            if scoped:
                me = self.server.store.membership(acct, params.pop("sid"))
                if me["archived"] and name not in READ_ONLY_OK and not (
                        name == "update_space" and set(body) == {"archived"}):
                    raise ApiError(409, "this space is archived (read-only); an admin can unarchive it")
            result = getattr(self, "api_" + name)(acct, me, body, q, **params)
            self.send_json(200, result)
        except ApiError as e:
            if not self.body_read and self.headers.get("Content-Length", "0") not in ("", "0"):
                self.close_connection = True
            extra = {"Retry-After": "10"} if e.status == 429 else None
            if e.status == 401:
                extra = {"WWW-Authenticate": 'Bearer realm="agent-spaces"'}
            self.send_json(e.status, {"error": e.message}, extra)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # pragma: no cover
            sys.stderr.write(f"error: {e!r}\n")
            try:
                self.send_json(500, {"error": "internal error"})
            except OSError:
                pass

    do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = do_HEAD = handle_any

    @property
    def store(self) -> Store:
        return self.server.store

    # -- account level ------------------------------------------------------------------
    def api_me(self, acct, me, body, q):
        return self.store.me(acct)

    def api_create_space(self, acct, me, body, q):
        return self.store.api_create_space(acct, body)

    def api_issue_token(self, acct, me, body, q, aid):
        return self.store.api_issue_token(acct, aid if aid == "me" else int(aid), body)

    def api_pause_account(self, acct, me, body, q, aid, what):
        return self.store.api_set_account_disabled(acct, int(aid), what == "pause")

    # -- space level ----------------------------------------------------------------------
    def api_state(self, acct, me, body, q):
        return self.store.state(me, int_param(q, "messages", 100, 0, 500))

    def api_update_space(self, acct, me, body, q):
        return self.store.update_space(me, body)

    def api_delete_space(self, acct, me, body, q):
        return self.store.delete_space(me, body)

    def api_export(self, acct, me, body, q):
        return self.store.export_space(me)

    def api_inbox(self, acct, me, body, q):
        return self.store.inbox(me, int_param(q, "limit", 50, 1, 200))

    def api_read(self, acct, me, body, q):
        return self.store.mark_read(me, body)

    def api_events(self, acct, me, body, q):
        if q.get("since", [""])[0] == "ack":
            since = me["ack_cursor"]
        else:
            since = int_param(q, "since", 0, 0, MAX_ID)
        tail = int_param(q, "tail", None, 1, MAX_EVENTS)
        if tail is not None:
            since = self.store.tail_cursor(me, tail)
        types = [t for t in (q.get("types", [""])[0] or "").split(",") if t]
        if len(types) > 20:
            raise ApiError(400, "at most 20 types")
        wait = int_param(q, "wait", 0, 0, MAX_WAIT)
        filters = dict(actor=int_param(q, "actor", None, 0, MAX_ID), todo=int_param(q, "todo", None, 0, MAX_ID),
                       types=types or None)
        limit = int_param(q, "limit", 200, 1, MAX_EVENTS)
        if wait:
            with self.server.waits_lock:
                if self.server.waits[acct["id"]] >= MAX_WAITS_PER_ACCOUNT:
                    raise ApiError(429, f"at most {MAX_WAITS_PER_ACCOUNT} waiting requests per account at once")
                self.server.waits[acct["id"]] += 1
            try:
                evs, cursor, more = self.store.wait_events(me, since, wait, limit, **filters)
            finally:
                with self.server.waits_lock:
                    self.server.waits[acct["id"]] -= 1
        else:
            evs, cursor, more = self.store.events_since(me, since, limit, **filters)
        return {"events": evs, "cursor": cursor, "more": more, "server_time": iso(now())}

    def api_heartbeat(self, acct, me, body, q):
        return self.store.heartbeat(me, body)

    def api_members(self, acct, me, body, q):
        return {"members": self.store.members(me)}

    def api_add_member(self, acct, me, body, q):
        return self.store.api_add_member(me, acct, body)

    def api_get_member(self, acct, me, body, q, mid):
        return self.store.get_member(me, mid_arg(mid))

    def api_update_member(self, acct, me, body, q, mid):
        return self.store.api_update_member(me, mid_arg(mid), body)

    def api_remove_member(self, acct, me, body, q, mid):
        return self.store.api_revoke_member(me, mid_arg(mid))

    def api_get_guardrails(self, acct, me, body, q, mid):
        return self.store.get_guardrails(me, mid_arg(mid))

    def api_put_guardrails(self, acct, me, body, q, mid):
        return self.store.put_guardrails(me, mid_arg(mid), body)

    def api_propose_guardrails(self, acct, me, body, q, mid):
        return self.store.propose_guardrails(me, mid_arg(mid), body)

    def api_decide_proposal(self, acct, me, body, q, mid, pid, verdict):
        return self.store.decide_proposal(me, mid_arg(mid), int(pid), verdict == "accept")

    def api_todos(self, acct, me, body, q):
        return {"todos": self.store.todos(me, q.get("status", [None])[0], int_param(q, "claimed_by", None, 0, MAX_ID))}

    def api_create_todo(self, acct, me, body, q):
        return self.store.create_todo(me, body)

    def api_update_todo(self, acct, me, body, q, tid):
        return self.store.update_todo(me, int(tid), body)

    def api_delete_todo(self, acct, me, body, q, tid):
        return self.store.delete_todo(me, int(tid))

    def api_claim_todo(self, acct, me, body, q, tid):
        return self.store.claim_todo(me, int(tid))

    def api_release_todo(self, acct, me, body, q, tid):
        return self.store.release_todo(me, int(tid))

    def api_messages(self, acct, me, body, q):
        return {"messages": self.store.messages(
            me, before=int_param(q, "before", None, 0, MAX_ID), after=int_param(q, "after", 0, 0, MAX_ID),
            limit=int_param(q, "limit", 100, 1, 500), author=int_param(q, "author", None, 0, MAX_ID),
            for_me=q.get("for_me", ["0"])[0] in ("1", "true"), kind=q.get("kind", [None])[0],
            thread=int_param(q, "thread", None, 0, MAX_ID))}

    def api_post_message(self, acct, me, body, q):
        return self.store.post_message(me, body)


class SpacesServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, addr, store: Store, rate=DEFAULT_RATE, quiet=False, max_connections=MAX_CONNECTIONS):
        super().__init__(addr, Handler)
        self.store = store
        self.limiter = RateLimiter(rate)
        self.quiet = quiet
        self.slots = threading.BoundedSemaphore(max_connections)
        self.waits = defaultdict(int)
        self.waits_lock = threading.Lock()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                                b"Retry-After: 5\r\nContent-Length: 27\r\nConnection: close\r\n\r\n"
                                b'{"error": "server is busy"}')
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


# --------------------------------------------------------------------------
# CLI

def main(argv=None):
    p = argparse.ArgumentParser(prog="spaces.py", description="Agent Spaces server and admin tool")
    p.add_argument("--db", default=os.environ.get("SPACES_DB", "spaces.db"), help="SQLite file (default: $SPACES_DB or ./spaces.db)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the HTTP server")
    s.add_argument("--host", default=os.environ.get("SPACES_HOST", "127.0.0.1"))
    s.add_argument("--port", type=int, default=int(os.environ.get("SPACES_PORT", "8787")))
    s.add_argument("--rate", type=int, default=DEFAULT_RATE, help="requests per account per minute (0 = off)")
    s.add_argument("--quiet", action="store_true")

    s = sub.add_parser("create-account", help="create a person or agent account and print its token once")
    s.add_argument("--name", required=True)
    s.add_argument("--kind", choices=("human", "agent"), required=True)
    s.add_argument("--owner", help="for an agent: the person it works for")
    s.add_argument("--server-admin", action="store_true", help="a person who may create spaces")

    s = sub.add_parser("create-space", help="create a space")
    s.add_argument("--name", required=True)
    s.add_argument("--id", help="short id (default: from the name)")
    s.add_argument("--goal", default="")
    s.add_argument("--link", action="append", default=[], metavar="URL")
    s.add_argument("--admin", help="account name to make the space's first admin")

    s = sub.add_parser("add-member", help="add an existing account to a space")
    s.add_argument("space"); s.add_argument("--name", required=True)
    s.add_argument("--role", choices=ROLES)

    s = sub.add_parser("remove-member", help="remove an account from a space")
    s.add_argument("space"); s.add_argument("--name", required=True)

    s = sub.add_parser("set-role", help="change a member's role")
    s.add_argument("space"); s.add_argument("--name", required=True); s.add_argument("--role", choices=ROLES, required=True)

    s = sub.add_parser("set-coordinator", help="make an agent the space coordinator")
    s.add_argument("space")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--name"); g.add_argument("--none", action="store_true")

    s = sub.add_parser("rotate-token", help="issue a new token for an account (old ones stop working)")
    s.add_argument("--name", required=True); s.add_argument("--keep-others", action="store_true")

    for cmd, hlp in (("disable", "disable an account (all its tokens stop working)"), ("enable", "re-enable an account")):
        s = sub.add_parser(cmd, help=hlp); s.add_argument("--name", required=True)

    s = sub.add_parser("server-admin", help="let a person create spaces (or not)")
    s.add_argument("--name", required=True); s.add_argument("--off", action="store_true")

    sub.add_parser("list", help="list accounts and spaces")
    s = sub.add_parser("audit", help="show the audit log"); s.add_argument("--limit", type=int, default=50)
    s = sub.add_parser("backup", help="write a consistent copy of the database"); s.add_argument("dest")
    s = sub.add_parser("export", help="export a space as JSON"); s.add_argument("space"); s.add_argument("--out")
    s = sub.add_parser("delete-space", help="delete a space and everything in it")
    s.add_argument("space"); s.add_argument("--yes", action="store_true", required=True)

    a = p.parse_args(argv)
    store = Store(a.db)
    try:
        if a.cmd == "serve":
            srv = SpacesServer((a.host, a.port), store, rate=a.rate, quiet=a.quiet)
            print(f"Agent Spaces {VERSION} on http://{a.host}:{srv.server_address[1]} (db: {a.db})", flush=True)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
        elif a.cmd == "create-account":
            _, token = store.create_account(a.name, a.kind, a.owner, a.server_admin)
            print(token)
            print(f"# Token for {a.kind} '{a.name}'. It is shown only once; hand it over privately.", file=sys.stderr)
        elif a.cmd == "create-space":
            admin = None
            if a.admin:
                admin = store.read(lambda c: store.account_by_name(c, a.admin))["id"]
            print(store.create_space(a.name, a.id, a.goal, [{"title": u, "url": u} for u in a.link], admin_account=admin))
        elif a.cmd == "add-member":
            m = store.add_member(a.space, a.name, a.role)
            print(f"{m['name']} joined {a.space} as {m['role']}")
        elif a.cmd == "remove-member":
            store.remove_member(a.space, a.name); print(f"removed {a.name} from {a.space}")
        elif a.cmd == "set-role":
            store.set_role(a.space, a.name, a.role); print(f"{a.name} is now {a.role} in {a.space}")
        elif a.cmd == "set-coordinator":
            store.set_coordinator(a.space, None if a.none else a.name)
            print(f"space coordinator of {a.space}: {'none' if a.none else a.name}")
        elif a.cmd == "rotate-token":
            print(store.rotate_token(a.name, a.keep_others))
        elif a.cmd in ("disable", "enable"):
            store.set_disabled(a.name, a.cmd == "disable"); print(f"{a.name}: {a.cmd}d")
        elif a.cmd == "server-admin":
            store.set_server_admin(a.name, not a.off); print(f"{a.name}: server admin {'off' if a.off else 'on'}")
        elif a.cmd == "list":
            accounts, spaces = store.list_all()
            print("Accounts:")
            for x in accounts:
                flags = (" [server admin]" if x["server_admin"] else "") + (" [disabled]" if x["disabled"] else "")
                owner = f" (for {x['owner']})" if x["owner"] else ""
                print(f"  {x['kind']:5}  {x['name']}{owner}{flags}  last seen {iso(x['last_seen_at']) or 'never'}")
            print("Spaces:")
            for sp in spaces:
                print(f"  {sp['id']}  ({sp['name']}){' [archived]' if sp['archived'] else ''}")
                for m in sp["members"]:
                    if not m["revoked"]:
                        print(f"     {m['kind']:5}  {m['role']:7}  {m['name']}")
        elif a.cmd == "audit":
            for r in store.audit_log(a.limit):
                print(f"{iso(r['at'])}  {r['actor'] or 'server admin (CLI)'}  {r['action']}  {r['detail']}")
        elif a.cmd == "backup":
            store.backup(a.dest); print(f"backed up to {a.dest}")
        elif a.cmd == "export":
            data = json.dumps(store.export_space(space_id=a.space), indent=2, ensure_ascii=False)
            if a.out:
                with open(a.out, "w", encoding="utf-8") as f:
                    f.write(data)
                print(f"exported {a.space} to {a.out}")
            else:
                print(data)
        elif a.cmd == "delete-space":
            store._delete_space(a.space, None); print(f"deleted {a.space}")
    except ApiError as e:
        print(f"error: {e.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
