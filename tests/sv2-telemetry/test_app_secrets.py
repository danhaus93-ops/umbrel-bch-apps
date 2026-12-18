#!/usr/bin/env python3
"""No published secret may guard anything another app can reach.

Every LoneStrike app shares umbrel_main_network with every other app on the
Umbrel, so a password written in this public repo protects nothing. Up to
node 29.1.37 / Explorer 3.11.27 the node RPC login, the node's Tor control
password and the Explorer's database logins were all published here. They are
derived from the Umbrel seed now (exports.sh). This test keeps it that way:

- the old values appear only where a migration needs them, explicitly labelled
- every derived secret is wired to the service that checks it
- the Tor sidecar refuses to start without a control password, and drops any
  hash an older torrc carried (tor ADDS a command-line HashedControlPassword
  to the torrc's, it does not replace it)
- the Explorer API waits for db-login, which moves old installs off the
  published database passwords

Python 3 + PyYAML (CI installs it). The full runs against real Tor 0.4.9.11
and MariaDB live outside CI.
"""
import os, re, subprocess, sys, tempfile
import yaml

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
FAILURES = []


def check(name, cond, detail=""):
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else "  -> " + str(detail)[:300]))
    if not cond:
        FAILURES.append(name)


def compose(app):
    return yaml.safe_load(open(os.path.join(ROOT, app, "docker-compose.yml")))["services"]


def text(app, name):
    return open(os.path.join(ROOT, app, name)).read()


# The published values, and the only places they may still appear.
OLD_RPC = "bchn_local_rpc_pw_2f9c"
OLD_TOR = "solostrike_tor_ctrl_7f2c"
OLD_DB_ROOT = "explorer_root_local_pw"
ALLOWED = {
    # Cash's labelled fallback while nodes update (retired by the next node release)
    (OLD_RPC, "sslabs-solostrike-cash", "pool", "RPC_LEGACY_PASS"),
    # 1.5.2: the pool takes one login; the old one only as the default when the
    # node app hands out no per-device login (29.1.37 or older)
    (OLD_RPC, "sslabs-solostrike-cash", "pool", "RPC_PASS"),
    (OLD_RPC, "sslabs-solostrike-cash", "dashboard", "RPC_LEGACY_PASS"),
    (OLD_RPC, "sslabs-solostrike-cash", "sv2-bridge", "BCHN_RPC_LEGACY_PASS"),
    # db-login needs the old Explorer logins once, to replace them
    (OLD_DB_ROOT, "sslabs-bch-explorer", "db-login", "OLD_ROOT_PASS"),
}
APPS = ["sslabs-bitcoin-cash-node", "sslabs-solostrike-cash", "sslabs-fulcrum", "sslabs-bch-explorer"]

print("published secrets")
for app in APPS:
    for svc, cfg in compose(app).items():
        env = cfg.get("environment") or {}
        env = env if isinstance(env, dict) else dict(e.split("=", 1) for e in env)
        for key, val in env.items():
            for old in (OLD_RPC, OLD_TOR, OLD_DB_ROOT):
                if old in str(val):
                    check(f"{app}/{svc} {key} may hold {old!r}", (old, app, svc, key) in ALLOWED)
        aslist = lambda v: [v] if isinstance(v, str) else list(v or [])
        for part in aslist(cfg.get("command")) + aslist(cfg.get("entrypoint")):
            for old in (OLD_RPC, OLD_TOR, OLD_DB_ROOT):
                check(f"{app}/{svc} command carries no {old!r}", old not in str(part))
    for fname in ("exports.sh", "torrc"):
        p = os.path.join(ROOT, app, fname)
        if os.path.exists(p):
            t = open(p).read()
            check(f"{app}/{fname} carries no published secret", not any(o in t for o in (OLD_RPC, OLD_TOR, OLD_DB_ROOT)))
            if fname == "torrc":
                live = [l for l in t.splitlines() if l.strip() and not l.lstrip().startswith("#")]
                check(f"{app}/torrc holds no password hash", not any(l.split()[0] == "HashedControlPassword" for l in live), live)
explorer_db_user = compose("sslabs-bch-explorer")["db"]["environment"]
check("Explorer: the published user password is not used to create the database",
      explorer_db_user.get("MYSQL_PASSWORD") != "explorer" and explorer_db_user.get("MYSQL_ROOT_PASSWORD") != OLD_DB_ROOT, explorer_db_user)

print("derived secrets are wired")
ex = {a: text(a, "exports.sh") for a in APPS}
for var, ident in (("APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS", "sslabs-bitcoin-cash-node-rpc-pass"),
                   ("APP_SSLABS_BITCOIN_CASH_NODE_TOR_CONTROL_PASS", "sslabs-bitcoin-cash-node-tor-control-pass")):
    check(f"node exports {var} from the seed", f'export {var}="$(derive_entropy "{ident}")"' in ex["sslabs-bitcoin-cash-node"])
for var, ident in (("APP_SSLABS_BCH_EXPLORER_DB_PASS", "sslabs-bch-explorer-db-pass"),
                   ("APP_SSLABS_BCH_EXPLORER_DB_ROOT_PASS", "sslabs-bch-explorer-db-root-pass")):
    check(f"Explorer exports {var} from the seed", f'export {var}="$(derive_entropy "{ident}")"' in ex["sslabs-bch-explorer"])
node = compose("sslabs-bitcoin-cash-node")
cmd = node["bitcoind"]["command"]
check("bitcoind: per-device RPC login", "-rpcpassword=${APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS}" in cmd)
check("bitcoind: per-device Tor control password on the command line (beats bitcoin.conf)",
      "-torpassword=${APP_SSLABS_BITCOIN_CASH_NODE_TOR_CONTROL_PASS}" in cmd)
check("tor: gets the same password", node["tor"]["environment"].get("TOR_CONTROL_PASS") == "${APP_SSLABS_BITCOIN_CASH_NODE_TOR_CONTROL_PASS}")
api = compose("sslabs-bch-explorer")["api"]
check("Explorer API: per-device database password", api["environment"].get("DATABASE_PASSWORD") == "${APP_SSLABS_BCH_EXPLORER_DB_PASS}")
check("Explorer API: waits for db-login to succeed",
      (api.get("depends_on") or {}).get("db-login", {}).get("condition") == "service_completed_successfully", api.get("depends_on"))

# every exports.sh must survive umbrelOS's `set -euo pipefail` (a failure there stops the app)
for app in APPS:
    r = subprocess.run(["bash", "-c", 'set -euo pipefail; derive_entropy(){ printf "%s" "$1" | sha256sum | cut -c1-64; }; . "$0"; echo ok',
                        os.path.join(ROOT, app, "exports.sh")], capture_output=True, text=True)
    check(f"{app}/exports.sh sources cleanly under set -euo pipefail", r.returncode == 0 and r.stdout.strip().endswith("ok"), r.stderr)

print("tor start script")
script = node["tor"]["command"][0].replace("$$", "$")
check("tor starts through the script (entrypoint /bin/sh -c)", node["tor"].get("entrypoint") == ["/bin/sh", "-c"])
d = tempfile.mkdtemp()
fake = os.path.join(d, "bin")
os.makedirs(fake)
open(os.path.join(fake, "tor"), "w").write('#!/bin/sh\n'
    'if [ "$1" = "--quiet" ] && [ "$2" = "--hash-password" ]; then echo "16:ABCDEF0123456789"; exit 0; fi\n'
    'printf "%s\\n" "$@" > "$TOR_ARGS"\n')
os.chmod(os.path.join(fake, "tor"), 0o755)
open(os.path.join(d, "torrc"), "w").write("SocksPort 0.0.0.0:9050\nControlPort 0.0.0.0:9051\n"
                                          "HashedControlPassword 16:A1B2C3D4E5F6071860237E01C843C93CBED7775F6EFAB7C1B5476AEB28\nDataDirectory /data\n")
run = script.replace("/etc/tor/torrc", os.path.join(d, "torrc")).replace("/tmp/torrc", os.path.join(d, "torrc.run"))
base = dict(os.environ, PATH=fake + ":" + os.environ["PATH"], TOR_ARGS=os.path.join(d, "args"))
r = subprocess.run(["/bin/sh", "-c", run], env=dict(base, TOR_CONTROL_PASS="x" * 64), capture_output=True, text=True)
args = open(os.path.join(d, "args")).read().split("\n") if os.path.exists(os.path.join(d, "args")) else []
check("with a password: tor is started with this Umbrel's hash", r.returncode == 0 and "HashedControlPassword" in args
      and "16:ABCDEF0123456789" in args, (r.returncode, r.stderr, args))
check("...from a torrc copy without the old hash", os.path.exists(os.path.join(d, "torrc.run"))
      and "HashedControlPassword" not in open(os.path.join(d, "torrc.run")).read()
      and "ControlPort 0.0.0.0:9051" in open(os.path.join(d, "torrc.run")).read())
for label, envx in (("unset", {}), ("empty", {"TOR_CONTROL_PASS": ""})):
    os.path.exists(os.path.join(d, "args")) and os.remove(os.path.join(d, "args"))
    e = dict(base, **envx)
    e.pop("TOR_CONTROL_PASS", None) if label == "unset" else None
    r = subprocess.run(["/bin/sh", "-c", run], env=e, capture_output=True, text=True)
    check(f"no password ({label}): tor is not started at all", r.returncode == 1 and not os.path.exists(os.path.join(d, "args")), (r.returncode, r.stderr))

print()
if FAILURES:
    print("FAILED: %d" % len(FAILURES)); sys.exit(1)
print("all app secret checks passed")
