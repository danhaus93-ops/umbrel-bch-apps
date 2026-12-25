#!/usr/bin/env python3
"""The address the node gives out, on a home network whose public address changes (29.1.52).

Up to 29.1.51 the dashboard wrote the public address into bitcoin.conf as externalip.
bitcoind reads that only when it starts, so after the internet line got a new address the
node went on giving out the old one: Gavin's had no inbound peer for 16 hours, with its
port open and forwarded (2026-12-24). And with all traffic over Tor it was given out too.

A small internet out of network namespaces, with the real programs in it:

    home 10.77.0.2 (the node and its dashboard) -- router -- world 44.77.0.0/24 (two peers)

The router hides the home network behind one public address and forwards port 8335, as a
home router does; then it gets another one. bitcoind comes out of the image under test and
is started by the app's own start script (from its compose file), in regtest.

  - the old way, to see that this test would notice: it still gives out the old address
  - now: the first start after the update takes externalip out of the settings; every peer
    is given the address the router has, with port 8335, and after the router got another
    one that one, without a restart; the old one is never named again
  - both of them can be reached from the world, on the port that is given out
  - the dashboard shows the address of the moment, and none over Tor
  - with all traffic over Tor (a stand-in SOCKS proxy) the node gives out no address at all,
    and none is in its settings

    sudo python3 tests/bchn/test_own_address.py --image IMAGE       (needs docker, node, npm)
"""
import argparse
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOME, ROUTER = '10.77.0.2', '10.77.0.1'
ONE, TWO = '44.77.0.5', '44.77.0.9'              # the router's public address, and the one it gets later
PEERS = ['44.77.0.50', '44.77.0.51']
USER, PASS, KEY = 'umbrel', 'test-rpc-password', 'k' * 64
ap = argparse.ArgumentParser()
ap.add_argument('--image', required=True)
args = ap.parse_args()
failures, procs = [], []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + ('' if ok or detail == '' else f'   [{str(detail)[:900]}]'), flush=True)
    if not ok:
        failures.append(name)
    return ok


def sh(*cmd, check=True, **k):
    r = subprocess.run(cmd, capture_output=True, text=True, **k)
    if check and r.returncode:
        raise SystemExit(f'{" ".join(cmd)}: {r.stdout}{r.stderr}')
    return r


def inside(ns, *cmd, **k):
    p = subprocess.Popen(['ip', 'netns', 'exec', ns, *cmd], start_new_session=True, **k)
    procs.append(p)
    return p


def stop(p, sig=signal.SIGTERM, wait_s=60):
    if p.poll() is None:
        os.killpg(p.pid, sig)
        try:
            p.wait(wait_s)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()


def until(what, f, timeout=120):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            last = f()
            if last:
                return last
        except Exception as e:      # not up yet
            last = e
        time.sleep(1)
    raise SystemExit(f'waited {timeout} s for {what}: {last}')


def curl(ns, url, body=None, headers=()):
    cmd = ['ip', 'netns', 'exec', ns, 'curl', '-s', '-m', '20', *[x for h in headers for x in ('-H', h)], url]
    if body is not None:
        cmd += ['-H', 'Content-Type: application/json', '--data-binary', json.dumps(body)]
    return json.loads(sh(*cmd).stdout)


def rpc(ns, port, method, *params):
    auth = base64.b64encode(f'{USER}:{PASS}'.encode()).decode()
    r = curl(ns, f'http://127.0.0.1:{port}/', {'method': method, 'params': list(params), 'id': 1}, [f'Authorization: Basic {auth}'])
    if r.get('error'):
        raise RuntimeError(r['error'])
    return r['result']


# ---- the little internet ----------------------------------------------------------------
def network():
    for ns in ('t-home', 't-router', 't-world'):
        sh('ip', 'netns', 'del', ns, check=False)
        sh('ip', 'netns', 'add', ns)
        sh('ip', '-n', ns, 'link', 'set', 'lo', 'up')
    for a, b, na, nb in (('tv-home', 'tv-lan', 't-home', 't-router'), ('tv-world', 'tv-wan', 't-world', 't-router')):
        sh('ip', 'link', 'add', a, 'type', 'veth', 'peer', 'name', b)
        sh('ip', 'link', 'set', a, 'netns', na)
        sh('ip', 'link', 'set', b, 'netns', nb)
    for ns, dev, addr in (('t-home', 'tv-home', f'{HOME}/24'), ('t-router', 'tv-lan', f'{ROUTER}/24'), ('t-router', 'tv-wan', f'{ONE}/24'), ('t-router', 'tv-wan', f'{TWO}/24'),
                          *[('t-world', 'tv-world', f'{p}/24') for p in PEERS]):
        sh('ip', '-n', ns, 'addr', 'add', addr, 'dev', dev)
        sh('ip', '-n', ns, 'link', 'set', dev, 'up')
    sh('ip', '-n', 't-home', 'route', 'add', 'default', 'via', ROUTER)
    sh('ip', 'netns', 'exec', 't-router', 'sysctl', '-qw', 'net.ipv4.ip_forward=1')
    public(ONE)


def public(addr):
    """the address the internet line has now"""
    nat = ['ip', 'netns', 'exec', 't-router', 'iptables', '-t', 'nat']
    sh(*nat, '-F')
    sh(*nat, '-A', 'POSTROUTING', '-s', '10.77.0.0/24', '-o', 'tv-wan', '-j', 'SNAT', '--to-source', addr)
    sh(*nat, '-A', 'PREROUTING', '-d', addr, '-p', 'tcp', '--dport', '8335', '-j', 'DNAT', '--to-destination', f'{HOME}:8335')


# ---- the programs -----------------------------------------------------------------------
work = tempfile.mkdtemp(prefix='own-address-')
os.chmod(work, 0o755)
BIN = f'{work}/bin'
os.mkdir(BIN)
sh('docker', 'rm', '-f', 'own-address-image', check=False)
sh('docker', 'create', '--name', 'own-address-image', args.image)
for b in ('bitcoind', 'bitcoin-cli'):
    sh('docker', 'cp', f'own-address-image:/usr/local/bin/{b}', f'{BIN}/{b}')
sh('docker', 'rm', '-f', 'own-address-image')


def app_service():
    """the node as the app's compose file has it: its start script and its flags"""
    ovr = f'{work}/ovr.yml'
    open(ovr, 'w').write('services:\n  app_proxy:\n    image: getumbrel/app-proxy:test\n')
    env = dict(os.environ, APP_DATA_DIR='/x', APP_PASSWORD=KEY, DEVICE_DOMAIN_NAME='umbrel.local', APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER=USER, APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS=PASS,
               APP_SSLABS_BITCOIN_CASH_NODE_TOR_CONTROL_PASS='tor', APP_SSLABS_BITCOIN_CASH_NODE_TOR_IP='10.21.22.50', APP_SSLABS_BITCOIN_CASH_NODE_NODE_IP='10.21.21.50')
    r = sh('docker', 'compose', '-f', f'{REPO}/sslabs-bitcoin-cash-node/docker-compose.yml', '-f', ovr, 'config', '--format', 'json', env=env)
    return json.loads(r.stdout)['services']['bitcoind']


SVC = app_service()
ENTRY = [a.replace('$$', '$') for a in SVC['entrypoint']]
FLAGS = [a.replace('$$', '$') for a in SVC['command'] if not a.startswith('-datadir=')]
DATA = f'{work}/node'
CONF = f'{DATA}/bitcoin.conf'
LOG = f'{DATA}/regtest/debug.log'
RPC = 18443


def node(script=True):
    """the node under test; script=False: bitcoind alone, as before the start script knew of this"""
    flags = [f'-datadir={DATA}', *FLAGS, '-regtest', '-debug=net', '-logtimemicros', *[f'-addnode={p}:18444' for p in PEERS], '-dnsseed=0']
    cmd = [ENTRY[0], ENTRY[1], ENTRY[2], ENTRY[3], *flags] if script else ['bitcoind', *flags, '-txindex=1']
    p = inside('t-home', 'env', f'PATH={BIN}:{os.environ["PATH"]}', f'NODE_DATA_DIR={DATA}', *cmd, stdout=open(f'{work}/node.out', 'a'), stderr=subprocess.STDOUT)
    until('the node', lambda: rpc('t-home', RPC, 'getblockchaininfo'))
    return p


def said(since=0):
    """the addresses the node gave out, from its own log: [ip:port, ...]"""
    with open(LOG, errors='replace') as f:
        f.seek(since)
        return re.findall(r'advertising address (\S+)', f.read())


def peers_up(n=2):
    return until(f'{n} peers', lambda: len([p for p in rpc('t-home', RPC, 'getpeerinfo') if not p['inbound'] and p.get('version')]) >= n, 150)


def line_drops():
    """a new address on the line: every connection made with the old one is dead"""
    for port in (18001, 18002):
        for p in rpc('t-world', port, 'getpeerinfo'):
            if p['inbound'] and p['addr'].split(':')[0] in (ONE, TWO):
                rpc('t-world', port, 'disconnectnode', p['addr'])
    time.sleep(3)
    for p in PEERS:                 # it would by itself, within a minute
        rpc('t-home', RPC, 'addnode', f'{p}:18444', 'onetry')


def reachable(addr):
    return sh('ip', 'netns', 'exec', 't-world', 'bash', '-c', f'timeout 8 bash -c "</dev/tcp/{addr}/8335"', check=False).returncode == 0


SOCKS = r'''
import socket, struct, sys, threading
s = socket.create_server((sys.argv[1], 9050))
def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d: break
            b.sendall(d)
    except OSError: pass
    for x in (a, b):
        try: x.close()
        except OSError: pass
def serve(c):
    n = c.recv(2)[1]; m = c.recv(n)
    if 2 in m and 0 not in m:
        c.sendall(b'\x05\x02'); v = c.recv(2); c.recv(v[1]); l = c.recv(1)[0]; c.recv(l); c.sendall(b'\x01\x00')
    else: c.sendall(b'\x05\x00')
    h = c.recv(4)
    host = socket.inet_ntoa(c.recv(4)) if h[3] == 1 else c.recv(c.recv(1)[0]).decode()
    port = struct.unpack('>H', c.recv(2))[0]
    try: o = socket.create_connection((host, port), 10)
    except OSError: c.sendall(b'\x05\x05\x00\x01' + b'\0' * 6); c.close(); return
    c.sendall(b'\x05\x00\x00\x01' + b'\0' * 6)
    threading.Thread(target=pipe, args=(c, o), daemon=True).start(); pipe(o, c)
while True:
    c, _ = s.accept(); threading.Thread(target=serve, args=(c,), daemon=True).start()
'''


def main():
    network()
    for i, ip in enumerate(PEERS):
        os.mkdir(f'{work}/peer{i}')
        inside('t-world', f'{BIN}/bitcoind', '-regtest', f'-datadir={work}/peer{i}', f'-bind={ip}:18444', '-listen=1', f'-rpcport={18001 + i}', f'-rpcuser={USER}', f'-rpcpassword={PASS}', '-dnsseed=0',
               '-discover=0', *(['-connect=0'] if i == 0 else [f'-connect={PEERS[0]}:18444']), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    until('the peers', lambda: all(rpc('t-world', p, 'getblockchaininfo') for p in (18001, 18002)))
    # a fresh block: a node still downloading the chain gives out no address
    rpc('t-world', 18001, 'generatetoaddress', 1, rpc('t-world', 18001, 'getnewaddress'))
    os.mkdir(DATA)
    OLD = f'# Managed by the Bitcoin Cash Node dashboard (Tor settings)\n# tor disabled\nexternalip={ONE}:8335\n'

    print('--- the old way', flush=True)
    open(CONF, 'w').write(OLD)
    p = node(script=False)
    peers_up()
    until('the chain', lambda: rpc('t-home', RPC, 'getblockchaininfo')['initialblockdownload'] is False)
    line_drops()
    peers_up()
    until('an address given out', said)
    check('up to 29.1.51 it gives out what is in its settings', set(said()) == {f'{ONE}:8335'}, said())
    at = os.path.getsize(LOG)
    public(TWO)
    line_drops()
    peers_up()
    until('an address given out again', lambda: said(at))
    check('  and after the line got a new address, the old one still: the bug', set(said(at)) == {f'{ONE}:8335'}, said(at))
    stop(p)
    public(ONE)

    print('--- now', flush=True)
    at = os.path.getsize(LOG)
    p = node()
    check('the first start takes the fixed address out of the settings', 'externalip' not in open(CONF).read() and 'took the fixed public address out of bitcoin.conf' in open(f'{work}/node.out').read(), open(CONF).read())
    check('  and nothing else', open(CONF).read() == OLD.split('externalip')[0], open(CONF).read())
    peers_up()
    until('an address given out', lambda: said(at))
    check('every peer is given the address the line has, with the port the router forwards', set(said(at)) == {f'{ONE}:8335'}, said(at))
    check('  where the world does find the node', reachable(ONE))

    sh('npm', 'ci', '--omit=dev', '--no-audit', '--no-fund', cwd=f'{REPO}/dashboard')
    open(CONF, 'a').write(f'externalip={ONE}:8335\n')
    env = dict(PORT='3000', NODE_CONF_PATH=CONF, RPC_HOST='127.0.0.1', RPC_PORT=str(RPC), RPC_USER=USER, RPC_PASS=PASS, TOR_IP=HOME, APP_PASSWORD=KEY, APP_VERSION='test', PUBLIC_HOST='umbrel.local', STORAGE_MODE_SWITCH='on')
    dash = inside('t-home', 'env', *[f'{k}={v}' for k, v in env.items()], shutil.which('node'), f'{REPO}/dashboard/server.js', stdout=open(f'{work}/dash.out', 'a'), stderr=subprocess.STDOUT)
    status = lambda: curl('t-home', 'http://127.0.0.1:3000/api/status')['node']          # noqa: E731
    until('the dashboard', status)
    check('the dashboard takes it out as well, and does not write it again', 'externalip' not in open(CONF).read(), open(CONF).read())
    shown = until('the address on the page', lambda: status().get('externalip'))
    check('  and shows the one the peers see', shown == ONE and status()['torMode'] == 'off', shown)

    print('--- the line gets a new address', flush=True)
    at = os.path.getsize(LOG)
    public(TWO)
    line_drops()
    peers_up()
    until('an address given out', lambda: said(at))
    check('every peer is given the new one, without a restart', set(said(at)) == {f'{TWO}:8335'} and p.poll() is None, said(at))
    check('  where the world finds the node', reachable(TWO) and not reachable(ONE))
    until('the new address on the page', lambda: status().get('externalip') == TWO, 90)
    check('the page shows it, too', status()['externalip'] == TWO, status()['externalip'])

    print('--- all traffic over Tor', flush=True)
    open(f'{work}/socks.py', 'w').write(SOCKS)
    inside('t-home', sys.executable, f'{work}/socks.py', HOME)
    time.sleep(1)
    at = os.path.getsize(LOG)
    r = curl('t-home', 'http://127.0.0.1:3000/api/tor', {'mode': 'full'}, [f'x-api-key: {KEY}'])
    check('the dashboard sets it', r.get('ok') is True and re.search(r'^proxy=', open(CONF).read(), re.M) is not None, (r, open(CONF).read()))
    check('  with no address in the settings', 'externalip' not in open(CONF).read(), open(CONF).read())
    p.wait(60)                      # it stops the node; Docker starts it again
    p = node()
    peers_up()
    time.sleep(6)
    line_drops()
    peers_up()
    time.sleep(20)
    check('the node gives out no address of the home', said(at) == [], said(at))
    check('  and does not think it has one', [a for a in rpc('t-home', RPC, 'getnetworkinfo')['localaddresses'] if '.onion' not in a['address']] == [], rpc('t-home', RPC, 'getnetworkinfo')['localaddresses'])
    check('the page shows none', status()['externalip'] is None and status()['torMode'] == 'full', status())
    r = curl('t-home', 'http://127.0.0.1:3000/api/tor', {'mode': 'onion'}, [f'x-api-key: {KEY}'])
    p.wait(60)
    at = os.path.getsize(LOG)
    p = node()
    peers_up()
    until('an address given out', lambda: said(at))
    check('back to the onion add-on: the address of the line again', set(said(at)) == {f'{TWO}:8335'} and 'externalip' not in open(CONF).read(), (said(at), open(CONF).read()))
    stop(dash)
    stop(p)


try:
    main()
finally:
    for q in reversed(procs):
        stop(q, wait_s=20)
    if failures or sys.exc_info()[0]:
        for f in ('node.out', 'dash.out'):
            if os.path.exists(f'{work}/{f}'):
                print(f'===== {f}\n' + open(f'{work}/{f}', errors='replace').read()[-5000:])
    for ns in ('t-home', 't-router', 't-world'):
        sh('ip', 'netns', 'del', ns, check=False)
print(f'\n{len(failures)} failed: ' + '; '.join(failures) if failures else '\nall passed')
sys.exit(1 if failures else 0)
