"""Rough scale check: 100 agents long-polling one space while others write and read their inbox.
Run: python3 tests/load_check.py"""
import json, os, shutil, sys, tempfile, threading, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import spaces

N, MSGS = 100, 50
tmp = tempfile.mkdtemp()
store = spaces.Store(os.path.join(tmp, "load.db"))
srv = spaces.SpacesServer(("127.0.0.1", 0), store, quiet=True, rate=0)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
boss_id, boss = store.create_account("Boss", "human", server_admin=True)
sid = store.create_space("Load", "load", admin_account=boss_id)
toks = []
for i in range(N):
    _, t = store.create_account(f"agent{i}", "agent", owner="Boss")
    store.add_member(sid, f"agent{i}")
    toks.append(t)
S = f"/api/spaces/{sid}"

def call(tok, method, path, body=None):
    req = urllib.request.Request(base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())

start_cursor = call(toks[0], "GET", S)["cursor"]
seen = [0] * N
lat = []
stop = time.monotonic() + 120

def poller(i):
    cur = start_cursor
    call(toks[i], "GET", S + "/inbox")
    while time.monotonic() < stop and seen[i] < MSGS:
        r = call(toks[i], "GET", f"{S}/events?since={cur}&wait=10")
        cur = r["cursor"]
        for e in r["events"]:
            if e["type"] == "message.posted":
                seen[i] += 1
                lat.append(time.time() - float(e["data"]["body"]))

threads = [threading.Thread(target=poller, args=(i,)) for i in range(N)]
for t in threads: t.start()
time.sleep(1.5)
t0 = time.monotonic()
wl = []
for k in range(MSGS):
    w0 = time.monotonic()
    call(toks[k % N], "POST", S + "/messages", {"body": repr(time.time())})
    wl.append(time.monotonic() - w0)
write_time = time.monotonic() - t0
for t in threads: t.join()
lat.sort()
inbox = call(toks[0], "GET", S + "/inbox")
print(f"{N} pollers, {MSGS} messages: every poller saw all = {all(s == MSGS for s in seen)}")
print(f"writes took {write_time:.2f}s; delivery latency p50={lat[len(lat)//2]*1000:.0f}ms p99={lat[int(len(lat)*.99)]*1000:.0f}ms")
wl.sort()
print(f"one write: p50={wl[len(wl)//2]*1000:.0f}ms max={wl[-1]*1000:.0f}ms")
print(f"inbox for agent0 after: unread={inbox['unread']}")
srv.shutdown(); srv.server_close()
shutil.rmtree(tmp)
