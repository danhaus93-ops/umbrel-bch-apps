#!/usr/bin/env python3
"""The node RPC login migration must never stop LoneStrike Cash from mining.

Up to 29.1.37 the Bitcoin Cash Node app ran with one RPC login for everyone
(bchn / bchn_local_rpc_pw_2f9c), published in this repo, and RPC was reachable
from every app on umbrel_main_network. 29.1.38 adds a per-device login derived
from the Umbrel seed and keeps the old one for one release; the release after
drops it. The apps update in whatever order the owner taps them, so every Cash
component that talks to the node -- the pool's config, the dashboard and the
SV2 bridge -- must work against a node on the old release, this one and the
next. (The pool binary itself is exercised against a fake node in the e2e run.)

Python 3 stdlib + node (the dashboard). CI runs it from run.sh.
"""
import base64, http.server, json, os, re, socket, subprocess, sys, tempfile, threading, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, os.path.join(ROOT, "sv2", "bridge"))
import bchn_sv2_bridge as bridge_mod  # noqa: E402

NEW = ("lonestrike", "a" * 64)
OLD = ("bchn", "bchn_local_rpc_pw_2f9c")
FAILURES = []


def check(name, cond, detail=""):
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else "  -> " + str(detail)[:300]))
    if not cond:
        FAILURES.append(name)


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class Node:
    """bitcoind stand-in that only accepts the logins it is told to."""
    def __init__(self, accept):
        self.accept, self.log = set(accept), []
        node = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                a = self.headers.get("Authorization", "")
                login = tuple(base64.b64decode(a[6:]).decode().split(":", 1)) if a.startswith("Basic ") else None
                req = json.loads(raw or b"{}")
                if login not in node.accept:
                    node.log.append((login and login[0], req.get("method"), 401))
                    self.send_response(401); self.send_header("Content-Length", "0"); self.end_headers(); return
                node.log.append((login[0], req.get("method"), 200))
                res = {"getblockchaininfo": {"chain": "main", "blocks": 905000, "difficulty": 5.1e11},
                       "getblockcount": 905000}.get(req.get("method"))
                body = json.dumps({"result": res, "error": None, "id": req.get("id")}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        self.port = free_port()
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def ok_users(self):
        return {u for (u, _, st) in self.log if st == 200}

    def close(self):
        self.srv.shutdown()


NODES = [("node on the old release", [OLD], "bchn"),
         ("node on this release", [OLD, NEW], "lonestrike"),
         ("node on the next release", [NEW], "lonestrike")]

# ---- pool: the config the entrypoint writes ----------------------------------
print("pool config")
entry = open(os.path.join(ROOT, "sslabs-solostrike-cash", "pool", "entrypoint.sh")).read()
fn = re.search(r"^write_conf\(\) \{.*?^JSON\n\}", entry, re.S | re.M).group(0)


def pool_conf(env):
    tmp = tempfile.mkdtemp()
    script = "set -uo pipefail\nDIFF_FILE=%s/diff\n" % tmp + fn.replace("/pool/", tmp + "/") + '\nwrite_conf "bitcoincash:qx"\n'
    subprocess.run(["bash", "-c", script], env=dict(os.environ, RPC_HOST="h", RPC_PORT="8332", **env), check=True)
    return json.load(open(tmp + "/asicseer-pool.conf"))["btcd"]


b = pool_conf({"RPC_USER": NEW[0], "RPC_PASS": NEW[1], "RPC_LEGACY_USER": OLD[0], "RPC_LEGACY_PASS": OLD[1], "ZMQ_ENDPOINT": "tcp://h:28332"})
check("per-device login first, old login second (asicseer-pool fails over in order)",
      [(x["auth"], x["pass"]) for x in b] == [NEW, OLD], b)
check("ZMQ on the first entry only (two subscriptions would announce every block twice)",
      b[0].get("zmq") == "tcp://h:28332" and "zmq" not in b[1], b)
b = pool_conf({"RPC_USER": NEW[0], "RPC_PASS": NEW[1]})
check("without RPC_LEGACY_* (official store, next release): one entry", len(b) == 1 and "zmq" not in b[0], b)
# 1.5.2's compose gives the pool the same pair as both (the per-device login, or
# the old one from a node app that hands out none): one entry, never two
b = pool_conf({"RPC_USER": NEW[0], "RPC_PASS": NEW[1], "RPC_LEGACY_USER": NEW[0], "RPC_LEGACY_PASS": NEW[1]})
check("the same login as both: one entry, the per-device one", len(b) == 1 and b[0]["auth"] == NEW[0], b)
b = pool_conf({"RPC_USER": OLD[0], "RPC_PASS": OLD[1], "RPC_LEGACY_USER": OLD[0], "RPC_LEGACY_PASS": OLD[1]})
check("an old node app (no per-device login): one entry, the old login", len(b) == 1 and b[0]["auth"] == OLD[0], b)

# ---- bridge ---------------------------------------------------------------------
print("SV2 bridge")
for label, accept, want in NODES:
    n = Node(accept)
    rn = bridge_mod.RealNode("http://127.0.0.1:%d/" % n.port, NEW[0], NEW[1], fallback=OLD)
    try:
        got = rn._rpc("getblockcount")
    except Exception as e:  # noqa: BLE001
        got = repr(e)
    check(f"{label}: the bridge reaches the node", got == 905000, got)
    check(f"{label}: ...as {want!r}", n.ok_users() == {want}, n.log)
    before = len(n.log)
    rn._rpc("getblockcount")
    check(f"{label}: ...and remembers it (no refused login on the next call)", all(s == 200 for (_, _, s) in n.log[before:]), n.log[before:])
    n.close()
n = Node([OLD])
rn = bridge_mod.RealNode("http://127.0.0.1:%d/" % n.port, NEW[0], NEW[1], fallback=OLD)
rn._rpc("getblockcount")
rn.cur_at -= 601
n.accept = {NEW}       # the node updated meanwhile
check("the bridge moves back to the per-device login after 10 minutes", rn._rpc("getblockcount") == 905000 and rn.cur == 0, n.log)
n.close()
n = Node([OLD])
rn = bridge_mod.RealNode("http://127.0.0.1:%d/" % n.port, NEW[0], NEW[1])
try:
    rn._rpc("getblockcount"); refused = False
except urllib.error.HTTPError as e:
    refused = e.code == 401
check("no fallback configured: a refused login is an error, not a silent retry", refused)
n.close()

# ---- Cash dashboard -----------------------------------------------------------------
print("LoneStrike Cash dashboard")
DASH = os.path.join(ROOT, "sslabs-solostrike-cash", "dashboard")


def boot_dash(node_port, legacy=True):
    root = tempfile.mkdtemp()
    os.makedirs(root + "/pool/logs"); os.makedirs(root + "/sv2")
    port, dead = free_port(), free_port()
    env = dict(os.environ, PORT=str(port), POOL_LOGDIR=root + "/pool/logs", SV2_DIR=root + "/sv2",
               RPC_HOST="127.0.0.1", RPC_PORT=str(node_port), RPC_USER=NEW[0], RPC_PASS=NEW[1],
               SV2_MON_URL="http://127.0.0.1:%d" % dead, APP_PASSWORD="b" * 64)
    if legacy:
        env.update(RPC_LEGACY_USER=OLD[0], RPC_LEGACY_PASS=OLD[1])
    p = subprocess.Popen(["node", "server.js"], cwd=DASH, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=1); break
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    return p, port


def status(port):
    return json.loads(urllib.request.urlopen("http://127.0.0.1:%d/api/status" % port, timeout=15).read())


for label, accept, want in NODES:
    n = Node(accept)
    p, port = boot_dash(n.port)
    try:
        st = status(port)
        check(f"{label}: the dashboard sees the node", st.get("nodeUp") is True and st.get("height") == 905000,
              {k: st.get(k) for k in ("nodeUp", "height")})
        check(f"{label}: ...as {want!r}", want in n.ok_users() and n.ok_users() <= {want, "bchn"} and
              ("lonestrike" not in n.ok_users() if want == "bchn" else "bchn" not in n.ok_users()), n.ok_users())
    finally:
        p.kill(); n.close()
n = Node([OLD])
p, port = boot_dash(n.port, legacy=False)
try:
    check("no fallback configured: the dashboard does not quietly use the old login", status(port).get("nodeUp") is not True)
finally:
    p.kill(); n.close()

print()
if FAILURES:
    print("FAILED: %d" % len(FAILURES)); sys.exit(1)
print("all rpc login fallback checks passed")
