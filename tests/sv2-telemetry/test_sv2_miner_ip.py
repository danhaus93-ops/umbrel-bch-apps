#!/usr/bin/env python3
"""1.5.6: an SV2 miner's IP, so the dashboard can read the miner's telemetry.

The SV2 pool logged a connection's socket address before the noise handshake
gave it a downstream_id, and nothing named the two together: an SV2 miner's
Miner IP read "waiting for auth" and LoneStrike never polled the miner itself.
sv2/pool/patches/0004 logs one line per connection,

  LoneStrike: downstream address downstream_id=3 ip=192.168.1.20

and the engine (SV2_RE_ADDR in server.js) puts that IP on the miner's row.

Python 3 stdlib only; the engine's own regex and functions run under node.
"""
import json, os, re, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SERVER = os.path.join(ROOT, "sslabs-solostrike-cash", "dashboard", "server.js")
PATCH = os.path.join(ROOT, "sv2", "pool", "patches", "0004-log-downstream-address.patch")
DOCKERFILE = os.path.join(ROOT, "sv2", "pool", "Dockerfile")
SRC = open(SERVER).read()
FAILURES = []


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f": {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


def line_of(prefix):
    m = re.search(r"^" + re.escape(prefix) + r".*$", SRC, re.M)
    return m.group(0) if m else ""


def loop_body():
    # the IP part of sv2Ingest's line loop, as written: from the restart
    # marker check to the end of the address branch
    i = SRC.index("    // a new pool_sv2 numbers its connections from 1 again")
    j = SRC.index("    const xg = SV2_RE_XN_GRANT.exec(line)", i)
    return SRC[i:j]


def fn_of(head):
    i = SRC.index(head)
    j = SRC.index("\n}\n", i)
    return SRC[i:j + 2]


# ---- the pool's line and the engine's reading of it agree --------------------
patch = open(PATCH).read()
check("the patch logs the id and the IP with one message",
      'info!(downstream_id, ip = %socket_address.ip(), "LoneStrike: downstream address");' in patch)
check("the pool image applies it, and fails if it no longer does",
      "git apply /patches/0004-log-downstream-address.patch" in open(DOCKERFILE).read())
check("the engine has the regex", bool(line_of("const SV2_RE_ADDR")))
check("the engine reads it in the log loop", "SV2_RE_ADDR.exec(line)" in SRC)
check("the SV2 row carries the IP, looked up by the connection's id",
      "ip: String(cid).includes(':') ? (sv2Ips.get(String(cid).split(':')[0]) || null) : null," in SRC)
check("a new pool_sv2 is marked in its log",
      'echo "[entrypoint] starting pool_sv2" | tee -a "$SV2_LOG"'
      in open(os.path.join(ROOT, "sv2", "pool", "sv2-helpers", "entrypoint.sh")).read())
check("the IPs outlive an engine restart", "SV2_IPS_FILE" in SRC and "sv2SaveIps()" in SRC)

if not shutil.which("node"):
    print("SKIP  functional run (node unavailable)")
else:
    # what tracing's default format prints for the patch's info!: the message,
    # then its fields as key=value, after the timestamp, level and target
    lines = [
        "2026-12-18T16:40:01.123456Z  INFO pool_sv2::channel_manager: New downstream connection socket_address=192.168.50.41:51234",
        "2026-12-18T16:40:01.234567Z  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=3 ip=192.168.50.41",
        "2026-12-18T16:40:02.000000Z  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=4 ip=::ffff:10.0.0.7",
        "2026-12-18T16:40:03.000000Z  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=5 ip=8.8.8.8",
        "2026-12-18T16:40:04.000000Z  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=6 ip=127.0.0.1",
        "2026-12-18T16:40:05.000000Z  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=7 ip=100.101.102.103",
        "2026-12-18T16:40:06.000000Z  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=8 ip=172.18.0.5",
        "2026-12-18T16:40:07.000000Z  INFO pool_sv2::channel_manager: valid share | downstream_id: 3, channel_id: 1, sequence_number: 2, share_hash: "
        + "0" * 64 + ", share_work: 1",
    ]
    restart = [
        "[entrypoint] pool_sv2 stopped; starting it again in 5 s",
        "[entrypoint] starting pool_sv2",
        "2026-12-18T16:45:00.000000Z  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=1 ip=192.168.50.77",
    ]
    js = """
const SV2_DIR = '';
%s
%s
const sv2Ips = new Map();
function sv2SaveIps() {}
const sv2Api = { channels: {} };   // 1.5.11: a restart also drops the pool API's last answer,
const sv2State = {}; let clock = 0; // and sets the last pool's connections aside
const sv2NameHints = { at: 0, names: {} };
function sv2RetireAll() {}
function ingest(lines) {
  for (const line of lines) {
%s
  }
  return Object.fromEntries(sv2Ips);
}
const first = ingest(%s);
// the pool restarts: its connections are numbered from 1 again
const after = ingest(%s);
console.log(JSON.stringify({ first, after }));
""" % (line_of("const SV2_RE_ADDR"), fn_of("function sv2MinerIp("), loop_body(), json.dumps(lines), json.dumps(restart))
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(js)
        pth = f.name
    r = subprocess.run(["node", pth], capture_output=True, text=True)
    os.unlink(pth)
    try:
        both = json.loads(r.stdout.strip() or "{}")
    except ValueError:
        both = {}
    got, after = both.get("first") or {}, both.get("after") or {}
    check("a LAN miner's IP, by its downstream_id", got.get("3") == "192.168.50.41", (got, r.stderr[-300:]))
    check("an IPv4 address written IPv6-style is read as IPv4", got.get("4") == "10.0.0.7", got)
    check("a public address is no miner page to poll", "5" not in got, got)
    check("loopback is not a miner", "6" not in got, got)
    check("a Tailscale address is kept", got.get("7") == "100.101.102.103", got)
    check("a Docker network address is kept (the test miners')", got.get("8") == "172.18.0.5", got)
    check("the connection line alone (no id) maps nothing", len(got) == 4, got)
    check("a restarted pool's numbers get its own miners' IPs, none of the last one's",
          after == {"1": "192.168.50.77"}, (after, r.stderr[-300:]))

print(f"\n{'all passed' if not FAILURES else str(len(FAILURES)) + ' FAILED'}")
sys.exit(1 if FAILURES else 0)
