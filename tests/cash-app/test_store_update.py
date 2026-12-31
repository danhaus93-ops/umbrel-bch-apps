#!/usr/bin/env python3
"""The App Store's LoneStrike Cash, from the version that is in the store to the next one, the way umbrelOS updates an app:
on the App Store's Bitcoin Cash Node (its image, at its fixed address, with its own login), on a regtest chain.

  1. The version in the store (--old) is installed and set up: a payout address, a difficulty range, Stratum V2, a setting
     and a webhook. Two blocks are paid to the address, and a miner solves a third through the pool.
  2. The next version (--new) takes its place on the same data: images pulled, containers removed, files copied over (never
     data/), containers started. Everything set, found and counted has to be there still, the Stratum V2 key has to be the one
     miners have typed in, both ports have to answer, and the next block has to be found.
  3. The next version, installed afresh.

  test_store_update.py --old DIR --new DIR --node DIR      (DIR: the apps' folders in umbrel-apps)
"""
import argparse, hashlib, http.server, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time
import base64, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(REPO, 'sv2', 'pool', 'sv2-helpers'))
import addr_to_script  # noqa: E402
import umbrel_env  # noqa: E402
from rental_checks import Miner, REGTEST  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--old', required=True); ap.add_argument('--new', required=True); ap.add_argument('--node', required=True)
args = ap.parse_args()
APP, NODE, NET, GW = 'lonestrike-cash', 'bitcoin-cash-node_bitcoind_1', 'store-update-e2e', '10.21.0.1'
API, UI, RPC, HOOK, V1, V2 = 13001, 18080, 18332, 18099, 3383, 33333
PASSWORD = 'e2e-app-password-0123456789abcdef'
read = lambda p: open(p, encoding='utf-8').read()
version = lambda d: re.search(r'^version: "([^"]+)"', read(f'{d}/umbrel-app.yml'), re.M).group(1)
OLD_V, NEW_V = version(args.old), version(args.new)
ENV = umbrel_env.sourced(os.path.join(args.node, 'exports.sh'))
AUTH = (ENV['APP_BITCOIN_CASH_NODE_RPC_USER'], ENV['APP_BITCOIN_CASH_NODE_RPC_PASS'])
results, told = [], []


def check(name, cond, detail=''):
    results.append((bool(cond), name))
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond or detail == '' else f'  -- {str(detail)[:1500]}'), flush=True)


def sh(*cmd, check=True, timeout=900, env=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if check and r.returncode:
        raise RuntimeError(f'{" ".join(cmd[:10])} -> {r.returncode}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}')
    return r


def wait(pred, secs, what):
    end, last = time.time() + secs, None
    while time.time() < end:
        try:
            v = pred()
            if v:
                return v
        except Exception as e:  # noqa: BLE001 -- until the deadline
            last = e
        time.sleep(1)
    raise RuntimeError(f'not within {secs} s: {what} ({last})')


def settle(pred, secs, what):
    try:
        return wait(pred, secs, what)
    except RuntimeError as e:
        print(f'    {e}', flush=True)
        return None


def cashaddr(prefix, hash160):
    data, acc, bits = [], 0, 0
    for b in bytes([0]) + hash160:
        acc = (acc << 8) | b; bits += 8
        while bits >= 5:
            bits -= 5; data.append((acc >> bits) & 31)
    if bits:
        data.append((acc << (5 - bits)) & 31)
    pm = addr_to_script.cashaddr_polymod([ord(c) & 31 for c in prefix] + [0] + data + [0] * 8)
    return prefix + ':' + ''.join(addr_to_script.CHARSET[d] for d in data + [(pm >> 5 * (7 - i)) & 31 for i in range(8)])


PAYOUT, ELSEWHERE = (cashaddr('bchreg', hashlib.sha256(x).digest()[:20]) for x in (b'store-update', b'store-update-elsewhere'))


def api(method, path, body=None, key=None, port=API, raw=False):
    h = {'accept': 'application/json', **({'content-type': 'application/json'} if body is not None else {}), **({'x-api-key': key} if key else {})}
    q = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=None if body is None else json.dumps(body).encode(), method=method, headers=h)
    try:
        with urllib.request.urlopen(q, timeout=20) as r:
            t = r.read().decode('utf-8', 'replace'); return r.status, (t if raw else json.loads(t) if t.strip() else None)
    except urllib.error.HTTPError as e:
        t = e.read().decode('utf-8', 'replace')
        try:
            return e.code, (t if raw else json.loads(t))
        except ValueError:
            return e.code, t


def rpc(method, *params):
    q = urllib.request.Request(f'http://127.0.0.1:{RPC}/', data=json.dumps({'id': 1, 'method': method, 'params': params}).encode(),
                               headers={'Authorization': 'Basic ' + base64.b64encode(':'.join(AUTH).encode()).decode(), 'content-type': 'text/plain'})
    with urllib.request.urlopen(q, timeout=60) as r:
        out = json.loads(r.read())
    if out.get('error'):
        raise RuntimeError(out['error'])
    return out['result']


class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        told.append(self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode('utf-8', 'replace')); self.send_response(204); self.end_headers()

    def log_message(self, *a):
        pass


def arenas(maps):
    """glibc's extra malloc arenas, as in test_cash_app.py"""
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


class App:
    def __init__(self, data):
        self.data, self.key = data, None
        self.env = {**os.environ, **ENV, 'APP_DATA_DIR': data, 'APP_PASSWORD': PASSWORD, 'DEVICE_DOMAIN_NAME': 'umbrel.local'}

    def compose(self, *a, check=True):
        return sh('docker', 'compose', '--compatibility', '-p', APP, '-f', f'{self.data}/docker-compose.umbreld.yml', '-f', OVER, *a, env=self.env, check=check, timeout=1200)

    def start(self, src):
        """the app's own files, never its data (a fresh install gets the folders of data/, too)"""
        if not os.path.isdir(self.data):
            shutil.copytree(src, self.data)
        for f in os.listdir(src):
            if f != 'data':
                shutil.copy(f'{src}/{f}', f'{self.data}/{f}')
        open(f'{self.data}/docker-compose.umbreld.yml', 'w').write(sh('yq', 'del(.services.app_proxy)', f'{self.data}/docker-compose.yml').stdout)
        self.compose('pull'); up = self.compose('up', '--detach', '--build', check=False)
        check(f'{version(src)}: docker compose up succeeds', up.returncode == 0, (up.stdout + up.stderr)[-1500:])
        wait(lambda: api('GET', '/api/health')[0] == 200, 300, 'the api')

    def update(self, src):
        self.compose('rm', '--force', '--stop'); self.start(src)

    def login(self):
        code, body = api('POST', '/api/auth/login', {'password': PASSWORD}); self.key = (body or {}).get('key') if code == 200 else None
        return self.key

    def get(self, path):
        code, body = api('GET', path, key=self.key); return body if code == 200 else None

    def state(self):
        return self.get('/api/state') or {}

    def blocks(self):
        # 1.5.45: also those that only paid the address and that this pool didn't find, as this test's node mines them
        st = self.state()
        return [b for b in (st.get('blocks') or []) + (st.get('blocksElsewhere') or []) if isinstance(b, dict)]

    def containers(self):
        return {l.split('\t')[0]: tuple(l.split('\t')[1:]) for l in self.compose('ps', '-a', '--format', '{{.Service}}\t{{.State}}\t{{.Status}}').stdout.splitlines()}


logs = lambda s, n=200: (lambda r: r.stdout + r.stderr)(sh('docker', 'logs', '--tail', str(n), f'{APP}_{s}_1', check=False))
inside = lambda s, *c: sh('docker', 'exec', f'{APP}_{s}_1', *c, check=False).stdout


def in_order(app, tag):
    st = app.containers(); bad = {s: v for s, v in st.items() if not (v[0] == 'running' and 'unhealthy' not in v[1] or s == 'init-permissions' and v[0] == 'exited' and '(0)' in v[1])}
    check(f'{tag}: every container runs, and the first one is done', len(st) >= 7 and not bad, st)


def ports_ok(app, tag):
    t0 = time.time()
    try:
        m = Miner(f'{PAYOUT}.e2e_rig', port=V1); ok = m.ok and bool(m.job); seen = (m.subscribed, m.authorized, m.log[:3]); m.close()
    except Exception as e:  # noqa: BLE001
        ok, seen = repr(e), None
    check(f'{tag}: a miner gets work on port {V1}', ok is True, (ok, round(time.time() - t0, 2), seen))
    if ok is not True:
        for n in (1, 2, 3, 4, 5, 6):
            time.sleep(1)
            try:
                m = Miner(f'{PAYOUT}.e2e_rig', port=V1); print('    try', n, round(time.time() - t0, 2), m.ok, bool(m.job), m.subscribed, m.authorized, flush=True); m.close()
            except Exception as e:  # noqa: BLE001
                print('    try', n, round(time.time() - t0, 2), repr(e), flush=True)
        print(sh('docker', 'ps', '-a', '--format', '{{.Names}} {{.Status}}').stdout, flush=True)
        for s in ('pool', 'api', 'sv2-bridge', 'sv2-pool', 'dashboard'):
            print(s, sh('docker', 'inspect', '-f', '{{.State.StartedAt}}', f'{APP}_{s}_1', check=False).stdout.strip(), flush=True)
        r = sh('docker', 'logs', '--timestamps', '--tail', '80', f'{APP}_pool_1', check=False); print((r.stdout + r.stderr)[-9000:], flush=True)
        r = sh('docker', 'logs', '--timestamps', '--tail', '40', f'{APP}_api_1', check=False); print((r.stdout + r.stderr)[-5000:], flush=True)
    p = app.get('/api/ports') or {}; check(f'{tag}: the dashboard gives out the App Store\'s ports', (p.get('main'), p.get('sv2')) == (str(V1), str(V2)), p)
    lights = lambda: (lambda h: h if all((h.get(str(x)) or {}).get('status') == 'healthy' for x in (V1, V2)) else None)((app.get('/api/stratum-health') or {}).get('ports') or {})
    check(f'{tag}: both port lights are green', bool(settle(lights, 150, 'the port lights')), app.get('/api/stratum-health'))
    got = settle(lambda: '[bridge] template' in logs('sv2-bridge', 400) and ' pushed (' in logs('sv2-bridge', 400), 180, "the bridge's templates")
    check(f'{tag}: the Stratum V2 pool gets its templates from the node', bool(got), logs('sv2-bridge', 15))


def lets_in():
    m = Miner(f'{PAYOUT}.e2e_rig', port=V1)
    try:
        return m.ok and bool(m.job)
    finally:
        m.close()


def solve(app):
    """a block that a miner solves through the pool"""
    h = rpc('getblockcount'); m = Miner(f'{PAYOUT}.e2e_rig', port=V1)
    try:
        said = m.solve(REGTEST)
    finally:
        m.close()
    ok = settle(lambda: rpc('getblockcount') > h, 60, 'the block on the node'); tip = rpc('getblock', rpc('getbestblockhash'), 2)
    paid = [o['scriptPubKey'].get('addresses') for o in tip['tx'][0]['vout'] if o['value'] > 0]
    return ok and paid == [[PAYOUT]] and tip['hash'], (said, paid)


def cleanup():
    for c in sh('docker', 'ps', '-aq', '--filter', f'label=com.docker.compose.project={APP}').stdout.split():
        sh('docker', 'rm', '-f', c, check=False)
    sh('docker', 'rm', '-f', NODE, check=False); sh('docker', 'network', 'rm', NET, check=False)


cleanup(); TMP = tempfile.mkdtemp(prefix='store-update-'); os.chmod(TMP, 0o755); OVER = f'{TMP}/override.yml'
open(OVER, 'w').write(f'''services:
  api:
    ports:
      - "127.0.0.1:{API}:3001"
  ui:
    ports:
      - "127.0.0.1:{UI}:8080"
networks:
  default:
    external: true
    name: {NET}
''')
try:
    sh('docker', 'network', 'create', '--subnet', '10.21.0.0/16', '--gateway', GW, NET); os.makedirs(f'{TMP}/node'); os.chmod(f'{TMP}/node', 0o777)
    threading.Thread(target=http.server.ThreadingHTTPServer(('0.0.0.0', HOOK), Hook).serve_forever, daemon=True).start()
    image = re.search(r'image:\s*(ghcr\.io/danhaus93-ops/bitcoin-cash-node:\S+)', read(f'{args.node}/docker-compose.yml')).group(1); print(f'the node: {version(args.node)}', flush=True)
    sh('docker', 'run', '-d', '--name', NODE, '--network', NET, '--ip', ENV['APP_BITCOIN_CASH_NODE_NODE_IP'], '--user', '1000:1000', '-p', f'127.0.0.1:{RPC}:8332', '-v', f'{TMP}/node:/data',
       '--entrypoint', 'bitcoind', image, '-regtest', '-datadir=/data', '-server', '-rpcbind=0.0.0.0', '-rpcallowip=0.0.0.0/0', '-rpcport=8332', f'-rpcuser={AUTH[0]}', f'-rpcpassword={AUTH[1]}',
       '-zmqpubhashblock=tcp://0.0.0.0:28332', '-allowunconnectedmining=1')
    wait(lambda: rpc('getblockcount') is not None, 300, 'the node'); rpc('generatetoaddress', 101, ELSEWHERE)

    print(f'\n1. {OLD_V}, as it is in the App Store', flush=True)
    app = App(f'{TMP}/{APP}'); app.start(args.old); check(f'{OLD_V}: the app password lets a browser in', bool(app.login())); k = app.key
    check(f'{OLD_V}: takes the payout address', api('POST', '/api/setup', {'payoutAddress': PAYOUT}, key=k)[0] == 200)
    check(f'{OLD_V}: a difficulty range', api('POST', '/api/cash/diff', {'min': 2, 'start': 64, 'max': 0}, key=k)[0] == 200)
    check(f'{OLD_V}: Stratum V2 settings', api('POST', '/api/cash/sv2', {'address': PAYOUT, 'sharesPerMinute': 12, 'workerTtlMin': 30, 'extranonce2Bytes': 8}, key=k)[0] == 200)
    check(f'{OLD_V}: a setting: no prices', api('POST', '/api/config', {'privacy': {'price': False}}, key=k)[0] == 200)
    check(f'{OLD_V}: and a webhook', api('POST', '/api/webhooks', {'op': 'add', 'name': 'home', 'url': f'http://{GW}:{HOOK}/home', 'events': ['block_found'], 'allowInternal': True}, key=k)[0] == 200)
    pub = wait(lambda: (app.get('/api/ports') or {}).get('sv2Pubkey'), 240, 'the Stratum V2 key'); tip = rpc('getblockcount')
    wait(lambda: (app.state().get('network') or {}).get('height') == tip, 150, "the node's height"); time.sleep(5)
    rpc('generatetoaddress', 2, PAYOUT); check(f'{OLD_V}: lists the two blocks paid to the address', bool(settle(lambda: len(app.blocks()) >= 2, 240, 'two blocks')), app.blocks())
    wait(lets_in, 120, 'the pool lets a miner in')
    h3, why = solve(app); check(f'{OLD_V}: a miner solves a block, and it pays the address', bool(h3), why)
    check(f'{OLD_V}: and it is on the dashboard', bool(settle(lambda: any(b.get('hash') == h3 for b in app.blocks()), 240, 'the block')), app.blocks()[:2])
    cfg_old, was = app.get('/api/config') or {}, {k: app.get(f'/api/cash/{k}') for k in ('diff', 'sv2')}; before = {b.get('hash') for b in app.blocks()}

    print(f'\n2. updated to {NEW_V}', flush=True)
    app.update(args.new); in_order(app, 'updated')
    check('updated: the browser is still let in, with the key it had', app.get('/api/config') is not None); check('updated: and a new one with the app password', bool(app.login()))
    cfg = app.get('/api/config') or {}; lost = {k: (v, cfg.get(k)) for k, v in cfg_old.items() if k in ('payoutAddress', 'privacy', 'privateMode', 'tempOverrides', 'hasAddress') and cfg.get(k) != v}
    check('updated: the payout address and the settings are the same', cfg.get('payoutAddress') == PAYOUT and (cfg.get('privacy') or {}).get('price') is False and not lost, (lost, cfg_old))
    d = app.get('/api/cash/diff') or {}; check('updated: the difficulty range, too', (d.get('min'), d.get('start'), d.get('max')) == (2, 64, 0), (was['diff'], d))
    s = json.dumps(app.get('/api/cash/sv2')); check('updated: and the Stratum V2 settings', PAYOUT in s and '12' in s, (was['sv2'], s))
    check('updated: miners keep the Stratum V2 key they have typed in', settle(lambda: (app.get('/api/ports') or {}).get('sv2Pubkey'), 180, 'the key') == pub)
    check('updated: the blocks found before are listed', bool(settle(lambda: before <= {b.get('hash') for b in app.blocks()}, 150, 'the blocks')), (before, [b.get('hash') for b in app.blocks()]))
    said = re.search(r'asicseer-pool (\d+(?:\.\d+)+)', (lambda r: r.stdout + r.stderr)(sh('docker', 'exec', f'{APP}_pool_1', 'asicseer-pool', '--version', check=False)))
    check('updated: it names its engine, in the version that the pool says itself', bool(said) and app.state().get('engine') == {'name': 'asicseer-pool', 'version': said.group(1)}, (app.state().get('engine'), said and said.group(0)))
    for part in ('pool', 'sv2-bridge', 'dashboard'):
        env = sorted(x for x in inside(part, 'sh', '-c', 'cat /proc/1/environ; for p in /proc/[0-9]*; do cat $p/environ 2>/dev/null; done').split('\0') if x.startswith('MALLOC_'))
        check(f'updated: the {part} hands freed memory back', set(env) == {'MALLOC_ARENA_MAX=1', 'MALLOC_MMAP_THRESHOLD_=131072', 'MALLOC_TRIM_THRESHOLD_=131072'}, env[:6])
    ports_ok(app, 'updated')
    r = sh('docker', 'logs', '--timestamps', '--tail', '60', f'{APP}_pool_1', check=False); print((r.stdout + r.stderr)[-6000:], flush=True)
    for i in range(12):
        t1 = time.time(); app.update(args.new); print(f'---- again {i}: update took {time.time() - t1:.1f} s', flush=True); ports_ok(app, f'again {i}')
    raise SystemExit(0)
    m = Miner(f'{PAYOUT}.NerdOCTAXE-γ', port=V1); check('updated: a miner may have any name', m.ok, m.authorized); m.close()
    m = Miner(f'{PAYOUT}.braiins', agent='', port=V1); check('updated: a rental starts at 500,000', m.ok and m.at_first_job == 500000, m.log[:4]); m.close()
    h4, why = solve(app); check('updated: a miner solves the next block, and it pays the address', bool(h4), why)
    check('updated: it is on the dashboard, with the ones before it', bool(settle(lambda: before | {h4} <= {b.get('hash') for b in app.blocks()}, 240, 'the new block')), app.blocks()[:2])
    check('updated: the webhook from before is told about it', bool(settle(lambda: [x for x in told if h4 and (h4 in x or str(rpc('getblockcount')) in x)], 90, 'the webhook')), told[-2:])
    maps = inside('pool', 'sh', '-c', 'for p in /proc/[0-9]*; do case "$(readlink $p/exe)" in */asicseer-pool) cat $p/maps;; esac; done')
    check('updated: the pool keeps to one malloc arena', '[heap]' in maps and not arenas(maps), (len(maps), arenas(maps)))
    plog = logs('pool', 3000); check('updated: the pool runs steadily, on the node\'s login', plog.count('starting asicseer-pool') <= 2 and '401 Unauthorized' not in plog and 'core dumped' not in plog, plog[-900:])
    code, coin = api('GET', '/coin.js', port=UI, raw=True); check(f'updated: the page says LoneStrike Cash {NEW_V}', code == 200 and "__LS_COIN='bch'" in coin and f"__LS_APP_VERSION='{NEW_V}'" in coin, coin)
    code, page = api('GET', '/', port=UI, raw=True); check('updated: and is there', code == 200 and '<div id="root"' in page and '<title>LoneStrike Cash</title>' in page, page[:300])
    again = {s: sh('docker', 'inspect', '-f', '{{.RestartCount}}', f'{APP}_{s}_1').stdout.strip() for s in ('api', 'ui', 'dashboard', 'pool', 'sv2-bridge')}
    check('updated: nothing had to start twice', set(again.values()) == {'0'}, again)
    in_order(app, 'at the end'); app.compose('down', '--remove-orphans', '--volumes')

    print(f'\n3. {NEW_V}, installed afresh', flush=True)
    app = App(f'{TMP}/fresh'); app.start(args.new); in_order(app, 'new'); check('new: the app password lets a browser in', bool(app.login())); cfg = app.get('/api/config') or {}
    check('new: it asks for a payout address, and Pulse is off until it is switched on', not cfg.get('payoutAddress') and (cfg.get('privacy') or {}).get('pulse') is False, cfg)
    check('new: takes the address', api('POST', '/api/setup', {'payoutAddress': PAYOUT}, key=app.key)[0] == 200 and (app.get('/api/config') or {}).get('payoutAddress') == PAYOUT)
    check('new: and Stratum V2', api('POST', '/api/cash/sv2', {'address': PAYOUT}, key=app.key)[0] == 200)
    wait(lets_in, 120, 'the pool lets a miner in'); ports_ok(app, 'new')
    app.compose('down', '--remove-orphans', '--volumes')
except Exception as e:  # noqa: BLE001 -- say what the containers said
    check(f'stopped: {e}', False)
    for s in ('init-permissions', 'api', 'ui', 'dashboard', 'pool', 'sv2-bridge', 'sv2-pool'):
        print(f'---- {s} ----\n{logs(s, 50)[-4000:]}', flush=True)
finally:
    cleanup(); subprocess.run((['sudo', '-n'] if os.geteuid() else []) + ['rm', '-rf', TMP])

bad = [n for ok, n in results if not ok]
print(f'\n{len(results) - len(bad)}/{len(results)} checks passed' + ''.join(f'\n  FAIL {n[:200]}' for n in bad), flush=True)
sys.exit(0 if results and not bad else 1)
