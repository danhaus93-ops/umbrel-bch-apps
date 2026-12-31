#!/usr/bin/env python3
"""LoneStrike Cash with REAL Stratum V2 miners, through the restarts and
reconnects an Umbrel goes through, read the way its dashboard reads them.

Every SV2 bug a user found so far happened on the way through a restart or a
reconnect -- the one place no test went: the end-to-end tests wrote a miner's
log lines by hand, and nothing restarted anything and then looked at the Crew.
Here the app runs as umbrelOS runs it, with:

  - the node on regtest, by its Umbrel name
  - the app's own images -- or this branch's builds of the engine, the bridge
    and the SV2 pool (--dashboard-image, --bridge-image, --pool-image)
  - the bridge told to give the pool a mainnet-hard network target
    (fake_target_bridge.py), so its miners' shares are shares, logged and
    counted as on mainnet, not regtest's every-share-a-block
  - two real miners from SRI's test kit: a CPU mining device on a standard
    channel ("white1"), and the translator with a small SV1 miner behind it
    on an extended channel, as a NerdQAxe or a Bitaxe connects ("e2e-ext")

and walks: steady mining; a miner reconnecting; the SV2 pool restarting with
the miners back in the other order (each gets the other's old ids); "Reset
share stats"; the pool restarting after that reset; the engine restarting
alone; the whole app restarting, as an update does. After each it reads the
api's /api/state, as the dashboard does, and the engine's /api/status: every
miner on the Crew once, online, under its own name and IP, its share count
moving, Strike Velocity's SV2 shares moving.

Prints "ok"/"FAIL" per check and exits non-zero if any failed.
"""
import argparse, base64, calendar, datetime, hashlib, json, os, re, shutil, socket, subprocess, sys, tempfile, time
import urllib.error, urllib.request

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import umbrel_env  # noqa: E402

APP = 'sslabs-solostrike-cash'
NODE = 'sslabs-bitcoin-cash-node_bitcoind_1'
POOL = f'{APP}_sv2-pool_1'
NET = 'cashlife-e2e'
# LoneStrike Labs' node, chosen, with its per-device login: what umbrelOS hands
# the compose file is that node's exports.sh, then the app's (umbrel_env)
APP_ENV = umbrel_env.sourced(umbrel_env.LS_NODE, umbrel_env.CASH)
RPC_USER, RPC_PASS = APP_ENV['APP_BITCOIN_CASH_NODE_RPC_USER'], APP_ENV['APP_BITCOIN_CASH_NODE_RPC_PASS']
APP_PASSWORD = 'e2e-app-password-0123456789abcdef'
PORTS = {'dashboard': 13000, 'api': 13001}

ap = argparse.ArgumentParser()
ap.add_argument('--compose', default=os.path.join(REPO, APP, 'docker-compose.yml'))
ap.add_argument('--testkit-image', required=True, help='sv2/pool/Dockerfile, target testkit')
ap.add_argument('--dashboard-image', help="this branch's engine (sslabs-solostrike-cash/dashboard)")
ap.add_argument('--bridge-image', help="this branch's bridge (sv2/bridge)")
ap.add_argument('--pool-image', help="this branch's SV2 pool (sv2/pool)")
ap.add_argument('--keep', action='store_true')
args = ap.parse_args()

sys.path.insert(0, os.path.join(REPO, 'tests', 'sv2-pool'))
from sv1_miner import Sv1Miner  # noqa: E402
sys.path.insert(0, os.path.join(REPO, 'sv2', 'pool', 'sv2-helpers'))
import addr_to_script  # noqa: E402

failures = []


def check(name, cond, detail=''):
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond else f'  -- {json.dumps(detail, default=str)[:900]}'), flush=True)
    if not cond:
        failures.append(name)


def sh(*cmd, check=True, timeout=900, env=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if check and r.returncode:
        raise RuntimeError(f'{" ".join(cmd)} -> {r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}')
    return r


def wait(pred, timeout, what, every=3):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = pred()
            if v:
                return v
        except Exception as e:  # noqa: BLE001 -- retried until the deadline
            last = e
        time.sleep(every)
    raise RuntimeError(f'timed out waiting for {what}: {last}')


def settle(pred, timeout):
    """pred's value once it holds, else its last value (for the check to show)"""
    t0, v = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = pred()
        except Exception:  # noqa: BLE001
            v = None
        if v and v[0]:
            return v
        time.sleep(3)
    return v or (False, None)


def cashaddr(prefix, hash160):
    data, acc, bits = [], 0, 0
    for b in bytes([0]) + hash160:
        acc = (acc << 8) | b
        bits += 8
        while bits >= 5:
            bits -= 5
            data.append((acc >> bits) & 31)
    if bits:
        data.append((acc << (5 - bits)) & 31)
    pd = [ord(c) & 31 for c in prefix] + [0]
    pm = addr_to_script.cashaddr_polymod(pd + data + [0] * 8)
    chk = [(pm >> 5 * (7 - i)) & 31 for i in range(8)]
    return prefix + ':' + ''.join(addr_to_script.CHARSET[d] for d in data + chk)


PAYOUT = cashaddr('bchreg', hashlib.sha256(b'cash-lifecycle-e2e').digest()[:20])
ELSEWHERE = cashaddr('bchreg', hashlib.sha256(b'cash-lifecycle-e2e-elsewhere').digest()[:20])


def http(port, method, path, body=None, key=None, timeout=20):
    headers = {'accept': 'application/json'}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['content-type'] = 'application/json'
    if key:
        headers['x-api-key'] = key
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode('utf-8', 'replace')
            return r.status, (json.loads(text) if text.strip() else None)
    except urllib.error.HTTPError as e:
        text = e.read().decode('utf-8', 'replace')
        try:
            return e.code, json.loads(text)
        except ValueError:
            return e.code, text


def rpc(method, params=None):
    req = urllib.request.Request(
        'http://127.0.0.1:18332/', data=json.dumps({'jsonrpc': '1.0', 'id': 1, 'method': method,
                                                    'params': params or []}).encode(),
        headers={'Authorization': 'Basic ' + base64.b64encode(f'{RPC_USER}:{RPC_PASS}'.encode()).decode(),
                 'content-type': 'text/plain'})
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.loads(r.read())
    if out.get('error'):
        raise RuntimeError(out['error'])
    return out['result']


def env_for(data_dir):
    e = dict(os.environ)
    e.update(APP_ENV)
    e.update({'APP_DATA_DIR': data_dir, 'APP_PASSWORD': APP_PASSWORD, 'DEVICE_DOMAIN_NAME': 'umbrel.local'})
    return e


def override(tmp):
    """umbrelOS's part (an app proxy stand-in, the shared network), host ports
    for the dashboards, this branch's images, and the bridge run through the
    test's hard-target harness"""
    harness = os.path.join(tmp, 'harness')
    os.makedirs(harness, exist_ok=True)
    shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fake_target_bridge.py'), harness)
    os.chmod(harness, 0o755)
    os.chmod(os.path.join(harness, 'fake_target_bridge.py'), 0o644)
    L = ['services:', '  app_proxy:', '    image: busybox:1.36', '    command: ["sleep", "infinity"]',
         '  dashboard:', '    ports:', f'      - "127.0.0.1:{PORTS["dashboard"]}:3000"']
    if args.dashboard_image:
        L += [f'    image: {args.dashboard_image}']
    L += ['  api:', '    ports:', f'      - "127.0.0.1:{PORTS["api"]}:3001"',
          '  sv2-bridge:', '    entrypoint: ["python3", "/harness/fake_target_bridge.py"]',
          '    volumes:', f'      - {harness}:/harness:ro']
    if args.bridge_image:
        L += [f'    image: {args.bridge_image}']
    if args.pool_image:
        L += ['  sv2-pool:', f'    image: {args.pool_image}']
    L += ['networks:', '  default:', '    external: true', f'    name: {NET}']
    path = os.path.join(tmp, 'override.yml')
    with open(path, 'w') as f:
        f.write('\n'.join(L) + '\n')
    return path


def compose(over, data_dir, *a, check=True):
    return sh('docker', 'compose', '--compatibility', '-p', APP, '-f', args.compose, '-f', over, *a,
              env=env_for(data_dir), check=check, timeout=1200)


def logs(name, tail=200):
    r = sh('docker', 'logs', '--tail', str(tail), name, check=False, timeout=60)
    return r.stdout + r.stderr


def ip_of(name):
    return sh('docker', 'inspect', '-f', '{{(index .NetworkSettings.Networks "%s").IPAddress}}' % NET, name).stdout.strip()


def cleanup():
    for c in ('miner-std', 'tproxy', 'miner-rental'):
        sh('docker', 'rm', '-f', c, check=False, timeout=120)
    sh('docker', 'compose', '--compatibility', '-p', APP, 'down', '--remove-orphans', check=False, timeout=300)
    sh('docker', 'rm', '-f', NODE, check=False, timeout=120)
    sh('docker', 'network', 'rm', NET, check=False, timeout=60)


# ---- the miners ------------------------------------------------------------------
class Miners:
    def __init__(self, tmp, pub):
        self.pub, self.sv1 = pub, None
        self.cfg = os.path.join(tmp, 'tproxy.toml')
        with open(self.cfg, 'w') as f:
            f.write(f'''downstream_address = "0.0.0.0"
downstream_port = 34255
max_supported_version = 2
min_supported_version = 2
downstream_extranonce2_size = 4
verify_payout = false
aggregate_channels = true
supported_extensions = []
[downstream_difficulty_config]
min_individual_miner_hashrate = 200_000.0
shares_per_minute = 12.0
enable_vardiff = true
job_keepalive_interval_secs = 60
[[upstreams]]
address = "{POOL}"
port = 33333
authority_pubkey = "{pub}"
user_identity = "e2e-ext"
''')
        os.chmod(self.cfg, 0o644)

    def pool_listening(self, starts):
        return logs(POOL, 4000).count('Starting downstream server at') >= starts

    def start_std(self):
        sh('docker', 'rm', '-f', 'miner-std', check=False)
        sh('docker', 'run', '-d', '--name', 'miner-std', '--network', NET, args.testkit_image, 'mining_device',
           '--address-pool', f'{POOL}:33333', '--pubkey-pool', self.pub, '--id-user', 'e2e.white1', '--cores', '1')

    def start_ext(self):
        if self.sv1:
            self.sv1.stop.set()
        sh('docker', 'rm', '-f', 'tproxy', check=False)
        sh('docker', 'run', '-d', '--name', 'tproxy', '--network', NET, '-p', '127.0.0.1::34255',
           '-v', f'{self.cfg}:/cfg/tproxy.toml:ro', args.testkit_image, 'translator_sv2', '-c', '/cfg/tproxy.toml')
        for _ in range(6):                    # it gives up on a pool not ready yet: start it again
            time.sleep(5)
            if sh('docker', 'inspect', '-f', '{{.State.Running}}', 'tproxy').stdout.strip() == 'true':
                break
            sh('docker', 'start', 'tproxy', check=False)
        port = int(sh('docker', 'port', 'tproxy', '34255/tcp').stdout.strip().split(':')[-1])

        def listening():
            with socket.create_connection(('127.0.0.1', port), timeout=2):
                return True
        wait(listening, 120, 'the translator to listen')
        self.sv1 = Sv1Miner(port, 'e2e-ext.sv1worker')
        self.sv1.start()
        wait(lambda: self.sv1.job is not None, 120, 'work for the SV1 miner behind the translator')

    def start(self, starts, ext_first=False):
        wait(lambda: self.pool_listening(starts), 240, 'the SV2 pool to open its miner port')
        time.sleep(3)
        if ext_first:
            self.start_ext(); time.sleep(4); self.start_std()
        else:
            self.start_std(); time.sleep(4); self.start_ext()

    def stop(self):
        if self.sv1:
            self.sv1.stop.set()
        for c in ('miner-std', 'tproxy'):
            sh('docker', 'rm', '-f', c, check=False)


# ---- what the dashboard shows ------------------------------------------------------
def main():
    tmp = tempfile.mkdtemp(prefix='cash-life-')
    os.chmod(tmp, 0o755)
    cleanup()
    sh('docker', 'network', 'create', NET)
    node_image = None
    with open(os.path.join(REPO, 'sslabs-bitcoin-cash-node', 'docker-compose.yml')) as f:
        for line in f:
            s = line.strip()
            if s.startswith('image:') and 'ghcr.io/danhaus93-ops/bitcoin-cash-node' in s:
                node_image = s.split('image:', 1)[1].strip()
    nodedir = os.path.join(tmp, 'node')
    os.makedirs(nodedir)
    os.chmod(nodedir, 0o777)
    sh('docker', 'run', '-d', '--name', NODE, '--network', NET, '--user', '1000:1000',
       '-p', '127.0.0.1:18332:8332', '-v', f'{nodedir}:/data', '--entrypoint', 'bitcoind', node_image,
       '-regtest', '-datadir=/data', '-printtoconsole', '-server', '-rpcbind=0.0.0.0', '-rpcallowip=0.0.0.0/0',
       '-rpcport=8332', f'-rpcuser={RPC_USER}', f'-rpcpassword={RPC_PASS}',
       '-zmqpubhashblock=tcp://0.0.0.0:28332', '-allowunconnectedmining=1')
    wait(lambda: rpc('getblockcount') is not None, 300, 'the node RPC')
    rpc('generatetoaddress', [101, ELSEWHERE])

    data = os.path.join(tmp, 'app-data')
    os.makedirs(data)
    over = override(tmp)
    print(f'the app on {data}: engine {args.dashboard_image or "(pinned)"}, bridge {args.bridge_image or "(pinned)"}, '
          f'SV2 pool {args.pool_image or "(pinned)"}', flush=True)
    compose(over, data, 'up', '-d')
    api = PORTS['api']
    wait(lambda: http(api, 'GET', '/api/health')[0] == 200, 300, 'the api')
    key = http(api, 'POST', '/api/auth/login', {'password': APP_PASSWORD})[1].get('key')
    check('pairs with the app password', bool(key))
    code, out = http(api, 'POST', '/api/setup', {'payoutAddress': PAYOUT}, key=key)
    check('takes the payout address', code == 200, (code, out))
    code, out = http(api, 'POST', '/api/cash/sv2', {'address': PAYOUT}, key=key)
    check('turns Stratum V2 on (its payout address)', code == 200, (code, out))
    pub = wait(lambda: open(os.path.join(data, 'data', 'sv2', 'keys', 'authority.pub')).read().strip(), 240, 'the SV2 key')
    wait(lambda: '[e2e] the pool is told nbits' in logs(f'{APP}_sv2-bridge_1'), 120, 'the bridge, through the harness')

    def state():
        return http(api, 'GET', '/api/state', key=key)[1] or {}

    def engine():
        return http(PORTS['dashboard'], 'GET', '/api/status')[1] or {}

    def rows(st):
        return [w for w in (st.get('workers') or []) if isinstance(w, dict) and w.get('protocol') == 'sv2']

    def row(st, short):
        rs = [w for w in rows(st) if str(w.get('name', '')).endswith('.' + short) or w.get('name') == short]
        return rs

    def eng_rows(e):
        return [w for w in (e.get('workerList') or []) if isinstance(w, dict) and w.get('proto') == 'SV2']

    miners = Miners(tmp, pub)
    ips = {}
    EXT = {'name': 'e2e-ext'}      # the translator's channel: named by its user_identity (or its SV1 worker's)

    def look(stage, want_ips=True, more=None):
        """both miners on the Crew once each, online, under their own names and
        IPs, their counts moving, Strike Velocity's SV2 shares moving"""
        def good():
            st, e = state(), engine()
            w, x = row(st, 'white1'), row(st, EXT['name'])
            ok = (len(w) == 1 and len(x) == 1 and all(r.get('status') == 'online' for r in w + x)
                  and all((r.get('shares') or 0) > 0 for r in w + x))
            if want_ips:
                ok = ok and w[0].get('ip') == ips.get('white1') and x[0].get('ip') == ips.get('ext')
            if more:
                ok = ok and more(st, e, w, x)
            return ok, {'crew': [{k: r.get(k) for k in ('name', 'status', 'shares', 'ip', 'lastSeen', 'hashrate')} for r in rows(st)],
                        'engine': [{k: r.get(k) for k in ('name', 'accepted', 'ip', 'last', 'idle', 'hsSource', 'conns')} for r in eng_rows(e)],
                        'sps1m': (st.get('shares') or {}).get('sps1m')}
        ok, seen = settle(good, 150)
        check(f'{stage}: white1 and {EXT["name"]} on the Crew once each, online, own names'
              + (' and IPs' if want_ips else '') + ', counting shares', ok, seen)
        ok2, fallback = settle(lambda: (lambda f: (not f, f))(
            [(r.get('name'), r.get('ip'), r.get('last')) for r in eng_rows(engine()) if str(r.get('name', '')).startswith('sv2-')]), 20)
        check(f'{stage}: no miner under a stand-in name (sv2-N.N)', ok2, fallback)
        return seen

    # ---- 1. steady mining ----------------------------------------------------------
    print('two real SV2 miners, steady', flush=True)
    miners.start(1)
    ips.update({'white1': ip_of('miner-std'), 'ext': ip_of('tproxy')})
    try:
        ext_row = wait(lambda: next((r for r in rows(state()) if r.get('ip') == ips['ext']), None), 180,
                       'the translator\'s channel on the Crew')
        EXT['name'] = str(ext_row.get('name', '')).rsplit('.', 1)[-1]
    except RuntimeError as e:
        check('the translator\'s channel reaches the Crew', False, {'error': str(e), 'crew': rows(state())})
    print(f'  the translator\'s channel is named {EXT["name"]!r}', flush=True)
    seen = look('steady', more=lambda st, e, w, x: ((st.get('shares') or {}).get('sps1m') or 0) > 0)
    plog = logs(POOL, 3000)
    check('the pool logs shares as on mainnet ("valid share" lines, no "Block Found")',
          'valid share |' in plog and 'Block Found' not in plog, [l for l in plog.splitlines() if 'share' in l][-3:])
    # (the pool's own work counters, once the engine has watched them about a minute)
    ok, seen = settle(lambda: (lambda rs: (bool(rs) and all(r.get('hsSource') == 'pool' and (r.get('hs') or {}).get('1m', 0) > 0
                                                           for r in rs), rs))(eng_rows(engine())), 150)
    check('the engine reads each miner\'s hashrate from the pool\'s own counters', ok, seen)

    # ---- 1b. a hashrate rental joins them (1.5.19) -------------------------------
    # by its name; the "Crack the Vault" card reads it from /api/state's `rentals`
    print('a rental joins them: a third miner, named .braiins', flush=True)
    check('no card with none of them a rental', state().get('rentals') == [], state().get('rentals'))
    sh('docker', 'run', '-d', '--name', 'miner-rental', '--network', NET, args.testkit_image, 'mining_device',
       '--address-pool', f'{POOL}:33333', '--pubkey-pool', pub, '--id-user', 'e2e.braiins', '--cores', '1')

    def rented():
        rs = state().get('rentals') or []
        r = rs[0] if len(rs) == 1 else {}
        v = r.get('vault') or {}
        return ('braiins' in r.get('name', '') and (r['kind'], r['proto']) == ('braiins', 'sv2') and r['accepted'] >= 5
                and r['work'] > 0 and r['hashrate'] > 0 and len(r['tries']) >= 3 and len(v.get('top') or []) == 3
                and v['top'][0] == max(d for _, d in r['tries'])), [{k: x for k, x in q.items() if k != 'tries'} for q in rs]
    ok, seen = settle(rented, 240)
    check('the rental alone is listed: its shares, work, speed and best tries', ok, seen)
    # what it was credited is what it did: the pool's own shares. The engine looks at the
    # pool every 10 seconds, at counters up to 5 seconds old, and a miner that has left is
    # no longer among them. So only the shares of its last 15 seconds may be missing on the
    # card, at a share a second or more (5 on the card and 12 in the log failed this on
    # 1.5.24, 5 and 14 on 1.5.28, with nothing wrong)
    rental_ip = str(ip_of('miner-rental'))
    sh('docker', 'stop', '-t', '1', 'miner-rental', check=False)

    def counted():
        plog = logs(POOL, 6000)
        ids = set(re.findall(r'downstream address downstream_id=(\d+) ip=' + re.escape(rental_ip) + r'(?![\d.])', plog))
        when = {}
        for t, d, c, q in re.findall(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*Z\b.*?valid share \| downstream_id: (\d+), channel_id: (\d+), sequence_number: (\d+)', plog):
            if d in ids:
                when.setdefault((d, c, q), calendar.timegm(time.strptime(t, '%Y-%m-%dT%H:%M:%S')))
        got = (state().get('rentals') or [{}])[0].get('accepted') or 0
        sure = sum(1 for t in when.values() if t < max(when.values()) - 15)
        return bool(when) and max(sure, 5) <= got <= len(when), {'card': got, 'pool log': len(when), 'before its last 15 seconds': sure}
    ok, seen = settle(counted, 60)
    check('its share count is the pool\'s', ok, seen)
    sh('docker', 'rm', '-f', 'miner-rental', check=False)

    # ---- 2. a miner reconnects ---------------------------------------------------
    print('white1 drops and reconnects (a new connection, the same pool)', flush=True)
    sh('docker', 'restart', 'miner-std')
    ips['white1'] = ip_of('miner-std')
    look('after a reconnect')

    # ---- 3. the SV2 pool restarts; the miners come back in the other order -------
    print('the bridge restarts, so the SV2 pool does; the miners back in the other order', flush=True)
    before = {r['name']: r.get('shares') or 0 for r in rows(state())}
    t_restart = time.time()
    miners.stop()
    sh('docker', 'restart', f'{APP}_sv2-bridge_1')
    wait(lambda: logs(POOL, 4000).count('pool_sv2 stopped; starting it again') >= 1, 240, 'the pool to restart itself')
    t_back = time.time()
    miners.start(2, ext_first=True)
    ips.update({'white1': ip_of('miner-std'), 'ext': ip_of('tproxy')})
    # new channels count from 0: the first time each is back on the Crew, its
    # count is its new channel's, which the pool's own log bounds: no more
    # than the shares that connection has sent since the restart (the
    # highest sequence number on its valid-share lines). The last channel's
    # count, from the pool API's answer from before the restart, is not. (It
    # compared with that old count, and failed when a miner's new channel had
    # reached it by the time the Crew first showed it: white1, 25 and 25.) Back
    # is seen since it was started again: until then the Crew still shows the
    # miner as it was when it stopped, a share or two after the restart began.
    first, sent = {}, {}

    def since_restart(name):
        # by the lines' own times (docker logs may give stdout and stderr apart)
        ip = ips['white1'] if name.endswith('.white1') else ips['ext']
        plog = logs(POOL, 8000)

        def after(ts):
            try:
                return datetime.datetime.strptime(ts[:26], '%Y-%m-%dT%H:%M:%S.%f').replace(
                    tzinfo=datetime.timezone.utc).timestamp() > t_restart
            except ValueError:
                return False
        ds = {d for ts, d in re.findall(r'^(\S+)\s+INFO .*?downstream address downstream_id=(\d+) ip='
                                        + re.escape(str(ip)) + r'(?![\d.])', plog, re.M) if after(ts)}
        top = {}
        for ts, d, c, q in re.findall(r'^(\S+)\s+INFO .*?valid share \| downstream_id: (\d+), channel_id: (\d+), '
                                      r'sequence_number: (\d+)', plog, re.M):
            if d in ds and after(ts):
                top[(d, c)] = max(top.get((d, c), 0), int(q))
        return sum(top.values())

    def back():
        for r in rows(state()):
            # (a miner on a standard channel stands there as sv2-2.2 until the pool's API, which is
            # up to 15 s old, names it: that is not yet white1 back, and its IP not the translator's)
            if re.search(r'(?:^|\.)sv2-\d+\.\d+$', str(r.get('name', ''))):
                continue
            if r.get('status') == 'online' and (r.get('shares') or 0) > 0 and r['name'] not in first \
                    and (r.get('lastSeen') or 0) / 1000 > t_back:
                first[r['name']] = r.get('shares')
                sent[r['name']] = since_restart(r['name'])
        return len(first) >= 2
    try:
        wait(back, 150, 'both miners back on the Crew', every=2)
    except RuntimeError:
        pass
    check('after a pool restart: each miner back at its new channel\'s count, not the last one\'s',
          len(first) == 2 and all(0 < v <= sent.get(k, 0) for k, v in first.items()),
          {'first': first, 'sent since the restart': sent, 'before': before})
    look('after a pool restart (ids swapped)')

    # ---- 4. "Reset share stats", then the pool restarts --------------------------
    print('"Reset share stats", then the SV2 pool restarts again', flush=True)
    pre = {r['name']: r.get('shares') or 0 for r in rows(state())}
    code, out = http(api, 'POST', '/api/reset-share-stats', {}, key=key)
    check('the reset', code == 200, (code, out))
    # back to (near) 0: the shares since the reset only -- a few seconds' worth
    ok, seen = settle(lambda: (lambda rs: (bool(rs) and all((r.get('shares') or 0) < max(10, pre.get(r['name'], 0) // 3) for r in rs),
                                           {'now': [(r.get('name'), r.get('shares')) for r in rs], 'before': pre}))(rows(state())), 20)
    check('the reset: both start again from 0', ok, seen)
    look('after the reset (counting again)')
    miners.stop()
    sh('docker', 'restart', f'{APP}_sv2-bridge_1')
    wait(lambda: logs(POOL, 4000).count('pool_sv2 stopped; starting it again') >= 2, 240, 'the pool to restart itself')
    miners.start(3)
    ips.update({'white1': ip_of('miner-std'), 'ext': ip_of('tproxy')})
    look('after the reset and a pool restart (not held at 0)',
         more=lambda st, e, w, x: ((st.get('shares') or {}).get('sps1m') or 0) > 0)

    # ---- 5. the engine restarts on its own ---------------------------------------
    print('the engine restarts on its own (the pool and miners do not)', flush=True)
    before = {r['name']: r.get('shares') or 0 for r in rows(state())}
    sh('docker', 'restart', f'{APP}_dashboard_1')
    look('after an engine restart',
         more=lambda st, e, w, x: all((r.get('shares') or 0) >= before.get(r['name'], 0) for r in w + x))

    # ---- 6. the whole app restarts, as an update does ------------------------------
    print('the whole app restarts (as an update does)', flush=True)
    miners.stop()
    starts = logs(POOL, 4000).count('Starting downstream server at')
    compose(over, data, 'restart')
    wait(lambda: http(api, 'GET', '/api/health')[0] == 200, 300, 'the api, back')
    key2 = http(api, 'POST', '/api/auth/login', {'password': APP_PASSWORD})[1].get('key')
    key = key2 or key
    # a container restarted keeps its log: count this start's lines from the one before
    wait(lambda: logs(POOL, 4000).count('Starting downstream server at') > starts or 'Starting downstream server at' in logs(POOL, 50),
         240, 'the SV2 pool, back')
    time.sleep(3)
    miners.start_std(); time.sleep(4); miners.start_ext()
    ips.update({'white1': ip_of('miner-std'), 'ext': ip_of('tproxy')})
    look('after the app restarts')

    miners.stop()
    return tmp


if __name__ == '__main__':
    tmp = None
    try:
        tmp = main()
    except Exception as e:  # noqa: BLE001 -- report, print what the containers said, fail
        failures.append(f'stopped: {e}')
        print(f'  FAIL stopped: {e}', flush=True)
    finally:
        if failures:
            for n in (f'{APP}_dashboard_1', f'{APP}_sv2-bridge_1', POOL, f'{APP}_api_1', 'miner-std', 'tproxy'):
                print(f'---- {n} ----\n' + '\n'.join(logs(n, 60).splitlines()[-60:]), flush=True)
        if not args.keep:
            cleanup()
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
    print(f'{len(failures)} failed' if failures else 'all checks passed', flush=True)
    sys.exit(1 if failures else 0)
