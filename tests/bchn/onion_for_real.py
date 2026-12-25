#!/usr/bin/env python3
"""By hand, needs the internet: with "All traffic via Tor" the node's .onion address works, on the real Tor network.

The app's own services (Tor, node, dashboard; the compose file as umbrelOS renders it) on a network like
umbrelOS's, from the settings 29.1.51 left. The dashboard switches to "All traffic via Tor". Then a second node,
somewhere else with a Tor of its own, connects to the .onion address the first one gives out. Regtest nodes, so
nothing but that connection goes over Tor.

    python3 tests/bchn/onion_for_real.py          (needs docker; on a machine of its own, it makes networks and containers)
"""
import json, os, re, subprocess, sys, tempfile, time, urllib.request
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP, KEY = 'sslabs-bitcoin-cash-node', 'k' * 64
bad = []


def sh(*c, check=True, **k):
    r = subprocess.run(c, capture_output=True, text=True, **k)
    if check and r.returncode:
        raise RuntimeError(f'{" ".join(c)[:200]}: {r.stdout}{r.stderr}')
    return r.stdout.strip()


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + ('' if ok else f'   [{str(detail)[:900]}]'), flush=True)
    ok or bad.append(name)


def until(what, f, t):
    t0, last = time.time(), None
    while time.time() - t0 < t:
        try:
            last = f()
            if last:
                print(f'      ({what}: {time.time() - t0:.0f} s)', flush=True)
                return last
        except Exception as e:
            last = e
        time.sleep(3)
    raise RuntimeError(f'waited {t} s for {what}: {last}')


def http(path, body=None):
    q = urllib.request.Request('http://127.0.0.1:3111' + path, None if body is None else json.dumps(body).encode(), {'Content-Type': 'application/json', 'X-Api-Key': KEY})
    return json.load(urllib.request.urlopen(q, timeout=30))


def cli(box, *a):
    return json.loads(sh('docker', 'exec', box, 'bitcoin-cli', '-regtest', '-rpcport=' + ('8332' if box == NODE else '18443'), '-rpcuser=u', '-rpcpassword=p', *a))


data = tempfile.mkdtemp()
os.makedirs(f'{data}/data/bitcoind')
# (data/tor: Docker makes it, as root, as on an Umbrel; Tor refuses one that belongs to somebody else)
sh('cp', f'{REPO}/{APP}/torrc', f'{data}/torrc')
open(f'{data}/ovr.yml', 'w').write('services:\n  app_proxy:\n    image: busybox\n')
env = dict(os.environ, APP_DATA_DIR=data, APP_PASSWORD=KEY, DEVICE_DOMAIN_NAME='umbrel.local', APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER='u', APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS='p',
           APP_SSLABS_BITCOIN_CASH_NODE_TOR_CONTROL_PASS='control-password', APP_SSLABS_BITCOIN_CASH_NODE_TOR_IP='10.21.22.50')
c = json.loads(sh('docker', 'compose', '-f', f'{REPO}/{APP}/docker-compose.yml', '-f', f'{data}/ovr.yml', 'config', '--format', 'json', env=env))
s = c['services']
del s['app_proxy']
s['bitcoind']['command'] += ['-regtest', '-rpcport=8332']
sh('docker', 'build', '-q', '-t', 'dash:local', f'{REPO}/dashboard')
s['web'].update(image='dash:local', ports=['127.0.0.1:3111:3000'])
for name in s:
    s[name]['container_name'] = f'{APP}_{name}_1'
c['networks'] = {'default': {'name': 'umbrel_main_network', 'external': True}}
c.pop('name', None)
json.dump(c, open(f'{data}/app.json', 'w'))
open(f'{data}/data/bitcoind/bitcoin.conf', 'w').write('# Managed by the Bitcoin Cash Node dashboard (Tor settings)\nonion=10.21.22.50:9050\nlistenonion=1\ntorcontrol=10.21.22.50:9051\ntorpassword=x\nexternalip=203.0.113.9:8335\n')
sh('docker', 'network', 'create', '--subnet', '10.21.0.0/16', 'umbrel_main_network')
sh('docker', 'network', 'create', 'elsewhere')
NODE, TOR = f'{APP}_bitcoind_1', f'{APP}_tor_1'
try:
    sh('docker', 'compose', '-p', 'app', '-f', f'{data}/app.json', 'up', '-d')
    until('the dashboard', lambda: http('/api/status')['node'].get('online'), 120)
    info = cli(NODE, 'getnetworkinfo')
    check('"Onion add-on", from the old settings: no address of its own', info['localaddresses'] == [] and [n['proxy'] for n in info['networks'] if n['name'] == 'onion'] == ['10.21.22.50:9050'], info)
    until('Tor', lambda: 'Bootstrapped 100%' in sh('docker', 'logs', TOR), 300)
    r = http('/api/tor', {'mode': 'full'})
    check('the page switches to "All traffic via Tor"', r.get('ok') is True, r)
    onion = until('its .onion', lambda: http('/api/status')['node'].get('onion'), 120)
    info = cli(NODE, 'getnetworkinfo')
    check('the .onion is its only address', [a['address'] for a in info['localaddresses']] == [onion] and re.fullmatch(r'[a-z2-7]{56}\.onion', onion), info['localaddresses'])
    port = info['localaddresses'][0]['port']
    print('      ' + open(f'{data}/data/bitcoind/bitcoin.conf').read().replace('\n', ' / '))
    # somewhere else: another Tor, another node
    sh('docker', 'run', '-d', '--name', 'other-tor', '--network', 'elsewhere', '--entrypoint', 'tor', s['tor']['image'], '--SocksPort', '0.0.0.0:9050', '--DataDirectory', '/tmp/tor')
    until('the other Tor', lambda: 'Bootstrapped 100%' in sh('docker', 'logs', 'other-tor'), 300)
    ip = sh('docker', 'inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', 'other-tor')
    sh('docker', 'run', '-d', '--name', 'other-node', '--network', 'elsewhere', '--entrypoint', 'bitcoind', s['bitcoind']['image'], '-datadir=/tmp', '-regtest', '-rpcuser=u', '-rpcpassword=p', f'-proxy={ip}:9050', '-listen=0',
       f'-connect={onion}:{port}')
    got = until('the other node to get in, over Tor', lambda: [p for p in cli('other-node', 'getpeerinfo') if p.get('version')], 420)
    check('a node somewhere else connects to the .onion', got[0]['addr'] == f'{onion}:{port}' and not got[0]['inbound'], got)
    peers = [p for p in cli(NODE, 'getpeerinfo') if p['inbound']]
    own = sh('docker', 'inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', NODE)
    direct = subprocess.run(['timeout', '5', 'bash', '-c', f'</dev/tcp/{own}/8335'], capture_output=True).returncode
    peer = [q for q in http('/api/status')['peers_list'] if q['inbound']]
    check('  the page marks it as a Tor peer', [q['tor'] for q in peer] == [True], peer)
    check('  nobody gets in directly', direct != 0)
    check('  and the node has an inbound peer, passed on by Tor', len(peers) == 1 and peers[0]['addr'].startswith('10.21.22.50:') and bool(peers[0].get('version')), peers)
finally:
    if bad or sys.exc_info()[0]:
        for b in (TOR, NODE, 'other-tor', 'other-node'):
            print('=====', b, '\n' + subprocess.run(['docker', 'logs', '--tail', '40', b], capture_output=True, text=True, errors='replace').stdout[-4000:])
print('all passed' if not bad else bad)
sys.exit(1 if bad else 0)
