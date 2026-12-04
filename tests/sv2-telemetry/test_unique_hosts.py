#!/usr/bin/env python3
"""Every app here reaches other containers by a name nobody else can own.

On umbrelOS every app shares umbrel_main_network, and Docker answers a bare
service name ("fulcrum", "sv2-bridge", "db", ...) with ANY container that has
that alias, so two apps with a same-named service can reach each other's
containers by mistake. The Bitcoin Fulcrum app also has a "fulcrum" service;
the Cash SV2 pool found its bridge as "sv2-bridge". Use the container name
(<app-id>_<service>_1) or an exported IP instead.

Also checks the fulcrum-info image takes its upstreams from settings: the
template has no hardcoded host, and 16-settings.envsh validates the values
(it runs inside nginx's set -e entrypoint, and its output becomes config).

Python 3 + PyYAML + sh (CI).
"""
import os, re, subprocess, sys
import yaml

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
FAILURES = []


def check(name, cond, detail=""):
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else "  -> " + str(detail)[:300]))
    if not cond:
        FAILURES.append(name)


SHARED = {"fulcrum", "sv2-bridge", "bridge", "bitcoind", "db", "api", "web", "pool", "sv2-pool", "dashboard", "tor", "init"}
HOST = re.compile(r"^(?:[a-z]+://)?([A-Za-z0-9._-]+):\d+")

print("no bare service names in what the apps connect to")
for app in ("sslabs-bitcoin-cash-node", "sslabs-solostrike-cash", "sslabs-fulcrum", "sslabs-bch-explorer"):
    for svc, cfg in yaml.safe_load(open(os.path.join(ROOT, app, "docker-compose.yml")))["services"].items():
        env = cfg.get("environment") or {}
        env = env if isinstance(env, dict) else dict(e.split("=", 1) for e in env)
        for key, val in env.items():
            m = HOST.match(str(val))
            host = m.group(1) if m else (str(val).strip() if key.endswith("_HOST") else None)
            if host:
                check(f"{app}/{svc} {key} -> {host}", host not in SHARED, val)
        if svc == "sv2-pool":
            check("Cash sv2-pool reaches the bridge by container name",
                  env.get("BRIDGE_ADDR") == "sslabs-solostrike-cash_sv2-bridge_1:8443", env.get("BRIDGE_ADDR"))
        if app == "sslabs-solostrike-cash" and svc == "dashboard":
            check("Cash dashboard reads SV2 stats by container name",
                  env.get("SV2_MON_URL") == "http://sslabs-solostrike-cash_sv2-pool_1:9090", env.get("SV2_MON_URL"))
        if app == "sslabs-bitcoin-cash-node" and svc == "web":
            check("node dashboard reaches bitcoind by container name (the Bitcoin app has a bitcoind too)",
                  env.get("RPC_HOST") == "sslabs-bitcoin-cash-node_bitcoind_1", env.get("RPC_HOST"))
        if app == "sslabs-fulcrum" and svc == "web":
            check("Fulcrum page: stats by container name", env.get("FULCRUM_STATS_URL") == "http://sslabs-fulcrum_fulcrum_1:8081", env)
            check("Fulcrum page: node by container name", env.get("NODE_RPC_URL") == "http://sslabs-bitcoin-cash-node_bitcoind_1:8332", env)

print("fulcrum-info takes its upstreams from settings")
web = os.path.join(ROOT, "sslabs-fulcrum", "web")
tpl = open(os.path.join(web, "default.conf.in")).read()
check("/tip upstream comes from NODE_RPC_URL", "set $node_upstream ${NODE_RPC_URL};" in tpl)
check("/stats upstream comes from FULCRUM_STATS_URL", "set $fulcrum_upstream ${FULCRUM_STATS_URL};" in tpl)
check("no hardcoded host or login left in the template",
      not re.search(r"set \$\w+ https?://", tpl) and not re.search(r'Basic [A-Za-z0-9+/=]{8,}"', tpl), tpl)
dockerfile = open(os.path.join(web, "Dockerfile")).read()
filt = re.search(r'^ENV NGINX_ENVSUBST_FILTER="?([^"\n]+)"?', dockerfile, re.M)
check("the envsubst filter covers exactly the three settings",
      bool(filt) and set(filt.group(1).split("|")) == {"RPC_BASIC_AUTH", "NODE_RPC_URL", "FULCRUM_STATS_URL"}, filt and filt.group(1))
check("the settings script is installed and executable",
      "COPY 16-settings.envsh /docker-entrypoint.d/16-settings.envsh" in dockerfile
      and "chmod 755 /docker-entrypoint.d/16-settings.envsh" in dockerfile)


def settings(**env):
    r = subprocess.run(["sh", "-c", 'set -e; . "$0"; printf "%s\\n%s\\n%s\\n" "$NODE_RPC_URL" "$FULCRUM_STATS_URL" "$RPC_BASIC_AUTH"',
                        os.path.join(web, "16-settings.envsh")], env=dict(PATH=os.environ["PATH"], **env), capture_output=True, text=True)
    return r.returncode, r.stdout.split("\n")[:3], r.stderr


rc, out, _ = settings()
check("no settings: community defaults, sourced under set -e",
      rc == 0 and out[0] == "http://sslabs-bitcoin-cash-node_bitcoind_1:8332" and out[1] == "http://sslabs-fulcrum_fulcrum_1:8081", (rc, out))
rc, out, _ = settings(NODE_RPC_URL="http://10.21.21.50:8332", FULCRUM_STATS_URL="http://fulcrum-bch_fulcrum_1:8081",
                      RPC_USER="umbrel", RPC_PASS="pw")
check("App Store settings are taken as given", rc == 0 and out[0] == "http://10.21.21.50:8332"
      and out[1] == "http://fulcrum-bch_fulcrum_1:8081" and out[2] == "dW1icmVsOnB3", (rc, out))
rc, out, err = settings(NODE_RPC_URL='http://x; return 200 "pwned"', FULCRUM_STATS_URL="fulcrum:8081")
check("malformed values fall back to the defaults (no config injection)", rc == 0
      and out[0] == "http://sslabs-bitcoin-cash-node_bitcoind_1:8332" and out[1] == "http://sslabs-fulcrum_fulcrum_1:8081"
      and err.count("using the default") == 2, (rc, out, err))

print()
if FAILURES:
    print("FAILED: %d" % len(FAILURES)); sys.exit(1)
print("all unique-host checks passed")
