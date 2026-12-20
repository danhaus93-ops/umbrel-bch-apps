#!/usr/bin/env python3
"""LoneStrike Cash Dev runs on either Bitcoin Cash Node (1.5.15 / node 29.1.49).

- Cash Dev depends on the App Store's node (bitcoin-cash-node); LoneStrike
  Labs' node implements it, and exports the App Store node's names for every
  setting Cash Dev's compose file reads.
- What umbrelOS hands the compose file, sourced the way it sources it, in each
  case: the App Store's node chosen, LoneStrike Labs' node chosen, and an
  update from 1.5.14 with no node chosen (no node's exports.sh at all), where
  Cash Dev's own exports.sh must find LoneStrike Labs' node, with its login.
- Every part of Cash Dev reaches the node through those settings: no node
  address or login is left hardcoded.
- Its ports leave room for the App Store's LoneStrike Cash (3023, 3383,
  33333) and ThunderHub (3000): web 3028, Stratum V1 3335, Stratum V2 33335.

The e2e (tests/cash-app/test_cash_app.py) runs the app on both nodes.
Python 3 + PyYAML + bash + openssl.
"""
import os, re, sys
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tests", "cash-app"))
import umbrel_env as u  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond or detail == "" else "  -> " + str(detail)[:300]))
    if not cond:
        FAILURES.append(name)


def manifest(app):
    return yaml.safe_load(open(os.path.join(ROOT, app, "umbrel-app.yml")))


CASH, NODE = "sslabs-solostrike-cash", "sslabs-bitcoin-cash-node"
NODE_HOST = "sslabs-bitcoin-cash-node_bitcoind_1"
cash_m, node_m = manifest(CASH), manifest(NODE)
compose_text = open(os.path.join(ROOT, CASH, "docker-compose.yml")).read()
services = yaml.safe_load(compose_text)["services"]

print("the manifests")
check("Cash Dev is named LoneStrike Cash Dev", cash_m.get("name") == "LoneStrike Cash Dev", cash_m.get("name"))
check("Cash Dev depends on the App Store's node, which either node satisfies",
      cash_m.get("dependencies") == ["bitcoin-cash-node"], cash_m.get("dependencies"))
check("LoneStrike Labs' node stands in for the App Store's (implements: bitcoin-cash-node)",
      node_m.get("implements") == ["bitcoin-cash-node"], node_m.get("implements"))
check("the node itself depends on nothing", node_m.get("dependencies") == [], node_m.get("dependencies"))

print("what umbrelOS hands the compose file, sourced as umbrelOS sources it")
used = sorted(set(re.findall(r"\$\{(APP_BITCOIN_CASH_NODE_[A-Z_]+)\}", compose_text)))
check("Cash Dev reads the node's settings by the App Store node's names", len(used) >= 5, used)
store_node = u.sourced(u.STORE_NODE)
ls_node = u.sourced(u.LS_NODE)
check("the App Store node's exports.sh (fixture) sets each of them", all(store_node.get(v) for v in used),
      [v for v in used if not store_node.get(v)])
check("LoneStrike Labs' node sets each of them too", all(ls_node.get(v) for v in used), [v for v in used if not ls_node.get(v)])
check("and every other setting the App Store's node exports, but its Tor control password",
      all(ls_node.get(k) for k in store_node if k != "APP_BITCOIN_CASH_NODE_TOR_CONTROL_PASS"),
      [k for k in store_node if k != "APP_BITCOIN_CASH_NODE_TOR_CONTROL_PASS" and not ls_node.get(k)])
check("LoneStrike Labs' node: by its container name, with its own per-device login",
      (ls_node.get("APP_BITCOIN_CASH_NODE_NODE_IP"), ls_node.get("APP_BITCOIN_CASH_NODE_RPC_USER"),
       ls_node.get("APP_BITCOIN_CASH_NODE_RPC_PASS")) == (NODE_HOST, "lonestrike", u.derive("sslabs-bitcoin-cash-node-rpc-pass")),
      ls_node.get("APP_BITCOIN_CASH_NODE_NODE_IP"))
check("the login it hands on is the one the node runs with",
      ls_node.get("APP_BITCOIN_CASH_NODE_RPC_PASS") == ls_node.get("APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS")
      and ls_node.get("APP_BITCOIN_CASH_NODE_RPC_USER") == ls_node.get("APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER"))
node_cmd = yaml.safe_load(open(os.path.join(ROOT, NODE, "docker-compose.yml")))["services"]["bitcoind"]["command"]
check("which is the node's -rpcuser/-rpcpassword, on 0.0.0.0, with ZMQ on 28332",
      "-rpcuser=${APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER}" in node_cmd and "-rpcpassword=${APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS}" in node_cmd
      and "-rpcbind=0.0.0.0" in node_cmd and "-zmqpubhashblock=tcp://0.0.0.0:28332" in node_cmd, node_cmd)

cases = {
    "the App Store's node chosen": (u.sourced(u.STORE_NODE, u.CASH), store_node),
    "LoneStrike Labs' node chosen": (u.sourced(u.LS_NODE, u.CASH), ls_node),
    # umbrelOS looks for the App Store node's exports.sh in its own folder: not installed, there is none
    "updated from 1.5.14, no node chosen": (u.sourced("/nonexistent/app-data/bitcoin-cash-node/exports.sh", u.CASH), ls_node),
}
for tag, (got, want) in cases.items():
    check(f"{tag}: Cash Dev gets that node's address, ports and login",
          all(got.get(v) == want.get(v) for v in used), {v: got.get(v) for v in used if "PASS" not in v})
check("the App Store's node: at its fixed address, with its own login (not LoneStrike Labs')",
      cases["the App Store's node chosen"][0].get("APP_BITCOIN_CASH_NODE_NODE_IP") == "10.21.21.50"
      and cases["the App Store's node chosen"][0].get("APP_BITCOIN_CASH_NODE_RPC_USER") == "umbrel")
check("an earlier app's settings are kept (':=', as Bitcoin Knots does)",
      u.sourced(u.STORE_NODE, u.LS_NODE).get("APP_BITCOIN_CASH_NODE_NODE_IP") == "10.21.21.50")

print("no node address or login left hardcoded")
for svc, cfg in services.items():
    env = cfg.get("environment") or {}
    env = env if isinstance(env, dict) else dict(e.split("=", 1) for e in env)
    for k, v in env.items():
        check(f"{svc} {k}: not LoneStrike Labs' node by name", NODE_HOST not in str(v), v)
        check(f"{svc} {k}: not the node's own setting names", "APP_SSLABS_BITCOIN_CASH_NODE" not in str(v), v)
for svc, keys in (("api", ("BITCOIN_RPC_HOST", "BITCOIN_RPC_PORT", "BITCOIN_RPC_USER", "BITCOIN_RPC_PASS", "BITCOIN_ZMQ_HASHBLOCK")),
                  ("pool", ("RPC_HOST", "RPC_PORT", "RPC_USER", "RPC_PASS", "ZMQ_ENDPOINT")),
                  ("dashboard", ("RPC_HOST", "RPC_PORT", "RPC_USER", "RPC_PASS")),
                  ("sv2-bridge", ("BCHN_RPC_URL", "BCHN_RPC_USER", "BCHN_RPC_PASS", "ZMQ_ADDR"))):
    env = services[svc].get("environment") or {}
    check(f"{svc}: reaches the chosen node", all("${APP_BITCOIN_CASH_NODE_" in str(env.get(k, "")) for k in keys),
          {k: env.get(k) for k in keys})

print("the ports leave room for the App Store's LoneStrike Cash")
store_ports = {3000, 3023, 3383, 33333}     # ThunderHub's web; LoneStrike Cash's web, SV1 and SV2
host = set()
for svc, cfg in services.items():
    for p in cfg.get("ports") or []:
        host.add(int(str(p).split(":")[0]))
check("its web page is on 3028", cash_m.get("port") == 3028, cash_m.get("port"))
check("its miners' ports are 3335 (SV1) and 33335 (SV2)", host == {3335, 33335}, sorted(host))
check("none of them is the App Store's LoneStrike Cash's or ThunderHub's", not (host | {cash_m.get("port")}) & store_ports,
      sorted((host | {cash_m.get("port")}) & store_ports))
api_env = services["api"]["environment"]
check("the dashboard tells miners SV2 is on 33335", api_env.get("STRATUM_PORT_SV2") == "33335", api_env.get("STRATUM_PORT_SV2"))
check("and SV1 on 3335", api_env.get("STRATUM_PORT") == "3335", api_env.get("STRATUM_PORT"))
check("the SV2 pool still listens on 33333 in its container (where the port light checks it)",
      services["sv2-pool"]["ports"] == ["33335:33333"], services["sv2-pool"]["ports"])

print()
if FAILURES:
    print("FAILED: %d" % len(FAILURES)); sys.exit(1)
print("all either-node checks passed")
