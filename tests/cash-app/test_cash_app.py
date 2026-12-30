#!/usr/bin/env python3
"""LoneStrike Cash, updated from the released app to this one, on a regtest BCH
chain, run the way umbrelOS runs it (project sslabs-solostrike-cash, container
names with underscores, the app's data in one folder, each node by its Umbrel
container name or address, and the settings umbrelOS hands the compose file
sourced from the apps' own exports.sh files, as umbrelOS sources them).

  1. The released app (--old-compose, 1.4.x): its dashboard takes a payout
     address, a difficulty range and SV2 settings, and records two blocks found
     to that address.
  2. This app (--new-compose) starts on the same data, as an update does.
     LoneStrike's dashboard (api + ui, in Cash mode) must keep all of it: it
     pairs with the app password, shows the address, difficulty and SV2
     settings, the ports and SV2 key, and the blocks; finds a new one, with
     the ZMQ light hearing it and both port lights green (1.5.1); resets
     best shares without restarting the pool; and writes new settings into the
     pool's files as uid 1000. The ui serves Cash mode and passes /api through.
     An SV2 miner's shares, as the SV2 pool logs them, reach Strike Velocity
     and the miner's Crew row (1.5.7).
  3. (1.5.15) Updated from 1.5.14, the app depends on the App Store's
     Bitcoin Cash Node and none is chosen, so umbrelOS sources no node's
     exports.sh: the app's own must lead it back to LoneStrike Labs' node,
     which step 2 runs on.
  4. A fresh install on the App Store's Bitcoin Cash Node (its exports.sh,
     fixtures/, at its fixed address, with its own login): no address yet;
     setting one reaches the pool; the api, the engine, the pool and the SV2
     bridge all work from that node: its height, a block found, the ZMQ light,
     a miner let in, templates for the SV2 pool, both port lights.
  5. A fresh install on LoneStrike Labs' node, chosen (29.1.49 stands in for
     the App Store's), with the same checks; then, with --store-compose, the
     App Store's LoneStrike Cash on the same node next to it: both run, each on
     its own ports (3335 + 33335 here, 3383 + 33333 there), each lets miners in.

Prints "ok"/"FAIL" per check and exits non-zero if any failed.
"""
import argparse, base64, hashlib, json, os, re, shutil, socket, subprocess, sys, tempfile, time
import urllib.error, urllib.request
from html.parser import HTMLParser

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import umbrel_env  # noqa: E402
from rental_checks import rental_checks, rental_card_checks  # noqa: E402

APP = 'sslabs-solostrike-cash'
STORE_APP = 'lonestrike-cash'                     # the App Store's LoneStrike Cash
NET, SUBNET = 'cashapp-e2e', '10.21.0.0/16'       # the subnet of umbrel_main_network
# LoneStrike Labs' node, by its container name, with its own per-device login
NODE = 'sslabs-bitcoin-cash-node_bitcoind_1'
LS_ENV = umbrel_env.sourced(umbrel_env.LS_NODE)
RPC_USER, RPC_PASS = LS_ENV['APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER'], LS_ENV['APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS']
# the App Store's node, at its fixed address, with its login
STORE_NODE = 'bitcoin-cash-node_bitcoind_1'
STORE_ENV = umbrel_env.sourced(umbrel_env.STORE_NODE)
STORE_IP = STORE_ENV['APP_BITCOIN_CASH_NODE_NODE_IP']
STORE_AUTH = (STORE_ENV['APP_BITCOIN_CASH_NODE_RPC_USER'], STORE_ENV['APP_BITCOIN_CASH_NODE_RPC_PASS'])
APP_PASSWORD = 'e2e-app-password-0123456789abcdef'     # umbrelOS's are long; the engine wants 16+
STORE_APP_PASSWORD = 'e2e-store-app-password-0123456789ab'
PORTS = {'dashboard': 13000, 'api': 13001, 'ui': 18080}
STORE_API = 23001

ap = argparse.ArgumentParser()
ap.add_argument('--old-compose', required=True, help='the released app\'s docker-compose.yml')
ap.add_argument('--old-exports', help="the released app's exports.sh, if it had one")
ap.add_argument('--new-compose', default=os.path.join(REPO, APP, 'docker-compose.yml'))
ap.add_argument('--store-exports', help="the App Store's LoneStrike Cash exports.sh, if it has one")
ap.add_argument('--store-compose', help="the App Store's LoneStrike Cash docker-compose.yml, to run it next to "
                'this app on one node (step 5)')
ap.add_argument('--keep', action='store_true', help='leave the containers running at the end')
ap.add_argument('--pool-image', help="run this app's pool from this local image (a build of the branch's "
                'pool source) instead of its pinned one, for a change to the pool itself')
ap.add_argument('--dashboard-image', help="this app's engine from this local image (a build of the branch's "
                'sslabs-solostrike-cash/dashboard), for a change to the engine')
ap.add_argument('--bridge-image', help="this app's SV2 bridge from this local image (a build of the branch's "
                'sv2/bridge), for a change to the bridge')
args = ap.parse_args()

failures = []


def check(name, cond, detail=''):
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond else f'  -- {detail}'), flush=True)
    if not cond:
        failures.append(name)


def sh(*cmd, check=True, timeout=900, env=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if check and r.returncode:
        raise RuntimeError(f'{" ".join(cmd)} -> {r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}')
    return r


def wait(pred, timeout, what):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = pred()
            if v:
                return v
        except Exception as e:  # noqa: BLE001 -- retried until the deadline
            last = e
        time.sleep(2)
    raise RuntimeError(f'timed out waiting for {what}: {last}')


def compose_image(app, name):
    with open(os.path.join(REPO, app, 'docker-compose.yml')) as f:
        for line in f:
            s = line.strip()
            if s.startswith('image:'):
                image = s.split('image:', 1)[1].strip()
                if image.split('@', 1)[0].rsplit(':', 1)[0] == name:
                    return image
    raise SystemExit(f'{name} is not pinned in {app}')


# ---- regtest addresses (the SV2 pool's own address code) ------------------------
sys.path.insert(0, os.path.join(REPO, 'sv2', 'pool', 'sv2-helpers'))
import addr_to_script  # noqa: E402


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


PAYOUT = cashaddr('bchreg', hashlib.sha256(b'cash-app-e2e').digest()[:20])
PAYOUT2 = cashaddr('bchreg', hashlib.sha256(b'cash-app-e2e-second').digest()[:20])
ELSEWHERE = cashaddr('bchreg', hashlib.sha256(b'cash-app-e2e-elsewhere').digest()[:20])


# ---- HTTP ---------------------------------------------------------------------
def http(port, method, path, body=None, key=None, raw=False, timeout=20):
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
            return r.status, (text if raw else (json.loads(text) if text.strip() else None))
    except urllib.error.HTTPError as e:
        text = e.read().decode('utf-8', 'replace')
        try:
            return e.code, (text if raw else json.loads(text))
        except ValueError:
            return e.code, text


def rpc(method, params=None, port=18332, auth=None):
    user, pw = auth or (RPC_USER, RPC_PASS)
    req = urllib.request.Request(
        f'http://127.0.0.1:{port}/', data=json.dumps({'jsonrpc': '1.0', 'id': 1, 'method': method,
                                                     'params': params or []}).encode(),
        headers={'Authorization': 'Basic ' + base64.b64encode(f'{user}:{pw}'.encode()).decode(),
                 'content-type': 'text/plain'})
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.loads(r.read())
    if out.get('error'):
        raise RuntimeError(out['error'])
    return out['result']


# ---- the app, as umbrelOS runs it -----------------------------------------------
def env_for(data_dir, exports, password=APP_PASSWORD):
    """what umbrelOS hands the compose file: the sourced exports (umbrel_env),
    the app's folder, its password and the device's name"""
    e = dict(os.environ)
    e.update(exports)
    e.update({'APP_DATA_DIR': data_dir, 'APP_PASSWORD': password, 'DEVICE_DOMAIN_NAME': 'umbrel.local'})
    return e


def override(tmp, services, pool_image=None, dashboard_image=None, bridge_image=None):
    """umbrelOS's part, for the test: an app proxy stand-in, the shared network,
    and host ports to reach the dashboards from here; and, when the pool itself
    changed, the branch's build of it"""
    path = os.path.join(tmp, 'override.yml')
    lines = ['services:', '  app_proxy:', '    image: busybox:1.36', '    command: ["sleep", "infinity"]']
    for svc in services:
        lines += [f'  {svc}:', '    ports:', f'      - "127.0.0.1:{PORTS[svc]}:{ {"dashboard": 3000, "api": 3001, "ui": 8080}[svc] }"']
    if pool_image:
        lines += ['  pool:', f'    image: {pool_image}']
    if dashboard_image:
        if '  dashboard:' in lines:
            lines.insert(lines.index('  dashboard:') + 1, f'    image: {dashboard_image}')
        else:
            lines += ['  dashboard:', f'    image: {dashboard_image}']
    if bridge_image:
        lines += ['  sv2-bridge:', f'    image: {bridge_image}']
    lines += ['networks:', '  default:', '    external: true', f'    name: {NET}']
    with open(path, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    return path


def compose(compose_file, over, data_dir, *a, exports, check=True, project=APP, password=APP_PASSWORD):
    return sh('docker', 'compose', '--compatibility', '-p', project, '-f', compose_file, '-f', over, *a,
              env=env_for(data_dir, exports, password), check=check, timeout=1200)


def tcp_open(port, host='127.0.0.1'):
    try:
        with socket.create_connection((host, port), timeout=5):
            return True
    except OSError:
        return False


def settle(pred, timeout, what):
    """pred's value once it holds, or None after the timeout (for a check)"""
    try:
        return wait(pred, timeout, what)
    except RuntimeError:
        return None


def stratum_miner(user, port=3335, timeout=20):
    """A miner's first two messages to the pool on the host's port: subscribe,
    then authorize as `user`. Returns the open connection and the pool's
    answer to each (None if it hung up first); the caller closes it."""
    s = socket.create_connection(('127.0.0.1', port), timeout=timeout)
    f = s.makefile('rwb')
    def ask(i, method, params):
        f.write((json.dumps({'id': i, 'method': method, 'params': params}) + '\n').encode())
        f.flush()
        while True:  # the pool also sends mining.set_difficulty and mining.notify
            line = f.readline()
            if not line:
                return None
            msg = json.loads(line)
            if msg.get('id') == i:
                return msg
    return s, ask(1, 'mining.subscribe', ['cash-app-e2e/1.0']), ask(2, 'mining.authorize', [user, 'x'])


def stratum_login(user, port=3335, timeout=20):
    s, sub, auth = stratum_miner(user, port, timeout)
    s.close()
    return sub, auth


def logs(name, tail=200):
    r = sh('docker', 'logs', '--tail', str(tail), name, check=False, timeout=60)
    return r.stdout + r.stderr


def arenas(maps):
    """glibc's extra malloc arenas in a /proc/PID/maps. Each one reserves 64 MB on a 64 MB boundary: what it uses of it is
    rw-p, the rest ---p. The boundary alone doesn't make one (1.5.41): the kernel puts any large block on a round address,
    and a small program with one arena had a block of its own on such a boundary in 7 of 400 runs."""
    size, at, found = 1 << 26, {}, []
    for a, b, how in re.findall(r'^([0-9a-f]+)-([0-9a-f]+) (\S+) 00000000 00:00 0 *$', maps, re.M):
        at[int(a, 16)] = (int(b, 16), how)
    for a, (b, how) in at.items():
        if a % size == 0 and how == 'rw-p':
            while b < a + size and b in at:
                b = at[b][0]
            if b >= a + size:
                found.append(hex(a))
    return found


def in_container(name, *cmd):
    return sh('docker', 'exec', name, *cmd, check=False, timeout=60)


def services_of(compose_file):
    names, in_services = [], False
    with open(compose_file) as f:
        for line in f:
            if line.startswith('services:'):
                in_services = True
            elif in_services and line[:2] == '  ' and line[2:3].isalpha() and line.rstrip().endswith(':'):
                names.append(line.strip()[:-1])
            elif line[:1].isalpha():
                in_services = False
    return names


def cleanup():
    for project in (APP, STORE_APP):
        sh('docker', 'compose', '--compatibility', '-p', project, 'down', '--remove-orphans', check=False, timeout=300)
    sh('docker', 'rm', '-f', NODE, STORE_NODE, check=False, timeout=120)
    sh('docker', 'network', 'rm', NET, check=False, timeout=60)


def main():
    tmp = tempfile.mkdtemp(prefix='cash-app-')
    os.chmod(tmp, 0o755)
    cleanup()
    sh('docker', 'network', 'create', '--subnet', SUBNET, NET)

    # ---- the nodes: regtest, by their Umbrel names, on the app's RPC port ---------
    node_image = compose_image('sslabs-bitcoin-cash-node', 'ghcr.io/danhaus93-ops/bitcoin-cash-node')

    def start_node(name, host_port, auth, ip=None):
        nodedir = os.path.join(tmp, name)
        os.makedirs(nodedir)
        os.chmod(nodedir, 0o777)
        sh('docker', 'run', '-d', '--name', name, '--network', NET, *(['--ip', ip] if ip else []), '--user', '1000:1000',
           '-p', f'127.0.0.1:{host_port}:8332', '-v', f'{nodedir}:/data', '--entrypoint', 'bitcoind', node_image,
           '-regtest', '-datadir=/data', '-printtoconsole', '-server', '-rpcbind=0.0.0.0', '-rpcallowip=0.0.0.0/0',
           '-rpcport=8332', f'-rpcuser={auth[0]}', f'-rpcpassword={auth[1]}',
           '-zmqpubhashblock=tcp://0.0.0.0:28332', '-allowunconnectedmining=1')
        node_rpc = lambda m, p=None: rpc(m, p, host_port, auth)
        wait(lambda: node_rpc('getblockcount') is not None, 300, f'the node RPC ({name})')
        node_rpc('generatetoaddress', [101, ELSEWHERE])     # out of initial block download
        return node_rpc

    # LoneStrike Labs' node with its per-device login, as its exports.sh derives it
    start_node(NODE, 18332, (RPC_USER, RPC_PASS))

    # ---- 1. the released app ---------------------------------------------------
    data = os.path.join(tmp, 'app-data')
    os.makedirs(data)
    print(f'released app ({args.old_compose}) on {data}', flush=True)
    over = override(tmp, ['dashboard'])
    # it depends on LoneStrike Labs' node: that node's exports.sh, then its own
    old_env = umbrel_env.sourced(umbrel_env.LS_NODE, *([args.old_exports] if args.old_exports else []))
    compose(args.old_compose, over, data, 'up', '-d', exports=old_env)
    wait(lambda: http(PORTS['dashboard'], 'GET', '/api/status')[0] == 200, 300, 'the 1.4.x dashboard')
    k = APP_PASSWORD
    check('1.4.x: takes the payout address', http(PORTS['dashboard'], 'POST', '/api/address', {'address': PAYOUT}, key=k)[0] == 200)
    check('1.4.x: takes a difficulty range', http(PORTS['dashboard'], 'POST', '/api/diff', {'min': 2, 'start': 64, 'max': 0}, key=k)[0] == 200)
    code, sv2 = http(PORTS['dashboard'], 'POST', '/api/sv2', {'address': PAYOUT, 'sharesPerMinute': 12,
                                                            'workerTtlMin': 30, 'extranonce2Bytes': 8}, key=k)
    check('1.4.x: takes SV2 settings', code == 200, (code, sv2))
    time.sleep(5)                                       # the block scanner has seen the chain tip
    rpc('generatetoaddress', [2, PAYOUT])
    blocks_a = wait(lambda: (lambda st: st if len((st or {}).get('blockList') or []) >= 2 else None)(
        http(PORTS['dashboard'], 'GET', '/api/status')[1]), 240, 'the 1.4.x block scanner')['blockList']
    check('1.4.x: records the two blocks found to the address', len(blocks_a) >= 2, blocks_a)
    pub = wait(lambda: open(os.path.join(data, 'data', 'sv2', 'keys', 'authority.pub')).read().strip(), 240,
               'the SV2 pool key')
    compose(args.old_compose, over, data, 'down', exports=old_env)

    # ---- 2. updated to this app ---------------------------------------------------
    print(f'this app ({args.new_compose}), updated from it', flush=True)
    names = services_of(args.new_compose)
    over = override(tmp, [s for s in ('dashboard', 'api', 'ui') if s in names], args.pool_image,
                    args.dashboard_image, args.bridge_image)
    # 1.5.15: it depends on the App Store's node now, and the update chose none,
    # so umbrelOS sources that node's exports.sh, from its folder: not installed,
    # there is none. Only the app's own is sourced, and has to find the node it had.
    upd_env = umbrel_env.sourced(os.path.join(tmp, 'app-data-bitcoin-cash-node', 'exports.sh'), umbrel_env.CASH)
    check("updated with no node chosen: its exports.sh finds the node it had, LoneStrike Labs'",
          upd_env.get('APP_BITCOIN_CASH_NODE_NODE_IP') == NODE and upd_env.get('APP_BITCOIN_CASH_NODE_RPC_PORT') == '8332'
          and upd_env.get('APP_BITCOIN_CASH_NODE_ZMQ_HASHBLOCK_PORT') == '28332',
          {k: v for k, v in upd_env.items() if k.startswith('APP_BITCOIN_CASH_NODE_') and 'PASS' not in k})
    check('and logs in to it with its per-device login', (upd_env.get('APP_BITCOIN_CASH_NODE_RPC_USER'),
          upd_env.get('APP_BITCOIN_CASH_NODE_RPC_PASS')) == (RPC_USER, RPC_PASS), upd_env.get('APP_BITCOIN_CASH_NODE_RPC_USER'))
    compose(args.new_compose, over, data, 'up', '-d', exports=upd_env)
    init = sh('docker', 'inspect', '-f', '{{.State.ExitCode}}', f'{APP}_init-permissions_1', check=False).stdout.strip()
    check('the settings folders are handed to the api', init == '0', logs(f'{APP}_init-permissions_1'))
    api, ui = PORTS['api'], PORTS['ui']
    wait(lambda: http(api, 'GET', '/api/health')[0] == 200, 300, 'the api')
    code, mode = http(api, 'GET', '/api/auth/mode')
    check('pairs with the app password, as LoneStrike Cash', (code, mode) == (200, {'mode': 'password', 'platform': 'umbrel', 'coin': 'bch'}), mode)
    check('a wrong app password is refused', http(api, 'POST', '/api/auth/login', {'password': 'nope-nope-nope'})[0] == 401)
    code, login = http(api, 'POST', '/api/auth/login', {'password': APP_PASSWORD})
    key = (login or {}).get('key') if isinstance(login, dict) else None
    check('the app password returns the key', code == 200 and bool(key), login)
    code, cfg = http(api, 'GET', '/api/config', key=key)
    check('keeps the payout address', code == 200 and (cfg or {}).get('payoutAddress') == PAYOUT, cfg)
    code, diff = http(api, 'GET', '/api/cash/diff', key=key)
    check('keeps the difficulty range', code == 200 and isinstance(diff, dict)
          and (diff.get('min'), diff.get('start'), diff.get('max')) == (2, 64, 0), diff)
    code, sv2 = http(api, 'GET', '/api/cash/sv2', key=key)
    sv2s = json.dumps(sv2)
    check('keeps the SV2 settings', code == 200 and PAYOUT in sv2s and '12' in sv2s, sv2)
    code, ports = http(api, 'GET', '/api/ports', key=key)
    # 1.5.15: SV2 on 33335, so the App Store's LoneStrike Cash can have 33333
    check('gives miners the Cash ports and the SV2 key', code == 200 and ports.get('main') == '3335'
          and ports.get('sv2') == '33335' and ports.get('coin') == 'bch' and ports.get('sv2Pubkey') == pub, ports)
    check("SV2 miners reach it on the Umbrel's port 33335", tcp_open(33335))
    check("and port 33333 is left for the App Store's LoneStrike Cash", not tcp_open(33333))

    def state():
        return http(api, 'GET', '/api/state', key=key)[1] or {}

    def elsewhere(st):
        return [b for b in (st.get('blocksElsewhere') or []) if isinstance(b, dict)]

    def blocks_of(st):
        # 1.5.45: those that this pool found, and those that only paid the address. This test's node mines them itself
        return [b for b in (st.get('blocks') or []) if isinstance(b, dict)] + elsewhere(st)
    st = wait(lambda: (lambda s: s if len(blocks_of(s)) >= 2 else None)(state()), 120, 'the blocks, through the engine')
    check('shows the blocks found before the update', len(blocks_of(st)) >= 2, st.get('blocks'))
    # 1.5.39: the line at the bottom names the engine and its version. The compose file tells it, beside the image it pins
    says = in_container(f'{APP}_pool_1', 'asicseer-pool', '--version')
    said = re.search(r'asicseer-pool (\d+(?:\.\d+)+)', (says.stdout or '') + (says.stderr or ''))
    check('names its engine, in the version that the pool says itself', bool(said) and st.get('engine') == {'name': 'asicseer-pool', 'version': said.group(1)},
          (st.get('engine'), said and said.group(0), (says.stdout or '')[:120]))
    tip = rpc('getblockcount')
    st = wait(lambda: (lambda s: s if (s.get('network') or {}).get('height') == tip else None)(state()), 120, 'the node\'s height')
    check('reads the node: its height', (st.get('network') or {}).get('height') == tip, st.get('network'))
    rpc('generatetoaddress', [1, PAYOUT])
    st = wait(lambda: (lambda s: s if len(blocks_of(s)) >= 3 else None)(state()), 240, 'a new block, through the engine')
    check('finds a new block after the update', len(blocks_of(st)) >= 3, st.get('blocks'))
    # 1.5.45: a block that paid the address and doesn't say LoneStrike Cash was found on another pool. It was counted as a strike,
    # and went out to Pulse as one ("looks like my BCH app didnt find block 983934! Explorer shows parasite pool!")
    st = wait(lambda: (lambda s: s if len(elsewhere(s)) >= 3 else None)(state()), 60, 'what the node says of the blocks')
    check('the node says that this pool found none of them: listed apart, and not counted', not st.get('blocks') and all(b.get('external') for b in elsewhere(st))
          and (st.get('luck') or {}).get('blocksFound') == 0, (st.get('blocks'), elsewhere(st)[:1], st.get('luck')))
    # 1.5.40: the pool, its SV2 bridge and the pool's server hand back the memory they are done with, and the pool keeps
    # to one malloc arena: without that, nearly every one of its threads has its own (16 on a 6-core Umbrel) and fills it
    for part in ('pool', 'sv2-bridge', 'dashboard'):
        env = [x for x in in_container(f'{APP}_{part}_1', 'cat', '/proc/1/environ').stdout.split('\0') if x.startswith('MALLOC_')]
        check(f'the {part} hands freed memory back',
              sorted(env) == ['MALLOC_ARENA_MAX=1', 'MALLOC_MMAP_THRESHOLD_=131072', 'MALLOC_TRIM_THRESHOLD_=131072'], env)
    maps = in_container(f'{APP}_pool_1', 'sh', '-c',
                        'for p in /proc/[0-9]*; do case "$(readlink $p/exe)" in */asicseer-pool) cat $p/maps;; esac; done').stdout
    check('the pool keeps to one malloc arena', '[heap]' in maps and not arenas(maps), (len(maps), arenas(maps)))
    # 1.5.1: the header's ZMQ light hears the node's block broadcasts
    try:
        st = wait(lambda: (lambda s: s if (s.get('zmq') or {}).get('status') == 'live' else None)(state()), 60, 'the ZMQ light')
    except RuntimeError:
        st = state()
    check('the ZMQ light is on: it heard the block', (st.get('zmq') or {}).get('status') == 'live'
          and (st.get('zmq') or {}).get('lastBlockHeardAt'), st.get('zmq'))
    # 1.5.30: the tile on Umbrel's home screen is the app's own now, so it speaks the language the
    # dashboard is set to. umbrelOS asks for it at the address in umbrel-app.yml, and has no key
    where = re.search(r'endpoint: "ui:8080([^"]+)"', open(os.path.join(REPO, APP, 'umbrel-app.yml'), encoding='utf-8').read())
    tiles = lambda: http(PORTS['ui'], 'GET', where.group(1) if where else '/', raw=False)
    code, w = tiles()
    titles = [i.get('title') for i in (w or {}).get('items') or []] if isinstance(w, dict) else w
    check("Umbrel's home screen gets its four tiles, without a key", bool(where) and code == 200 and titles == ['Pool Hashrate', 'Workers', 'Blocks Found', 'Best Diff'], (code, titles))
    check('with the blocks found', code == 200 and w['items'][2]['text'] == str(len(state().get('blocks') or [])), w)
    http(api, 'POST', '/api/config', {'lang': 'es'}, key=key)
    es = [i.get('title') for i in tiles()[1]['items']]
    check('and in the language picked in the app', es[1] == 'Trabajadores' and es[2] != 'Blocks Found', es)
    http(api, 'POST', '/api/config', {'lang': 'en'}, key=key)
    # the port lights: the pool's V1 port answers a subscribe, the SV2 port a connect
    def ports_ok():
        h = (http(api, 'GET', '/api/stratum-health', key=key)[1] or {}).get('ports') or {}
        return h if all((h.get(p) or {}).get('status') == 'healthy' for p in ('3335', '33335')) else None
    try:
        health = wait(ports_ok, 120, 'the port lights')
    except RuntimeError:
        health = None
    check('both port lights are green: 3335 and 33335', bool(health),
          (http(api, 'GET', '/api/stratum-health', key=key)[1] or {}).get('ports'))
    # the pool keeps running: on regtest an x86 pool used to stop with SIGFPE a
    # second after each start (pool/patches/regtest-difficulty.patch), and the
    # entrypoint restarted it every 5 seconds
    plog = logs(f'{APP}_pool_1', 2000)
    # 1.5.2: one login for the pool, and the node takes it: no 401
    check('the pool gets its block templates: no 401 Unauthorized from the node', '401 Unauthorized' not in plog,
          [l for l in plog.splitlines() if '401' in l][-3:])
    check('the pool runs steadily: no crash', 'Floating point exception' not in plog and 'core dumped' not in plog,
          [l for l in plog.splitlines() if 'exception' in l or 'dumped' in l][-3:])
    check('the pool runs steadily: no restart loop since the update',
          plog.count('starting asicseer-pool') <= 3, plog.count('starting asicseer-pool'))
    # 1.5.4: what a miner gets. Cash's pool (solo) takes a username that starts
    # with a BCH address, the one it pays, and turns away anything else; The
    # Crew used to tell new miners "user: worker_name"
    sub, auth = stratum_login(f'{PAYOUT}.e2e_rig')
    check('a miner subscribes on 3335', bool(sub and sub.get('result')), sub)
    check('and is let in with the payout address as its username', bool(auth and auth.get('result') is True), auth)
    sub, auth = stratum_login('worker_name')
    check('a bare worker name is turned away', not (auth and auth.get('result') is True), auth)
    # 1.5.39: any name after the address will do, and what a phone's keyboard does to a pasted one is put right
    bad = {}
    for user in [f'{PAYOUT}.{n}' for n in ('Living Room', '1/2, left', 'Büro', '矿工🔥', 'NerdOCTAXE-γ', "it's \"mine\"", '<b>100%</b>', 'rig.1_a', '__proto__', 'x' * 150)] + [
            f' {PAYOUT} ', f'{PAYOUT}.pasted\n', f'{PAYOUT} .blank', f'{PAYOUT}_line', PAYOUT.split(':')[-1] + '.no prefix']:
        try:
            auth = stratum_login(user)[1]
        except Exception as e:  # noqa: BLE001
            auth = repr(e)
        if not (isinstance(auth, dict) and auth.get('result') is True):
            bad[user] = auth
    check('any name after the address is let in, whatever its letters', not bad, bad)
    # 1.5.19: a hashrate rental on the same port as everyone else starts at
    # 500,000, by its name or by NiceHash's software, and no home miner's
    # difficulty changes with one next to it (the app's range here starts at 64)
    rental_checks(check, PAYOUT, start=64)
    # 1.5.5: the dashboard reads what the pool counts. The pool (root) keeps its
    # stats in folders only root's group may open; the api (uid 1000) read
    # nothing there and showed 0 H/s and no miners while one was mining.
    r = in_container(f'{APP}_api_1', 'sh', '-c', 'cat /pool/logs/pool/pool.status > /dev/null && ls /pool/logs/users > /dev/null '
                     '&& for f in /pool/logs/users/*; do [ ! -e "$f" ] || cat "$f" > /dev/null || exit 1; done')
    check('the api can read the pool\'s stats: pool.status and every miner\'s file', r.returncode == 0, (r.stdout + r.stderr)[-300:])
    # a miner connected, with no shares yet (a CPU can't find one at difficulty
    # 2): the pool counts it in pool.status within a minute, and the dashboard
    # has to show that count
    so, sub, auth = stratum_miner(f'{PAYOUT}.e2e_rig')
    try:
        try:
            st = wait(lambda: (lambda s: s if ((s.get('pool') or {}).get('workers') or 0) >= 1 else None)(state()),
                      150, 'the pool\'s miner count on the dashboard')
        except RuntimeError:
            st = state()
        check('the dashboard shows the miner the pool counts', ((st.get('pool') or {}).get('workers') or 0) >= 1,
              {k: (st.get('pool') or {}).get(k) for k in ('workers', 'users', 'idle', 'lastPolledAt')})
    finally:
        so.close()
    if not health:
        # what the pool said, and what a miner on the host gets from port 3335
        print('    pool log:\n      ' + '\n      '.join(logs(f'{APP}_pool_1', 60).splitlines()[-60:]))
        try:
            with socket.create_connection(('127.0.0.1', 3335), timeout=5) as so:
                so.sendall(b'{"id": 1, "method": "mining.subscribe", "params": ["probe/1.0"]}\n')
                so.settimeout(5)
                print('    a subscribe on the host\'s 3335 gets:', so.recv(400)[:400])
        except Exception as e:  # noqa: BLE001
            print('    a subscribe on the host\'s 3335:', repr(e))

    # 1.5.7: an SV2 miner's shares on Strike Velocity and the Crew card. They
    # go to the SV2 pool, which asicseer-pool never sees, so with only SV2
    # miners Strike Velocity read 0 shares a second (its bars flat, its
    # headline an estimate from the hashrate) and an SV2 miner's Crew row had
    # no accepted-work bar or uptime strip; LoneStrike 3.9.19 counts the SV2
    # pool's accepted shares through the engine. On regtest every share a
    # miner finds is also a block: the pool logs "Block Found" in place of its
    # "valid share" line, and the engine, which reads that line, lists no SV2
    # miner (the real pool and miners are tests/sv2-pool's). So the pool's own
    # log gets the line a mainnet SV2 miner's share writes, in the format the
    # pool image's build checks, one every 5 s on a connection of its own; the
    # app's engine and api do the rest. The V1 miner above sent no shares.
    def sv2_view(s):
        shares = s.get('shares') or {}
        hist = [h for h in (shares.get('spsHistory') or []) if isinstance(h, dict)]
        rows = [w for w in (s.get('workers') or []) if isinstance(w, dict) and w.get('protocol') == 'sv2']
        return shares.get('sps1m') or 0, hist, rows

    def sv2_share(seq):
        t = time.time()
        stamp = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(t)) + '.%06dZ' % int((t % 1) * 1e6)
        h = hashlib.sha256(b'cash-app-e2e-sv2-%d' % seq).hexdigest()
        return (f'{stamp}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesStandard: '
                f'valid share | downstream_id: 900, channel_id: 1, sequence_number: {seq}, '
                f'share_hash: {h}, share_work: 4096.0\n')

    t0, seq, st, wrote = time.time(), 0, None, None
    while time.time() - t0 < 240:
        seq += 1
        wrote = subprocess.run(['docker', 'exec', '-i', f'{APP}_sv2-pool_1', 'sh', '-c', 'cat >> /data/pool_sv2.log'],
                               input=sv2_share(seq), capture_output=True, text=True, timeout=60)
        if wrote.returncode:
            break
        s_ = state()
        sps, hist, rows = sv2_view(s_)
        if (sps > 0 and hist and (hist[-1].get('sps') or 0) > 0
                and any((w.get('shares') or 0) > 0 and w.get('statusHistory') for w in rows)):
            st = s_
            break
        time.sleep(5)
    check("the SV2 pool's log takes the share lines", wrote is not None and wrote.returncode == 0,
          wrote and (wrote.stdout + wrote.stderr)[-300:])
    st = st or state()
    sps, hist, rows = sv2_view(st)
    print(f'  {seq} shares in {time.time() - t0:.0f} s; shares a second {sps}; newest bars '
          f'{[h.get("sps") for h in hist[-3:]]}; SV2 rows '
          f'{[(w.get("name"), w.get("shares"), w.get("status"), len(w.get("statusHistory") or [])) for w in rows]}', flush=True)
    check('the SV2 miner is on the Crew card', bool(rows), [w.get('name') for w in st.get('workers') or []])
    check("Strike Velocity counts its shares: shares a second above 0", sps > 0, sps)
    check('at about the rate it sends them (one every 5 s), not an estimate from the hashrate', 0.02 < sps < 2, sps)
    check('the newest Strike Velocity bar is above 0, not flat', bool(hist) and (hist[-1].get('sps') or 0) > 0, hist[-3:])
    check("its Crew row counts its accepted shares (the accepted-work bar)",
          any((w.get('shares') or 0) > 0 for w in rows), rows[:1])
    check('and has its uptime strip, online', any(any(isinstance(x, dict) and x.get('status') == 'online'
                                                       for x in (w.get('statusHistory') or [])) for w in rows), rows[:1])
    # 1.5.8: System Diagnostics' pool check reads the pool's last share, which
    # only V1 shares set: with SV2 miners only it said "No shares yet" and the
    # diagnostics DEGRADED (Gavin, 2026-12-18) while they mined
    diag = http(api, 'GET', '/api/health/detailed', key=key)[1] or {}
    pool_chk = (diag.get('checks') or {}).get('ckpool') or {}
    check("System Diagnostics' pool check sees the SV2 shares (not 'No shares yet')",
          pool_chk.get('status') == 'green' and str(pool_chk.get('value', '')).startswith('Share '), pool_chk)
    reds = [k for k, c in (diag.get('checks') or {}).items() if isinstance(c, dict) and c.get('status') == 'red']
    check('so it is no reason for DEGRADED', 'ckpool' not in reds, reds)
    if not (sps > 0 and rows):
        eng = http(PORTS['dashboard'], 'GET', '/api/status')[1] or {}
        print('    the engine\'s SV2 rows:', [w for w in (eng.get('workerList') or []) if isinstance(w, dict)
                                              and w.get('proto') == 'SV2'][:3], flush=True)

    # 1.5.19: what the dashboard's "Crack the Vault" card is told about a
    # rental: its shares, and a block it finds on this chain
    def log_lines(text):
        r = subprocess.run(['docker', 'exec', '-i', f'{APP}_pool_1', 'sh', '-c',
                            'cd /pool/logs && d=$(ls | grep -E "^[0-9a-f]{8}$" | sort | tail -n 1) && f=$(ls "$d"/*.sharelog 2>/dev/null | tail -n 1) '
                            '&& cat >> "${f:-$d/0000000000000001.sharelog}"'], input=text, capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError('the share log: ' + (r.stdout + r.stderr)[-300:])
    rental_card_checks(check, lambda pred, secs: settle(pred, secs, 'the rental'), state, lambda: rpc('getblockcount'), log_lines, PAYOUT)

    reset_req = os.path.join(data, 'data', 'pool', 'config', 'reset_request')
    if os.path.exists(reset_req):
        os.remove(reset_req)
    code, out = http(api, 'POST', '/api/reset-best-diff', {}, key=key)
    check('resets best shares', code == 200, out)
    time.sleep(2)
    check('without restarting the pool', not os.path.exists(reset_req))
    code, out = http(api, 'POST', '/api/cash/diff', {'min': 4, 'start': 128, 'max': 0}, key=key)
    check('saves a new difficulty range', code == 200 and http(api, 'GET', '/api/cash/diff', key=key)[1].get('start') == 128, out)
    code, out = http(api, 'POST', '/api/setup', {'payoutAddress': PAYOUT2}, key=key)
    addr_file = os.path.join(data, 'data', 'pool', 'config', 'bch_address')
    got = wait(lambda: open(addr_file).read().strip() == PAYOUT2 or None, 30, 'the new address in the pool\'s file') if code == 200 else None
    check('writes a new payout address into the pool\'s file', code == 200 and got, (code, out))
    check('as uid 1000', os.stat(addr_file).st_uid == 1000, os.stat(addr_file).st_uid)
    check('with share logging on for the dashboard', os.path.exists(os.path.join(data, 'data', 'pool', 'config', 'logshares')))

    code, coin = http(ui, 'GET', '/coin.js', raw=True)
    ver = re.search(r'LS_APP_VERSION: "([^"]+)"', open(args.new_compose).read()).group(1)
    check(f'the ui runs in Cash mode, as {ver}', code == 200 and "__LS_COIN='bch'" in coin and f"__LS_APP_VERSION='{ver}'" in coin, coin)
    code, page = http(ui, 'GET', '/', raw=True)
    check('the ui serves the dashboard', code == 200 and '<div id="root"' in page, page[:200])
    # 1.5.2: what an iPhone adding it to the Home Screen gets: Cash's name, and
    # its green icon (LoneStrike 3.9.13 serves /bch/'s files at these addresses)
    check('the page names LoneStrike Cash for the Home Screen', '<title>LoneStrike Cash</title>' in page
          and 'name="apple-mobile-web-app-title" content="LoneStrike Cash"' in page, page[:600])
    def raw_bytes(path):
        with urllib.request.urlopen(f'http://127.0.0.1:{ui}{path}', timeout=20) as r:
            return r.read()
    # 1.5.3: Safari asks for Home Screen icons without cookies, and browsers
    # ask for the manifest without them, so each address the page and the
    # manifest name has to get past Umbrel's login without one: its path,
    # read without the query string, is an exact PROXY_AUTH_WHITELIST entry
    # (which every umbrelOS lets through). And each is new (LoneStrike 3.9.14's
    # ?v=2): up to 1.5.1 these files were sent as unchanging for 30 days.
    class Links(HTMLParser):
        found = []
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == 'link' and set((a.get('rel') or '').lower().split()) & {'icon', 'apple-touch-icon', 'manifest'}:
                self.found.append(a.get('href') or '')
            if tag == 'meta' and a.get('property') == 'og:image':
                self.found.append(a.get('content') or '')
    links = Links()
    links.feed(page)
    addresses = list(links.found)
    mf = [a for a in addresses if 'manifest' in a]
    man = json.loads(raw_bytes(mf[0])) if len(mf) == 1 else {}
    check('the manifest names LoneStrike Cash', man.get('name') == 'LoneStrike Cash', (mf, man))
    addresses += [i.get('src', '') for i in man.get('icons', [])]
    wl = re.search(r'PROXY_AUTH_WHITELIST:\s*"([^"]*)"', open(args.new_compose).read())
    rules = [x for x in re.split(r'[, ]+', wl.group(1)) if x] if wl else []
    check('the page and manifest name the Home Screen icons', len(set(addresses)) >= 5, addresses)
    for a in sorted(set(addresses)):
        bare = a.split('?')[0]
        check(f'{a}: gets past Umbrel\'s login without one', bare in rules, rules)
        check(f'{a}: a new address (?v=), not one a phone kept', '?v=' in a)
        if bare.endswith('.png'):
            mine, cash = raw_bytes(a), raw_bytes('/bch' + bare)
            check(f'{a}: the Home Screen icon is Cash\'s own', mine == cash and len(cash) > 500, (len(mine), len(cash)))
    check('the login whitelist is those files, /metrics and /api/device, nothing more',
          sorted(rules) == sorted({a.split('?')[0] for a in addresses} | {'/metrics', '/api/device'}), rules)
    check('and passes /api through to the api', http(ui, 'GET', '/api/auth/mode')[1] == mode)
    compose(args.new_compose, over, data, 'down', exports=upd_env)

    # ---- 4. + 5. fresh installs, on either node --------------------------------------
    def runs_on(tag, data_dir, exports, node_rpc):
        """a fresh install of this app on the node `exports` names: everything
        that talks to the node gets what it needs from it. Left running."""
        os.makedirs(data_dir)
        print(f'a fresh install of this app on {data_dir}, on {tag}', flush=True)
        compose(args.new_compose, over, data_dir, 'up', '-d', exports=exports)
        wait(lambda: http(api, 'GET', '/api/health')[0] == 200, 300, 'the api')
        key = (http(api, 'POST', '/api/auth/login', {'password': APP_PASSWORD})[1] or {}).get('key')
        check(f'{tag}: pairs with the app password', bool(key))
        check(f'{tag}: asks for a payout address', not (http(api, 'GET', '/api/config', key=key)[1] or {}).get('payoutAddress'))
        code, out = http(api, 'POST', '/api/setup', {'payoutAddress': PAYOUT}, key=key)
        addr_file = os.path.join(data_dir, 'data', 'pool', 'config', 'bch_address')
        got = settle(lambda: os.path.exists(addr_file) and open(addr_file).read().strip() == PAYOUT or None, 30, 'the address file')
        check(f'{tag}: the address reaches the pool', code == 200 and got, (code, out))
        code, out = http(api, 'POST', '/api/cash/sv2', {'address': PAYOUT}, key=key)
        check(f'{tag}: turns Stratum V2 on', code == 200, (code, out))

        def st():
            return http(api, 'GET', '/api/state', key=key)[1] or {}
        tip = node_rpc('getblockcount')
        got = settle(lambda: (lambda x: x if (x.get('network') or {}).get('height') == tip else None)(st()), 120, 'the height')
        check(f'{tag}: the api reads the node: its height', bool(got), st().get('network'))
        time.sleep(5)                                   # the block scanner has seen the chain tip
        node_rpc('generatetoaddress', [1, PAYOUT])
        got = settle(lambda: (lambda x: x if blocks_of(x) else None)(st()), 240, 'the block, through the engine')
        check(f'{tag}: the engine records the block found to the address', bool(got), st().get('blocks'))
        got = settle(lambda: (lambda x: x if (x.get('zmq') or {}).get('status') == 'live' else None)(st()), 60, 'the ZMQ light')
        check(f'{tag}: the ZMQ light is on: it heard the block', bool(got), st().get('zmq'))
        sub, auth = stratum_login(f'{PAYOUT}.e2e_rig')
        check(f'{tag}: the pool lets a miner in on 3335', bool(sub and sub.get('result')) and bool(auth and auth.get('result') is True),
              (sub, auth))
        plog = logs(f'{APP}_pool_1', 2000)
        check(f'{tag}: the pool gets its block templates: no 401 Unauthorized from the node', '401 Unauthorized' not in plog,
              [l for l in plog.splitlines() if '401' in l][-3:])
        got = settle(lambda: '[bridge] template' in logs(f'{APP}_sv2-bridge_1', 400) and ' pushed (' in logs(f'{APP}_sv2-bridge_1', 400),
                     180, "the bridge's templates")
        check(f"{tag}: the SV2 bridge gets block templates from the node for the SV2 pool", bool(got),
              logs(f'{APP}_sv2-bridge_1', 15)[-600:])
        def lights():
            h = (http(api, 'GET', '/api/stratum-health', key=key)[1] or {}).get('ports') or {}
            return h if all((h.get(p) or {}).get('status') == 'healthy' for p in ('3335', '33335')) else None
        got = settle(lights, 120, 'the port lights')
        check(f'{tag}: both port lights are green: 3335 and 33335', bool(got),
              (http(api, 'GET', '/api/stratum-health', key=key)[1] or {}).get('ports'))
        check(f"{tag}: SV2 miners reach it on the Umbrel's port 33335", tcp_open(33335))
        return key

    # 4. the App Store's node: its exports.sh, then this app's
    store_node_rpc = start_node(STORE_NODE, 18342, STORE_AUTH, STORE_IP)
    store_env = umbrel_env.sourced(umbrel_env.STORE_NODE, umbrel_env.CASH)
    check("the App Store's node chosen: the app uses its settings, not LoneStrike Labs' node's",
          store_env.get('APP_BITCOIN_CASH_NODE_NODE_IP') == STORE_IP
          and (store_env.get('APP_BITCOIN_CASH_NODE_RPC_USER'), store_env.get('APP_BITCOIN_CASH_NODE_RPC_PASS')) == STORE_AUTH,
          store_env.get('APP_BITCOIN_CASH_NODE_NODE_IP'))
    fresh = os.path.join(tmp, 'fresh-on-store-node')
    runs_on("the App Store's node", fresh, store_env, store_node_rpc)
    compose(args.new_compose, over, fresh, 'down', exports=store_env)

    # 5. LoneStrike Labs' node, chosen: its exports.sh (29.1.49 stands in for the
    # App Store's), then this app's
    ls_env = umbrel_env.sourced(umbrel_env.LS_NODE, umbrel_env.CASH)
    check("LoneStrike Labs' node chosen: the app uses its settings",
          ls_env.get('APP_BITCOIN_CASH_NODE_NODE_IP') == NODE
          and (ls_env.get('APP_BITCOIN_CASH_NODE_RPC_USER'), ls_env.get('APP_BITCOIN_CASH_NODE_RPC_PASS')) == (RPC_USER, RPC_PASS),
          ls_env.get('APP_BITCOIN_CASH_NODE_NODE_IP'))
    fresh = os.path.join(tmp, 'fresh-on-ls-node')
    runs_on("LoneStrike Labs' node", fresh, ls_env, rpc)

    if args.store_compose:
        # the App Store's LoneStrike Cash next to it, on the same node: it chose
        # LoneStrike Labs' node too, so umbrelOS sources that node's exports.sh
        # (and the app's own, if it ever has one)
        sdata = os.path.join(tmp, 'store-app-data')
        os.makedirs(sdata)
        sover = os.path.join(tmp, 'store-override.yml')
        with open(sover, 'w') as f:
            f.write('\n'.join(['services:', '  app_proxy:', '    image: busybox:1.36', '    command: ["sleep", "infinity"]',
                               '  api:', '    ports:', f'      - "127.0.0.1:{STORE_API}:3001"',
                               'networks:', '  default:', '    external: true', f'    name: {NET}']) + '\n')
        s_env = umbrel_env.sourced(umbrel_env.LS_NODE, *([args.store_exports] if args.store_exports else []))
        print(f"the App Store's LoneStrike Cash ({args.store_compose}) next to it, on LoneStrike Labs' node", flush=True)
        compose(args.store_compose, sover, sdata, 'up', '-d', exports=s_env, project=STORE_APP, password=STORE_APP_PASSWORD)
        up = settle(lambda: http(STORE_API, 'GET', '/api/health')[0] == 200, 300, "the App Store app's api")
        check("App Store's LoneStrike Cash: starts next to this app, on the same node", bool(up),
              logs(f'{STORE_APP}_api_1', 30)[-800:])
        skey = (http(STORE_API, 'POST', '/api/auth/login', {'password': STORE_APP_PASSWORD})[1] or {}).get('key')
        check("App Store's LoneStrike Cash: pairs with its own app password", bool(skey))
        code, out = http(STORE_API, 'POST', '/api/setup', {'payoutAddress': PAYOUT2}, key=skey)
        check("App Store's LoneStrike Cash: takes its payout address", code == 200, (code, out))
        code, sports = http(STORE_API, 'GET', '/api/ports', key=skey)
        check("App Store's LoneStrike Cash: gives miners its own ports, 3383 and 33333",
              code == 200 and (sports or {}).get('main') == '3383' and (sports or {}).get('sv2') == '33333', sports)
        tip = rpc('getblockcount')
        got = settle(lambda: (lambda x: x if (x.get('network') or {}).get('height') == tip else None)(
            http(STORE_API, 'GET', '/api/state', key=skey)[1] or {}), 120, "the App Store app's height")
        check("App Store's LoneStrike Cash: reads the same node", bool(got),
              (http(STORE_API, 'GET', '/api/state', key=skey)[1] or {}).get('network'))
        sub, auth = (None, None)
        got = settle(lambda: (lambda r: r if r[1] and r[1].get('result') is True else None)(stratum_login(f'{PAYOUT2}.e2e_rig', 3383)),
                     120, "the App Store app's pool")
        if got:
            sub, auth = got
        check("App Store's LoneStrike Cash: its pool lets a miner in on 3383", bool(auth and auth.get('result') is True),
              logs(f'{STORE_APP}_pool_1', 20)[-600:])
        check("App Store's LoneStrike Cash: its SV2 port 33333 answers", tcp_open(33333))
        sub, auth = stratum_login(f'{PAYOUT}.e2e_rig')
        check('and this app keeps working next to it: a miner is let in on 3335, SV2 still on 33335',
              bool(auth and auth.get('result') is True) and tcp_open(33335) and http(api, 'GET', '/api/health')[0] == 200, auth)
        if not args.keep:
            compose(args.store_compose, sover, sdata, 'down', exports=s_env, project=STORE_APP, password=STORE_APP_PASSWORD)
    else:
        print("  (no --store-compose: the App Store's LoneStrike Cash is not run next to it)", flush=True)
    if not args.keep:
        compose(args.new_compose, over, fresh, 'down', exports=ls_env)
    return tmp


if __name__ == '__main__':
    tmp = None
    try:
        tmp = main()
    except Exception as e:  # noqa: BLE001 -- report, print what the containers said, fail
        failures.append(f'stopped: {e}')
        print(f'  FAIL stopped: {e}', flush=True)
        for n in ('init-permissions', 'api', 'ui', 'dashboard', 'pool', 'sv2-bridge', 'sv2-pool'):
            print(f'---- {APP}_{n}_1 ----\n{logs(f"{APP}_{n}_1", 60)}', flush=True)
        for n in ('api', 'pool', 'sv2-bridge', 'sv2-pool'):
            print(f'---- {STORE_APP}_{n}_1 ----\n{logs(f"{STORE_APP}_{n}_1", 30)}', flush=True)
        for n in (NODE, STORE_NODE):
            print(f'---- {n} ----\n{logs(n, 40)}', flush=True)
    finally:
        if not args.keep:
            cleanup()
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
    print(f'{len(failures)} failed' if failures else 'all checks passed', flush=True)
    sys.exit(1 if failures else 0)
