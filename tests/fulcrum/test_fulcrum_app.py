#!/usr/bin/env python3
"""Fulcrum (BCH) as users get it: its compose file, run the way umbrelOS runs it, on a real Bitcoin Cash Node (regtest).

  1. The released app (--old-compose) makes its index.
  2. This app starts on that data, as an update does. The index is done, so its database gets 256 MB (1.3.10); it goes on
     where it was, follows new blocks, and answers a wallet, over plain TCP and TLS.
  3. A fresh install: 1 GB for the first index, and 256 MB from the next start on. Stopped half way (Fulcrum then has a
     thousandth block as its last), it keeps the 1 GB.
  4. Its page: the height reached, and the node's.

  test_fulcrum_app.py --old-compose FILE        needs docker; Python 3 stdlib only

The App Store's package, on its Bitcoin Cash Node (DIR: the apps' folders in umbrel-apps):
  test_fulcrum_app.py --old-compose FILE --package DIR/fulcrum-bch --node-package DIR/bitcoin-cash-node
"""
import argparse, base64, json, os, re, shutil, socket, ssl, subprocess, sys, tempfile, time, urllib.request

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(REPO, 'tests', 'cash-app'))
import umbrel_env  # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--old-compose', required=True, help="the released app's docker-compose.yml")
ap.add_argument('--package', default=os.path.join(REPO, 'sslabs-fulcrum'), help="the app's folder")
ap.add_argument('--node-package', default=os.path.join(REPO, 'sslabs-bitcoin-cash-node'), help="its node's folder")
args = ap.parse_args()
APP, NODE_APP = (os.path.basename(os.path.abspath(d)) for d in (args.package, args.node_package))
NODE, NET = f'{NODE_APP}_bitcoind_1', 'fulcrum-app-e2e'
NEW = os.path.join(args.package, 'docker-compose.yml')
ENV = umbrel_env.sourced(os.path.join(args.node_package, 'exports.sh'), os.path.join(args.package, 'exports.sh'))
N = 'APP_' + NODE_APP.upper().replace('-', '_') + '_'
AUTH, NODE_IP = (ENV[N + 'RPC_USER'], ENV[N + 'RPC_PASS']), ENV.get(N + 'NODE_IP', '')
RPC, PAGE = 18352, 23331
results = []


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond or detail == '' else f'  -- {str(detail)[:900]}'), flush=True)


def sh(*cmd, check=True, timeout=600, env=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if check and r.returncode:
        raise RuntimeError(f'{" ".join(cmd)} -> {r.returncode}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}')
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
    raise RuntimeError(f'not within {secs} s: {what} ({last})\n' + logs('fulcrum', 40))


def logs(service, n=400):
    r = sh('docker', 'logs', '--tail', str(n), f'{APP}_{service}_1', check=False)
    return r.stdout + r.stderr


def rpc(method, *params):
    q = urllib.request.Request(f'http://127.0.0.1:{RPC}/', data=json.dumps({'id': 1, 'method': method, 'params': params}).encode(),
                               headers={'Authorization': 'Basic ' + base64.b64encode(':'.join(AUTH).encode()).decode()})
    with urllib.request.urlopen(q, timeout=120) as r:
        return json.loads(r.read())['result']


def compose(file, data, *a, check=True):
    e = {**os.environ, **ENV, 'APP_DATA_DIR': data, 'APP_PASSWORD': 'x' * 32, 'DEVICE_DOMAIN_NAME': 'umbrel.local'}
    return sh('docker', 'compose', '--compatibility', '-p', APP, '-f', file, '-f', OVER, *a, env=e, check=check, timeout=900)


def wallet(*calls, tls=False):
    """what a wallet says and hears: the answers, in order"""
    s = socket.create_connection(('127.0.0.1', 50022 if tls else 50021), timeout=20)
    if tls:
        c = ssl.create_default_context(); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE; s = c.wrap_socket(s)
    with s, s.makefile('rwb') as f:
        out = []
        for i, (m, p) in enumerate(calls):
            f.write((json.dumps({'jsonrpc': '2.0', 'id': i, 'method': m, 'params': p}) + '\n').encode()); f.flush()
            while True:
                a = json.loads(f.readline())
                if a.get('id') == i:
                    out.append(a.get('result', a)); break
        return out


conf = lambda data: float(re.search(r'^db_mem\s*=\s*(\S+)$', open(f'{data}/data/fulcrum/fulcrum.conf').read(), re.M).group(1))
reached = lambda data: open(f'{data}/data/fulcrum/progress.txt').read().strip()
synced = lambda h: wait(lambda: re.search(rf'Block height {h}, up-to-date', logs('fulcrum')), 300, f'Fulcrum at block {h}')


def down(file, data):
    compose(file, data, 'down', '--timeout', '60', '--remove-orphans')


def fresh(name):
    d = f'{TMP}/{name}'; os.makedirs(f'{d}/data/fulcrum'); os.chmod(f'{d}/data/fulcrum', 0o777); return d


def clean():
    for c in sh('docker', 'ps', '-aq', '--filter', f'label=com.docker.compose.project={APP}').stdout.split():
        sh('docker', 'rm', '-f', c, check=False)
    sh('docker', 'rm', '-f', NODE, check=False); sh('docker', 'network', 'rm', NET, check=False)


clean(); TMP = tempfile.mkdtemp(prefix='fulcrum-app-'); os.chmod(TMP, 0o755); OVER = f'{TMP}/override.yml'
open(OVER, 'w').write(f'''services:
  app_proxy:
    image: busybox:1.36
    command: ["sleep", "infinity"]
  web:
    ports:
      - "127.0.0.1:{PAGE}:80"
networks:
  default:
    external: true
    name: {NET}
''')
try:
    sh('docker', 'network', 'create', '--subnet', '10.21.0.0/16', NET); os.makedirs(f'{TMP}/node'); os.chmod(f'{TMP}/node', 0o777)
    image = re.search(r'image:\s*(ghcr\.io/danhaus93-ops/bitcoin-cash-node:\S+)', open(f'{args.node_package}/docker-compose.yml').read()).group(1)
    fixed = ['--ip', NODE_IP] if re.fullmatch(r'[\d.]+', NODE_IP) else []          # the App Store's node has an address of its own
    sh('docker', 'run', '-d', '--name', NODE, '--network', NET, *fixed, '--user', '1000:1000', '-p', f'127.0.0.1:{RPC}:8332', '-v', f'{TMP}/node:/data', '--entrypoint', 'bitcoind', image,
       '-regtest', '-datadir=/data', '-server', '-txindex=1', '-rpcbind=0.0.0.0', '-rpcallowip=0.0.0.0/0', '-rpcport=8332', f'-rpcuser={AUTH[0]}', f'-rpcpassword={AUTH[1]}',
       '-allowunconnectedmining=1', '-checkblockindex=0', '-fallbackfee=0.00001')
    wait(lambda: rpc('getblockcount') is not None, 200, 'the node')
    addr = rpc('getnewaddress')
    for _ in range(11):
        rpc('generatetoaddress', 200, addr)
    rpc('generatetoaddress', 7, addr); tip = rpc('getblockcount'); print(f'a chain of {tip} blocks', flush=True)

    print(f'the released app ({args.old_compose}) makes its index', flush=True)
    old = fresh('old'); compose(args.old_compose, old, 'up', '-d'); synced(tip)
    check('its last block is written down', wait(lambda: reached(old), 30, 'progress.txt') == str(tip), reached(old)); down(args.old_compose, old)

    print('this app, updated from it', flush=True)
    compose(NEW, old, 'up', '-d'); synced(tip); out = logs('fulcrum')
    check('the index is done: 256 MB for the database', conf(old) == 256 and 'DB memory: 256.00 MiB' in out, (conf(old), [l for l in out.splitlines() if 'DB memory' in l]))
    check('says so in its log', f'last block {tip}: 256 MB for the database' in logs('init'), logs('init'))
    check('it goes on where it was, and does not start over', 'Processed height: 1000' not in out, out[-1500:])
    v, head = wallet(('server.version', ['e2e', '1.4.3']), ('blockchain.headers.subscribe', []))
    check('a wallet connects and gets the newest block', v[0].startswith('Fulcrum 2.') and head['height'] == tip, (v, head))
    bal = wallet(('server.version', ['e2e', '1.4.3']), ('blockchain.address.get_balance', [addr]), tls=True)[1]
    check('over TLS too, with what an address holds', bal.get('confirmed', 0) + bal.get('unconfirmed', 0) > 0, bal)
    pay = rpc('sendtoaddress', rpc('getnewaddress'), 1.5); rpc('generatetoaddress', 1, addr); tip += 1
    wait(lambda: wallet(('server.version', ['e2e', '1.4.3']), ('blockchain.headers.subscribe', []))[1]['height'] == tip, 60, 'the new block')
    tx = wallet(('server.version', ['e2e', '1.4.3']), ('blockchain.transaction.get_height', [pay]))[1]
    check('it follows new blocks, and finds a payment in one', tx == tip, (tx, tip))
    page = lambda p: urllib.request.urlopen(f'http://127.0.0.1:{PAGE}{p}', timeout=20).read().decode()
    check('its page has the height reached, and the node\'s', wait(lambda: page('/progress').strip() == str(tip), 60, 'the page') and json.loads(page('/tip'))['result'] == tip)
    down(NEW, old)

    print('a fresh install', flush=True)
    new = fresh('new'); compose(NEW, new, 'up', '-d'); synced(tip)
    check('1 GB for the first index', conf(new) == 1024 and 'DB memory: 1024.00 MiB' in logs('fulcrum'), conf(new)); down(NEW, new)
    subprocess.run(['sudo', 'sh', '-c', f'printf 2000 > {new}/data/fulcrum/progress.txt'], check=True)
    compose(NEW, new, 'up', '-d'); wait(lambda: 'DB memory' in logs('fulcrum'), 60, 'Fulcrum')
    check('stopped half way, it keeps the 1 GB', conf(new) == 1024 and 'last block 2000: 1024 MB' in logs('init'), logs('init')); synced(tip); wait(lambda: reached(new) == str(tip), 30, 'progress.txt'); down(NEW, new)
    compose(NEW, new, 'up', '-d'); synced(tip)
    check('and 256 MB from the next start on', conf(new) == 256 and 'DB memory: 256.00 MiB' in logs('fulcrum'), conf(new)); down(NEW, new)
finally:
    clean(); subprocess.run(['sudo', 'rm', '-rf', TMP]); shutil.rmtree(TMP, ignore_errors=True)
print(f'\n{results.count(True)}/{len(results)} passed'); sys.exit(0 if results and all(results) else 1)
