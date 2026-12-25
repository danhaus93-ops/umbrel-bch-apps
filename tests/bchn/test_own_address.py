#!/usr/bin/env python3
"""The address the node gives out, on a home network whose public address changes (29.1.52).

Up to 29.1.51 the dashboard wrote the public address into bitcoin.conf as externalip.
bitcoind reads that only when it starts, so after the internet line got a new address the
node went on giving out the old one: Gavin's had no inbound peer for 16 hours, with its
port open and forwarded (2026-12-24). And with all traffic over Tor it was given out too.

Leaving it out is not enough. Next to a .onion address BCHN puts the .onion's port, always
the chain's default (8333), behind the public address, and the app's default setting
("Onion add-on") had one. So the node has one only with "All traffic via Tor" now. There it
has to lead to the node, too: BCHN has Tor pass its peers on to 127.0.0.1, and Tor runs in
a container of its own.

A small internet out of network namespaces, with the real programs in it:

    home 10.77.0.2 (the node and its dashboard) -- router -- world 44.77.0.0/24 (two peers)

The router hides the home network behind one public address and forwards port 8335, as a
home router does; then it gets another one. A stand-in for Tor (its proxy and its control
port) runs on the router: another machine to the node, as Tor's container is. bitcoind is
the image's, started by the app's own start script (from its compose file), in regtest.

  - the old way, to see that this test would notice: it still gives out the old address
  - without externalip but with a .onion: the right address, with the wrong port
  - now, from the settings the old version left: every peer is given the address the line
    has, with port 8335, and after the line got another one that one, without a restart;
    never the old one, never another port
  - both of them can be reached from the world, on the port that is given out
  - the dashboard shows the address of the moment, and none over Tor
  - with all traffic over Tor the node gives out its .onion and nothing else, and what it
    tells Tor to do with its peers leads to the node, the only way in then; they all come
    in from Tor's address, so the page never blocks that one

    sudo python3 tests/bchn/test_own_address.py --image IMAGE       (needs docker, node, npm)
    sudo python3 tests/bchn/test_own_address.py --bin DIR           (a bitcoind of one's own)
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
TOR = ROUTER                                     # on another machine than the node
ONE, TWO = '44.77.0.5', '44.77.0.9'              # the router's public address, and the one it gets later
PEERS = ['44.77.0.50', '44.77.0.51']
USER, PASS, KEY = 'umbrel', 'test-rpc-password', 'k' * 64
ap = argparse.ArgumentParser()
g = ap.add_mutually_exclusive_group(required=True)
g.add_argument('--image')
g.add_argument('--bin')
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
        raise RuntimeError(f'{" ".join(cmd)}: {r.stdout}{r.stderr}')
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
        time.sleep(0.5)
    raise RuntimeError(f'waited {timeout} s for {what}: {last}')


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
SPACES = ('t-home', 't-router', 't-world')


def network():
    for ns in SPACES:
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


def reaches(ns, addr, port):
    return sh('ip', 'netns', 'exec', ns, 'timeout', '8', 'bash', '-c', f'</dev/tcp/{addr}/{port}', check=False).returncode == 0


# Tor's proxy (9050) and its control port (9051), where bitcoind asks for a .onion address.
# What it asks for goes into a file. The address is made up, and right in form.
TORISH = r'''
import base64, hashlib, re, socket, struct, sys, threading
socks, ctl = (socket.create_server((sys.argv[1], p)) for p in (9050, 9051))
key = bytes(range(32))
onion = base64.b32encode(key + hashlib.sha3_256(b'.onion checksum' + key + b'\x03').digest()[:2] + b'\x03').decode().lower()
def control(c):
    say = lambda *lines: c.sendall(('\r\n'.join(lines) + '\r\n').encode())
    for line in c.makefile('r'):
        if line.startswith('PROTOCOLINFO'):
            say('250-PROTOCOLINFO 1', '250-AUTH METHODS=HASHEDPASSWORD', '250-VERSION Tor="0.4.9.11"', '250 OK')
        elif line.startswith('ADD_ONION'):
            with open(sys.argv[2], 'a') as f: f.write(re.search(r'Port=(\S+)', line)[1] + '\n')
            say('250-ServiceID=' + onion, '250-PrivateKey=ED25519-V3:' + base64.b64encode(key * 2).decode(), '250 OK')
        else:
            say('250 OK')
def pipe(a, b):
    try:
        while d := a.recv(65536): b.sendall(d)
    except OSError: pass
    for x in (a, b):
        try: x.shutdown(socket.SHUT_RDWR)
        except OSError: pass
def proxy(c):
    ways = c.recv(c.recv(2)[1])
    if 0 in ways: c.sendall(b'\x05\x00')
    else: c.sendall(b'\x05\x02'); c.recv(c.recv(2)[1]); c.recv(c.recv(1)[0]); c.sendall(b'\x01\x00')
    head = c.recv(4)
    if len(head) < 4: return c.close()      # the node went away
    kind = head[3]
    host = socket.inet_ntoa(c.recv(4)) if kind == 1 else c.recv(c.recv(1)[0]).decode()
    port = struct.unpack('>H', c.recv(2))[0]
    try: o = socket.create_connection((host, port), 10)
    except OSError: c.sendall(b'\x05\x05\x00\x01' + bytes(6)); c.close(); return
    c.sendall(b'\x05\x00\x00\x01' + bytes(6))
    threading.Thread(target=pipe, args=(c, o), daemon=True).start(); pipe(o, c)
def serve(s, f):
    while True: threading.Thread(target=f, args=(s.accept()[0],), daemon=True).start()
threading.Thread(target=serve, args=(ctl, control), daemon=True).start()
serve(socks, proxy)
'''


# ---- the programs -----------------------------------------------------------------------
work = tempfile.mkdtemp(prefix='own-address-')
os.chmod(work, 0o755)
BIN = f'{work}/bin'
if args.bin:
    BIN = os.path.abspath(args.bin)
else:
    os.mkdir(BIN)
    sh('docker', 'rm', '-f', 'own-address-image', check=False)
    sh('docker', 'create', '--name', 'own-address-image', args.image)
    for b in ('bitcoind', 'bitcoin-cli'):
        sh('docker', 'cp', f'own-address-image:/usr/local/bin/{b}', f'{BIN}/{b}')
    sh('docker', 'rm', '-f', 'own-address-image')


def app_service():
    """the node as the app's compose file has it: its start script and its flags"""
    ovr = f'{work}/ovr.yml'
    with open(ovr, 'w') as f:
        f.write('services:\n  app_proxy:\n    image: getumbrel/app-proxy:test\n')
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
ASKED = f'{work}/asked-of-tor'
RPC = 18443
# what a dashboard up to 29.1.51 wrote for "Onion add-on", its default
OLD = ('# Managed by the Bitcoin Cash Node dashboard (Tor settings)\n'
       f'onion={TOR}:9050\nlistenonion=1\ntorcontrol={TOR}:9051\ntorpassword=solostrike_tor_ctrl_7f2c\nexternalip={ONE}:8335\n')


def text(path):
    with open(path, errors='replace') as f:
        return f.read()


def settings(s):
    with open(CONF, 'w') as f:
        f.write(s)


def node(script=True):
    """the node under test; script=False: bitcoind alone, as the start script had it up to 29.1.51"""
    flags = [f'-datadir={DATA}', *FLAGS, '-regtest', '-debug=net', '-debug=tor', *[f'-addnode={p}:18444' for p in PEERS], '-dnsseed=0']
    cmd = [*ENTRY, *flags] if script else ['bitcoind', *flags, '-txindex=1']
    with open(f'{work}/node.out', 'a') as out:
        p = inside('t-home', 'env', f'PATH={BIN}:{os.environ["PATH"]}', f'NODE_DATA_DIR={DATA}', *cmd, stdout=out, stderr=subprocess.STDOUT)
    until('the node', lambda: rpc('t-home', RPC, 'getblockchaininfo'))
    until('the chain', lambda: rpc('t-home', RPC, 'getblockchaininfo')['initialblockdownload'] is False)
    return p


def outbound():
    return [p for p in rpc('t-home', RPC, 'getpeerinfo') if not p['inbound'] and p.get('version')]


def given_out(rounds=3):
    """the addresses the node gives its peers when they connect: {ip:port, ...}, from its own log. Every
    round starts as after a new address on the line, with every connection dead (what a peer is told is
    partly drawn by lot, so one round could miss a wrong answer)"""
    at = os.path.getsize(LOG)
    for _ in range(rounds):
        was = {p['id'] for p in outbound()}
        for port in (18001, 18002):
            for p in rpc('t-world', port, 'getpeerinfo'):
                if p['inbound'] and p['addr'].split(':')[0] in (ONE, TWO):
                    rpc('t-world', port, 'disconnectnode', p['addr'])
        until('the connections to end', lambda: not was & {p['id'] for p in outbound()})
        for p in PEERS:             # it would by itself, within a minute
            rpc('t-home', RPC, 'addnode', f'{p}:18444', 'onetry')
        until('both peers', lambda: len({p['addr'] for p in outbound()}) >= 2, 150)
        time.sleep(1.5)             # the second time a peer is told comes with the next round of messages
    with open(LOG, errors='replace') as f:
        f.seek(at)
        return set(re.findall(r'advertising address (\S+)', f.read()))


def main():
    network()
    for i, ip in enumerate(PEERS):
        os.mkdir(f'{work}/peer{i}')
        inside('t-world', f'{BIN}/bitcoind', '-regtest', f'-datadir={work}/peer{i}', f'-bind={ip}:18444', '-listen=1', f'-rpcport={18001 + i}', f'-rpcuser={USER}', f'-rpcpassword={PASS}', '-dnsseed=0',
               '-discover=0', '-listenonion=0', *(['-connect=0'] if i == 0 else [f'-connect={PEERS[0]}:18444']), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    until('the peers', lambda: all(rpc('t-world', p, 'getblockchaininfo') for p in (18001, 18002)))
    # a fresh block (paid to nobody): a node still downloading the chain gives out no address
    rpc('t-world', 18001, 'generatetoaddress', 1, 'mfWxJ45yp2SFn7UciZyNpvDKrzbhyfKrY8')
    until('both of them at it', lambda: rpc('t-world', 18002, 'getblockcount') == 1)
    with open(f'{work}/torish.py', 'w') as f:
        f.write(TORISH)
    open(ASKED, 'w').close()
    with open(f'{work}/tor.out', 'w') as out:
        inside('t-router', sys.executable, f'{work}/torish.py', TOR, ASKED, stdout=out, stderr=subprocess.STDOUT)
    until('the stand-in for Tor', lambda: reaches('t-home', TOR, 9051))
    os.mkdir(DATA)

    print('--- the old way (29.1.51)', flush=True)
    settings(OLD)
    p = node(script=False)
    until('its .onion', lambda: text(ASKED))
    got = given_out(1)
    check('it gives out what is in its settings', got == {f'{ONE}:8335'}, got)
    public(TWO)
    got = given_out()
    check('  and after the line got a new address still the old one: the bug', got == {f'{ONE}:8335'}, got)
    way, to = text(ASKED).split()[-1].split(',')
    check('  its .onion leads nowhere: Tor is told to find the node on its own machine', to.startswith('127.0.0.1:') and not reaches('t-router', *to.split(':')), (way, to))
    stop(p)
    settings(OLD.split('externalip')[0])
    p = node(script=False)
    until('its .onion', lambda: rpc('t-home', RPC, 'getnetworkinfo')['localaddresses'])
    got = given_out(8)
    check('without the address in its settings, and with a .onion: never the port it listens on', got and not any(a.endswith(':8335') for a in got) and f'{TWO}:18444' in got, got)
    stop(p)
    public(ONE)

    print('--- now, from the settings the old version left', flush=True)
    settings(OLD)
    asked = text(ASKED)
    p = node()
    check('the start takes the fixed address out of the settings', text(CONF) == OLD.split('externalip')[0] and 'took the fixed public address out of bitcoin.conf' in text(f'{work}/node.out'), text(CONF))
    got = given_out()
    check('every peer is given the address the line has, with the port the router forwards', got == {f'{ONE}:8335'}, got)
    check('  where the world finds the node', reaches('t-world', ONE, 8335))
    check('  and Tor is not asked for a .onion', text(ASKED) == asked, text(ASKED))

    sh('npm', 'ci', '--omit=dev', '--no-audit', '--no-fund', cwd=f'{REPO}/dashboard')
    settings(OLD)
    env = dict(PORT='3000', NODE_CONF_PATH=CONF, RPC_HOST='127.0.0.1', RPC_PORT=str(RPC), RPC_USER=USER, RPC_PASS=PASS, TOR_IP=TOR, APP_PASSWORD=KEY, APP_VERSION='test', PUBLIC_HOST='umbrel.local', STORAGE_MODE_SWITCH='on')
    with open(f'{work}/dash.out', 'a') as out:
        dash = inside('t-home', 'env', *[f'{k}={v}' for k, v in env.items()], shutil.which('node'), f'{REPO}/dashboard/server.js', stdout=out, stderr=subprocess.STDOUT)

    def status():
        return curl('t-home', 'http://127.0.0.1:3000/api/status')['node']

    def tor_mode(mode):
        """as the page does it: the dashboard writes the settings and stops the node, Docker starts it again"""
        r = curl('t-home', 'http://127.0.0.1:3000/api/tor', {'mode': mode}, [f'x-api-key: {KEY}'])
        p.wait(60)
        q = node()                  # (while it goes down, the page has no answer from it)
        seen = until('the page to see the node again', lambda: status().get('torMode'))
        check(f'the dashboard sets "{mode}"', r.get('ok') is True and seen == mode, (r, seen))
        return q

    until('the dashboard', status)
    check('the dashboard takes it out as well', text(CONF) == OLD.split('externalip')[0], text(CONF))
    shown = until('the address on the page', lambda: status().get('externalip'))
    check('  and shows the one the peers see, and no .onion', shown == ONE and status()['torMode'] == 'onion' and status()['onion'] is None, status())

    print('--- the line gets a new address', flush=True)
    public(TWO)
    got = given_out()
    check('every peer is given the new one, without a restart', got == {f'{TWO}:8335'} and p.poll() is None, got)
    check('  where the world finds the node', reaches('t-world', TWO, 8335) and not reaches('t-world', ONE, 8335))
    check('the page shows it, too', until('the new address on the page', lambda: status().get('externalip') == TWO, 60))

    print('--- all traffic over Tor', flush=True)
    p = tor_mode('full')
    check('with no address in the settings', 'externalip' not in text(CONF) and re.search(rf'^proxy={re.escape(TOR)}:9050$', text(CONF), re.M) is not None, text(CONF))
    until('its .onion', lambda: status()['onion'])
    got = given_out()
    check('the node gives out its .onion and nothing else', got and all(re.fullmatch(r'[a-z2-7]{56}\.onion:18444', a) for a in got), got)
    way, to = text(ASKED).split()[-1].split(',')
    check('Tor is told where it is', to == f'{HOME}:8334', (way, to))
    os.mkdir(f'{work}/peer2')
    peer = inside('t-router', f'{BIN}/bitcoind', '-regtest', f'-datadir={work}/peer2', '-listen=0', f'-connect={to}', '-rpcport=18003', f'-rpcuser={USER}', f'-rpcpassword={PASS}', stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    check('  and a peer that Tor passes on gets in', until('that peer', lambda: [q for q in rpc('t-home', RPC, 'getpeerinfo') if q['inbound'] and q['addr'].startswith(TOR + ':') and q.get('version')], 60))
    check('  but nobody by the forwarded port anymore', not reaches('t-world', TWO, 8335))
    shown = until('that peer on the page', lambda: [q for q in curl('t-home', 'http://127.0.0.1:3000/api/status')['peers_list'] if q['inbound']])[0]
    r = curl('t-home', 'http://127.0.0.1:3000/api/peers/disconnect', {'addr': shown['addr']}, [f'x-api-key: {KEY}'])
    check('  the page knows it for one, and dropping it blocks nobody else', shown['tor'] is True and r.get('ok') is True and r['banned'] is False and rpc('t-home', RPC, 'listbanned') == [], (shown, r))
    stop(peer)
    check('the page shows the .onion, and no address of the home', status()['externalip'] is None and str(status()['onion']).endswith('.onion'), status())

    print('--- and back', flush=True)
    asked = text(ASKED)
    p = tor_mode('onion')
    got = given_out()
    check('the address of the line again, and no .onion', got == {f'{TWO}:8335'} and text(ASKED) == asked and 'externalip' not in text(CONF), (got, text(CONF)))
    check('  where the world finds the node again', reaches('t-world', TWO, 8335))
    p = tor_mode('off')
    got = given_out()
    check('the same without Tor', got == {f'{TWO}:8335'} and text(ASKED) == asked, got)
    stop(dash)
    stop(p)


try:
    main()
finally:
    for q in reversed(procs):
        stop(q, wait_s=20)
    if failures or sys.exc_info()[0]:
        for name in ('node.out', 'dash.out', 'tor.out'):
            if os.path.exists(f'{work}/{name}'):
                print(f'===== {name}\n' + text(f'{work}/{name}')[-5000:])
    for ns in SPACES:
        sh('ip', 'netns', 'del', ns, check=False)
print(f'\n{len(failures)} failed: ' + '; '.join(failures) if failures else '\nall passed')
sys.exit(1 if failures else 0)
