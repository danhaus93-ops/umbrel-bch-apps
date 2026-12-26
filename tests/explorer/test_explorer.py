#!/usr/bin/env python3
"""BCH Explorer with a real node and a real Fulcrum, on a chain of its own (regtest).

  1. The version users have (--old-backend, the image the store app pins) indexes the
     chain into the app's MariaDB, as the app does: the last 11,000 of 141,700 blocks (the
     explorer doesn't look again who mined a block before 130,635, so a short chain won't
     do), with mining pools' names in the coinbase, payments, an OP_RETURN and a CashToken.
  2. The new version (--backend) starts on that same database and cache, as an update
     does. Its database changes go through, every block and every number stays, and the
     new list of mining pools is taken over: every block has the pool that list says.
     With --old-takes-list the old version reads that list first, as it does within a week
     of its being on master, and has to get along with it as well.
  3. It goes on from there: new blocks, a transaction in the mempool, an address looked
     up through Fulcrum, the pools' ranking.
  4. Its pages (--frontend) in Chrome, on a phone and on a computer, and with --webkit in
     Safari's engine, on an iPhone: they show that chain, in the LoneStrike look, without
     an error, and ask nothing of other servers on their own.
     --shots DIR keeps pictures, of the old version's pages too (--old-frontend).

The same checks run without an old version (a fresh install).
"""
import argparse, base64, hashlib, json, os, re, shutil, struct, subprocess, sys, tempfile, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ap = argparse.ArgumentParser()
ap.add_argument('--backend', required=True); ap.add_argument('--frontend', required=True)
ap.add_argument('--old-backend', default=''); ap.add_argument('--old-frontend', default='')
ap.add_argument('--db', default=''); ap.add_argument('--old-db', default='')
ap.add_argument('--no-pages', action='store_true', help='without a browser')
ap.add_argument('--webkit', action='store_true', help="the pages in Safari's engine too, as an iPhone (Playwright's WebKit)")
ap.add_argument('--old-takes-list', action='store_true', help='the old version reads the new list of pools first, as it does within a week')
ap.add_argument('--shots', default=''); ap.add_argument('--chrome', default='/usr/bin/google-chrome')
A = ap.parse_args()


def pinned(app, name):
    return re.search(r'image:\s*(\S*' + re.escape(name) + r':\S+@sha256:[0-9a-f]{64})', open(f'{ROOT}/{app}/docker-compose.yml').read()).group(1)


DB_IMAGE = A.db or pinned('sslabs-bch-explorer', 'mariadb')
NODE, FULCRUM = pinned('sslabs-bitcoin-cash-node', 'bitcoin-cash-node'), pinned('sslabs-fulcrum', 'cculianu/fulcrum')
TAG = f'exp{os.getpid()}'; NET = f'{TAG}-net'; W = tempfile.mkdtemp(prefix='explorer-'); os.chmod(W, 0o777)
results = []


def check(name, ok, detail=''):
    results.append(bool(ok)); print(('  ok   ' if ok else '  FAIL ') + name + ('' if ok or detail == '' else f'  [{str(detail)[:700]}]'), flush=True); return bool(ok)


def d(*a, ok=True, **k):
    r = subprocess.run(['docker', *a], capture_output=True, text=True, **k)
    if ok and r.returncode: raise RuntimeError(f"docker {' '.join(a)[:300]}: {r.stderr[-900:]}")
    return r.stdout.strip()


def logs(name, n=60): r = subprocess.run(['docker', 'logs', '--tail', str(n), f'{TAG}-{name}'], capture_output=True, text=True); return r.stdout + r.stderr
def nodelog(): return d('exec', f'{TAG}-node', 'sh', '-c', 'tail -n 15 /data/regtest/debug.log', ok=False)
def start(name, image, *cmd, opts=()): d('run', '-d', '--name', f'{TAG}-{name}', '--network', NET, *opts, image, *cmd)
def stop(name): d('stop', '-t', '60', f'{TAG}-{name}', ok=False); d('rm', '-f', f'{TAG}-{name}', ok=False)


def until(what, f, secs, every=1.0):
    end, last = time.time() + secs, None
    while time.time() < end:
        try:
            last = f()
            if last: return last
        except Exception as e:                                     # noqa: BLE001 -- not there yet
            last = e
        time.sleep(every)
    raise SystemExit(f'FAIL {what}: not within {secs} s [{last}]\n--- backend\n{logs("api")}\n--- node\n{nodelog()}\n--- fulcrum\n{logs("fulcrum", 15)}\n--- database\n{logs("db", 15)}')


# ---- the node ------------------------------------------------------------------
def rpc(method, *params):
    r = urllib.request.Request('http://127.0.0.1:28443', json.dumps({'id': 1, 'method': method, 'params': list(params)}).encode(), {'Content-Type': 'application/json'})
    r.add_header('Authorization', 'Basic ' + base64.b64encode(b'explorer:test').decode())
    try:
        with urllib.request.urlopen(r, timeout=600) as a: return json.load(a)['result']
    except urllib.error.HTTPError as e: raise RuntimeError(f'{method}: {e.read().decode()[:300]}')


sha = lambda b: hashlib.sha256(hashlib.sha256(b).digest()).digest()
vint = lambda n: bytes([n]) if n < 253 else b'\xfd' + struct.pack('<H', n)


TAGS = {}                                                        # who mined which block: what its coinbase says


def coinbase(h, name, value, script):
    num = h.to_bytes((h.bit_length() + 8) // 8, 'little'); tag = name.encode(); TAGS[h] = name; sig = bytes([len(num)]) + num + bytes([len(tag)]) + tag + b'\x10' + os.urandom(16)
    return struct.pack('<i', 2) + b'\x01' + b'\x00' * 32 + b'\xff' * 4 + vint(len(sig)) + sig + b'\xff' * 4 + b'\x01' + struct.pack('<q', value) + vint(len(script)) + script + b'\x00' * 4


def history(path, blocks, who, script):
    """The chain up to `blocks`, as a file the node reads at its start: ten minutes a block, up to a day ago. Its first
    coins go to `script`. Every block after #120 carries a payment, passed on from one to the next: regtest's reward
    has halved to nothing by #9600, and the explorer names no pool for a coinbase that pays nothing, so it needs the fee."""
    prev, t, out = bytes.fromhex('0f9188f13cb7b2c71f2a335e3a4fc328bf5beb436012afca590b1a11466e2206')[::-1], int(time.time()) - 86400 - blocks * 600, open(path, 'wb')
    coin, left = None, 50 * 10 ** 8                                # anyone may spend it (OP_1): no signatures to make
    for h in range(1, blocks + 1):
        fee, more = 400 + (h * 7919) % 1500 if h > 120 else 0, b''
        if fee:
            left -= fee; more = struct.pack('<i', 2) + b'\x01' + coin + b'\x00' * 4 + b'\x00' + b'\xff' * 4 + b'\x02' + struct.pack('<q', left) + b'\x01\x51' + b'\x00' * 8 + b'\x2a\x6a\x28' + os.urandom(40) + b'\x00' * 4; coin = sha(more)
        pays = b'\x51' if h == 1 else script if h <= 120 else b'\x76\xa9\x14' + hashlib.sha256(who(h).encode()).digest()[:20] + b'\x88\xac'
        cb = coinbase(h, who(h), (50 * 10 ** 8 >> min(h // 150, 63)) + fee, pays); coin = coin or sha(cb)
        head = struct.pack('<i', 0x20000000) + prev + (sha(sha(cb) + coin) if fee else sha(cb)) + struct.pack('<II', t + h * 600 + (h * 7919) % 500, 0x207fffff); n = 0
        while True:
            x = sha(head + struct.pack('<I', n))
            if x[31] < 0x7f: break                                  # regtest: every other one will do
            n += 1
        block = head + struct.pack('<I', n) + (b'\x02' if fee else b'\x01') + cb + more; out.write(bytes.fromhex('fabfb5da') + struct.pack('<I', len(block)) + block); prev = x
    out.close()


def owner(tag, pools):
    """Whose block it is, by a list of pools: the first one with a match, as the explorer takes them."""
    return next((p['name'] for p in pools if any(re.search(t, tag, re.I) for t in p['tags'])), 'Unknown')


def mine(name, script):
    """One block with `name` in its coinbase, as a pool writes it there."""
    t = rpc('getblocktemplate', {}); cb = coinbase(t['height'], name, t['coinbasevalue'], script)
    row = [sha(cb)] + [bytes.fromhex(x['txid'])[::-1] for x in t['transactions']]
    while len(row) > 1: row = [sha(row[i] + row[min(i + 1, len(row) - 1)]) for i in range(0, len(row), 2)]
    bits = bytes.fromhex(t['bits'])[::-1]; want = int(t['target'], 16)
    for nonce in range(1 << 24):
        head = struct.pack('<i', t['version']) + bytes.fromhex(t['previousblockhash'])[::-1] + row[0] + struct.pack('<I', t['curtime']) + bits + struct.pack('<I', nonce)
        if int.from_bytes(sha(head), 'little') <= want: break
    no = rpc('submitblock', (head + vint(1 + len(t['transactions'])) + cb + b''.join(bytes.fromhex(x['data']) for x in t['transactions'])).hex())
    if no: raise RuntimeError(f'submitblock: {no}')
    return sha(head)[::-1].hex()


# ---- the explorer ----------------------------------------------------------------
POOLS = """
  const http = require('http'), fs = require('fs'), c = require('crypto');
  http.createServer((q, r) => { const b = fs.readFileSync('/srv/pools-v2.json'); r.setHeader('content-type', 'application/json');
    if (q.url.startsWith('/tree')) r.end(JSON.stringify({ tree: [{ path: 'pools-v2.json', sha: c.createHash('sha1').update('blob ' + b.length + '\\0').update(b).digest('hex') }] }));
    else if (q.url.startsWith('/pools-v2.json')) r.end(b); else { r.statusCode = 404; r.end('{}'); } }).listen(8080);"""


def backend(image):
    start('api', image, './wait-for-it.sh', f'{TAG}-db:3306', '--timeout=180', '--strict', '--', './start.sh', opts=(
        '--user', '1000:1000', '-p', '127.0.0.1:28999:8999', '-v', f'{W}/cache:/backend/cache',
        '-e', 'EXPLORER_BACKEND=electrum', '-e', 'EXPLORER_NETWORK=mainnet', '-e', 'EXPLORER_OFFICIAL=false', '-e', 'EXPLORER_POOLS_SOURCE=github',
        '-e', f'EXPLORER_POOLS_JSON_URL=http://{TAG}-pools:8080/pools-v2.json', '-e', f'EXPLORER_POOLS_JSON_TREE_URL=http://{TAG}-pools:8080/tree',
        '-e', 'EXPLORER_INDEXING_BLOCKS_AMOUNT=11000', '-e', 'EXPLORER_USE_SECOND_NODE_FOR_MINFEE=false',
        '-e', f'CORE_RPC_HOST={TAG}-node', '-e', 'CORE_RPC_PORT=18443', '-e', 'CORE_RPC_USERNAME=explorer', '-e', 'CORE_RPC_PASSWORD=test',
        '-e', f'ELECTRUM_HOST={TAG}-fulcrum', '-e', 'ELECTRUM_PORT=50021', '-e', 'ELECTRUM_TLS_ENABLED=false',
        '-e', 'DATABASE_ENABLED=true', '-e', f'DATABASE_HOST={TAG}-db', '-e', 'DATABASE_DATABASE=explorer', '-e', 'DATABASE_USERNAME=explorer', '-e', 'DATABASE_PASSWORD=test',
        '-e', 'STATISTICS_ENABLED=true'))


def api(path):
    with urllib.request.urlopen(f'http://127.0.0.1:28999/api/v1{path}', timeout=20) as a: t = a.read().decode()
    try: return json.loads(t)
    except ValueError: return t


def sql(q):
    out = d('exec', f'{TAG}-db', 'mariadb', '-uexplorer', '-ptest', '-N', '-B', 'explorer', '-e', q); return [r.split('\t') for r in out.split('\n')] if out else []


def pools_list(text):
    open(f'{W}/pools/pools-v2.json', 'w').write(text)


BLOCKS = 'SELECT height, hash, tx_count, size, fees, reward, HEX(coinbase_raw) FROM blocks WHERE stale = 0 ORDER BY height'
OWNERS = 'SELECT b.height, p.name FROM blocks b JOIN pools p ON p.id = b.pool_id WHERE b.stale = 0 ORDER BY b.height'


def owned(pools):
    """Every indexed block's pool, against what the list says: (blocks that differ, how many each pool has)."""
    rows = [(int(h), n) for h, n in sql(OWNERS)]; count = {}
    for _, n in rows: count[n] = count.get(n, 0) + 1
    return [(h, TAGS[h], n) for h, n in rows if owner(TAGS[h], pools) != n], dict(sorted(count.items(), key=lambda x: -x[1]))


def indexed(height, secs):                                         # the last 11,000, as the app is set
    until(f'the blocks up to {height} are indexed', lambda: sql('SELECT COUNT(*) >= 11000, MAX(height) FROM blocks WHERE stale = 0') == [['1', str(height)]], secs, 3)


def pages(frontend, label, look, block, txs, addr, pool):
    """The front end's pages, in Chrome: pictures, and what goes wrong on them."""
    if A.no_pages: return
    from playwright.sync_api import sync_playwright
    start('web', frontend, './wait-for', f'{TAG}-db:3306', '--timeout=720', '--', 'nginx', '-g', 'daemon off;', opts=('--user', '1000:1000', '-p', '127.0.0.1:28080:8080', '-e', 'FRONTEND_HTTP_PORT=8080', '-e', f'BACKEND_MAINNET_HTTP_HOST={TAG}-api', '-e', 'BACKEND_MAINNET_HTTP_PORT=8999', '-e', 'MAINNET_ENABLED=true'))
    base = 'http://127.0.0.1:28080'
    until('the front end answers', lambda: urllib.request.urlopen(base, timeout=5).status == 200, 60)
    with sync_playwright() as p:
        for (w, h, dev) in ((390, 844, 'phone'), (1440, 900, 'computer')) + (((390, 664, 'iphone'),) if A.webkit else ()):
            if dev == 'iphone': b = p.webkit.launch(); ctx = b.new_context(**p.devices['iPhone 13'])
            else: b = p.chromium.launch(executable_path=A.chrome, args=['--no-sandbox']); ctx = b.new_context(viewport={'width': w, 'height': h}, device_scale_factor=1.5 if w < 500 else 1)
            away = {}
            for name, path, says in (('dashboard', '/', str(tip())), ('blocks', '/blocks', str(tip())), ('block', f'/block/{block}', block[-6:]), ('tx', f'/tx/{txs["pay"]}', txs['pay'][:6]), ('token', f'/tx/{txs["token"]}', txs['token'][:6]),
                                     ('mining', '/mining', 'LoneStrike Cash'), ('pool', f'/mining/pool/{pool}', 'LoneStrike Cash'), ('about', '/about', 'AGPL'), ('address', f'/address/{addr.split(":")[1]}', 'BCH')):
                pg = ctx.new_page(); errs, bad = [], []
                pg.on('pageerror', lambda e: errs.append(str(e)[:300])); pg.on('response', lambda r: bad.append(f'{r.status} {r.url}') if r.status >= 500 else None)
                pg.on('request', lambda r, name=name: away.setdefault(name, set()).add(re.sub(r'^(\w+://[^/]+).*', r'\1', r.url)) if not r.url.startswith((base, base.replace('http', 'ws'), 'data:', 'blob:')) else None)
                pg.goto(base + path, wait_until='load')
                try:
                    if says: pg.wait_for_function('(s) => document.body.innerText.includes(s)', arg=says, timeout=25000)
                    shown = True
                except Exception:                                  # noqa: BLE001
                    shown = False
                pg.wait_for_timeout(1500)
                if A.shots: os.makedirs(A.shots, exist_ok=True); pg.screenshot(path=f'{A.shots}/{label}-{name}-{dev}.png', full_page=name in ('tx', 'token', 'block', 'about') and w < 500)
                if look:
                    check(f'{dev}: the {name} page shows it', shown, pg.evaluate('document.body.innerText.slice(0, 300)'))
                    check(f'{dev}: the {name} page has no error', not errs and not bad, (errs[:3], bad[:3]))
                    if name in ('dashboard', 'address'):           # the address page used to stay dark blue when it was the first one opened
                        bg = pg.evaluate("[getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(), getComputedStyle(document.body).backgroundColor, [...document.styleSheets].map((s) => s.href).filter((x) => /sslabs/.test(x || '')).length]")
                        check(f'{dev}: the {name} page is in the LoneStrike look', bg[0] == '#06110c' and bg[2] == 1, bg)
                    wide = pg.evaluate('document.documentElement.scrollWidth - innerWidth')
                    if w < 500 and name in ('dashboard', 'mining', 'about'): check(f'{dev}: the {name} page fits the screen', wide <= 1, wide)
                pg.close()
            # a token's name and icon come from public registries (the app's description says so); nothing else does
            print(f'  ({label}, {dev}: asked elsewhere: { {k: sorted(v) for k, v in away.items()} })')
            if look: check(f'{dev}: nothing asked of other servers, except for a token\'s name', not set(away) - {'token'}, {k: sorted(v) for k, v in away.items()})
            ctx.close(); b.close()
    stop('web')


tip = lambda: rpc('getblockcount')
memory = lambda: ', '.join(f"{n} {d('stats', '--no-stream', '--format', '{{.MemUsage}}', f'{TAG}-{n}', ok=False).split(' /')[0]}" for n in ('api', 'db'))
try:
    d('network', 'create', NET)
    for x in ('cache', 'pools'): os.makedirs(f'{W}/{x}'); os.chmod(f'{W}/{x}', 0o777)
    print('node      ', NODE); print('fulcrum   ', FULCRUM); print('database  ', DB_IMAGE, f'(before: {A.old_db})' if A.old_db else ''); print('backend   ', A.backend, f'(before: {A.old_backend})' if A.old_backend else '')
    t0 = time.time(); HIGH = 141700; KEY = bytes.fromhex('76a914751e76e8199196d454941c45d1b3a323f1433bd688ac')      # what the private key 1 can spend
    # a day's miners, about as they are: most blocks by the large pools, some by ones the old list does not know
    big = ['/ViaBTC/Mined by test/', 'Mined by AntPool1234', '/F2Pool/', 'Mining-Dutch', '/just a miner/', '/ViaBTC/Mined by test/']
    who = lambda h: '/LoneStrike Cash/' if h % 400 == 7 else 'SoloFury BCH' if h % 500 == 9 else '/DwarfMiner/' if h % 900 == 11 else '/Fully_Electric/' if h % 1100 == 13 else big[(h * 2654435761 >> 7) % len(big)]
    os.makedirs(f'{W}/node'); os.chmod(f'{W}/node', 0o777); history(f'{W}/node/history.dat', HIGH, who, KEY); os.chmod(f'{W}/node/history.dat', 0o644); print(f'  {HIGH} blocks written in {time.time() - t0:.0f} s', flush=True)
    # checkblockindex: on regtest the node goes through its whole index after every block, which takes hours for this many
    start('node', NODE, '-regtest', '-datadir=/data', '-printtoconsole=0', '-server', '-txindex=1', '-rpcbind=0.0.0.0', '-rpcallowip=0.0.0.0/0', '-rpcuser=explorer', '-rpcpassword=test', '-fallbackfee=0.00001', '-listen=0', '-allowunconnectedmining=1', '-checkblockindex=0', '-loadblock=/in/history.dat', opts=('-p', '127.0.0.1:28443:18443', '-v', f'{W}/node:/in:ro'))
    until('the node has read them', lambda: rpc('getblockcount') == HIGH, 600, 2); print(f'  read by the node after {time.time() - t0:.0f} s', flush=True)
    rpc('importprivkey', 'cMahea7zqjxrtgAbB7LSGbcQUr1uX1ojuat9jZodMN87JcbXMTcA', 'miner', True); print(f'  {rpc("getbalance")} BCH to pay with, after {time.time() - t0:.0f} s', flush=True)
    addr = rpc('getnewaddress'); script = bytes.fromhex(rpc('validateaddress', addr)['scriptPubKey'])
    names = ['/LoneStrike Cash/'] * 5 + ['SoloFury BCH'] * 3 + ['/DwarfMiner/'] * 2 + big
    txs = {'pay': rpc('sendtoaddress', addr, 12.5)}
    lone = [mine(names[0], script)]
    # a CashToken: a coin whose first output is spent gives the category its name
    coin = next(u for u in rpc('listunspent', 1) if u['vout'] == 0 and u['spendable'] and u['amount'] > 1); to = rpc('getnewaddress')
    raw = rpc('createrawtransaction', [{'txid': coin['txid'], 'vout': 0}], [{to: {'amount': 0.001, 'tokenData': {'category': coin['txid'], 'amount': '210000'}}}, {addr: round(coin['amount'] - 0.002, 8)}, {'data': b'LoneStrike says hello'.hex()}])
    txs['token'] = rpc('sendrawtransaction', rpc('signrawtransactionwithwallet', raw)['hex'])
    for n in names[1:]:
        h = mine(n, script)
        if n == names[0]: lone.append(h)
        for _ in range(3): rpc('sendtoaddress', rpc('getnewaddress'), 0.05)
    mine('/just a miner/', script); print(f'  a chain of {tip() + 1} blocks, after {time.time() - t0:.0f} s', flush=True)

    open(f'{W}/fulcrum.conf', 'w').write(f'datadir = /tmp/f\nbitcoind = {TAG}-node:18443\nrpcuser = explorer\nrpcpassword = test\ntcp = 0.0.0.0:50021\npeering = false\nannounce = false\n')
    start('fulcrum', FULCRUM, 'sh', '-c', 'mkdir -p /tmp/f && exec Fulcrum /conf/fulcrum.conf', opts=('-v', f'{W}/fulcrum.conf:/conf/fulcrum.conf:ro'))
    until('Fulcrum is up to date', lambda: re.search(rf'height {tip()}, up-to-date', logs('fulcrum', 400)), 300)
    # its files belong to user 1000 and it runs as that, as in both apps: it upgrades itself without being root
    data = f'{TAG}-mysql'; d('volume', 'create', data); d('run', '--rm', '-u', '0', '-v', f'{data}:/d', '--entrypoint', 'chown', A.old_db or DB_IMAGE, '1000:1000', '/d')
    database = lambda image: (start('db', image, opts=('--user', '1000:1000', '-v', f'{data}:/var/lib/mysql:nocopy', '-e', 'MYSQL_DATABASE=explorer', '-e', 'MYSQL_USER=explorer', '-e', 'MYSQL_PASSWORD=test', '-e', 'MYSQL_ROOT_PASSWORD=testroot', '-e', 'MARIADB_AUTO_UPGRADE=1')), until('the database answers', lambda: sql('SELECT 1') == [['1']], 180))
    database(A.old_db or DB_IMAGE)
    start('pools', A.backend, '-e', POOLS, opts=('--user', '1000:1000', '-v', f'{W}/pools:/srv:ro', '--entrypoint', 'node'))
    new_list = open(f'{ROOT}/pools-v2.json').read(); known = {p['id']: p for p in json.loads(new_list)}
    newcomer = next(['SoloFury', str(i)] for i, p in known.items() if p['name'] == 'SoloFury')      # one the old list does not have

    before = None
    if A.old_backend:
        print('the version users have:')
        # the list as it is on GitHub now, which this version has read
        r = subprocess.run(['git', '-C', ROOT, 'show', 'origin/master:pools-v2.json'], capture_output=True, text=True); pools_list(r.stdout or new_list)
        backend(A.old_backend); until('the old backend serves its API', lambda: api('/backend-info')['version'], 180)
        indexed(tip(), 1200); time.sleep(8)
        before = sql(BLOCKS); check('it indexed the last 11,000 blocks', len(before) >= 11000 and before[-1][0] == str(tip()), (len(before), before[-1][:2])); print(f'   after {time.time() - t0:.0f} s', flush=True)
        wrong, count = owned(json.loads(r.stdout or new_list)); print('  ', count); check('every block has the pool the old list says', not wrong and count['LoneStrike Cash'] > 25, wrong[:5])
        was = int(sql("SELECT number FROM state WHERE name = 'schema_version'")[0][0]); print('   database version', was)
        if A.old_takes_list:
            stop('api'); pools_list(new_list); backend(A.old_backend); until('the old version takes the new list', lambda: newcomer in sql('SELECT name, unique_id FROM pools'), 240, 2); time.sleep(15)
            wrong, count = owned(json.loads(new_list)); print('  ', count); check('it takes the new list too: every block has the pool that one says', not wrong and count['SoloFury'] > 20 and count['LoneStrike Cash'] > 25, wrong[:5])
            indexed(tip(), 240); before = sql(BLOCKS)
        if A.old_frontend: pages(A.old_frontend, 'before', False, lone[1], txs, addr, 'lonestrikecash')
        print('   memory:', memory()); t = time.time(); stop('api'); print(f'   stopped after {time.time() - t:.0f} s')
        if A.old_db and A.old_db != DB_IMAGE: stop('db'); database(DB_IMAGE); check('the newer database opens the old one\'s data', len(sql(BLOCKS)) == len(before))

    print('the new version' + (', on the same data:' if A.old_backend else ':'))
    pools_list(new_list); t0 = time.time(); backend(A.backend)
    v = until('the new backend serves its API', lambda: api('/backend-info')['version'], 300); print(f'   version {v}, after {time.time() - t0:.0f} s')
    check('it says which version it is', v == json.load(open(f'{ROOT}/bch-explorer/backend/package.json'))['version'], v)
    indexed(tip(), 1200)
    want = int(re.search(r'currentVersion = (\d+)', open(f'{ROOT}/bch-explorer/backend/src/api/database-migration.ts').read()).group(1))
    until("the database's own version", lambda: int(sql("SELECT number FROM state WHERE name = 'schema_version'")[0][0]) == want, 120); check(f'its database is at version {want}', True)
    until('the new list of pools is in', lambda: newcomer in sql('SELECT name, unique_id FROM pools'), 120, 2); time.sleep(12)
    if before is not None: after = sql(BLOCKS); check('every block and every number is as it was', after[:len(before)] == before, next(((a, b) for a, b in zip(before, after) if a != b), (len(before), len(after))))
    wrong, count = owned(json.loads(new_list)); print('  ', count)
    check('every block has the pool the new list says', not wrong, wrong[:5]); check("LoneStrike Cash's blocks are its own, and pools the old list did not know have theirs", count.get('LoneStrike Cash', 0) > 25 and count.get('SoloFury', 0) > 20 and count.get('DwarfMiner', 0) > 10, count)
    check('every pool of the list is in the database', len(sql('SELECT id FROM pools WHERE unique_id > 0')) == len(known), len(sql('SELECT id FROM pools WHERE unique_id > 0')))

    print('it goes on:')
    waits = rpc('sendtoaddress', rpc('getnewaddress'), 3.25)
    t = until('a payment on its way is there', lambda: api(f'/tx/{waits}'), 60); check('a payment on its way is there', t['txid'] == waits and not t['status']['confirmed'], t.get('status'))
    for n in ('/LoneStrike Cash/', 'just a miner'): newest = mine(n, script)
    until('the new blocks are there', lambda: int(api('/blocks/tip/height')) == tip(), 90); indexed(tip(), 90)
    b = api(f'/block/{newest}'); check('a new block, with the payment in the one before', b['height'] == tip() and until('the payment is confirmed', lambda: api(f'/tx/{waits}')['status'], 60).get('block_height') == tip() - 1, b.get('height'))
    until('the new blocks have their pools', lambda: not owned(json.loads(new_list))[0], 60); check('the new blocks have their pools', owned(json.loads(new_list))[1]['LoneStrike Cash'] == count['LoneStrike Cash'] + 1)
    a = until('the address, through Fulcrum', lambda: api(f'/address/{addr.split(":")[1]}'), 60); check('an address: its payments, through Fulcrum', a['chain_stats']['tx_count'] > 10 and a['chain_stats']['funded_txo_sum'] > 0, a.get('chain_stats'))
    t = api(f'/tx/{txs["token"]}'); check('a CashToken in a transaction', any((o.get('token_category') or (o.get('token') or {}).get('category') or json.dumps(o).find(coin['txid']) > 0) for o in t['vout']), json.dumps(t['vout'])[:400])
    rank = until("the pools' ranking", lambda: api('/mining/pools/1w'), 60); check("the pools' ranking has LoneStrike Cash", any(p['name'] == 'LoneStrike Cash' for p in rank['pools']), [p['name'] for p in rank['pools']])
    text = logs('api', 4000); errs = [l for l in text.split('\n') if re.search(r'\bERR\b|\bCRIT\b|Unhandled|ER_[A-Z_]+', l)]; odd = [l for l in errs if not re.search(r'price|fiat|kraken|coinbase|bitfinex|gemini|bitflyer|exchange|services|bchexplorer\.cash|ENOTFOUND|EAI_AGAIN|ECONNREFUSED|timeout', l, re.I)]
    check('nothing went wrong in its log', not odd, '\n'.join(odd[:6])); check('its database logged no error', not re.search(r'\[ERROR\]', logs('db', 2000)), [l for l in logs('db', 2000).split('\n') if '[ERROR]' in l][:3])
    print('its pages:'); pages(A.frontend, 'now', True, lone[1], txs, addr, 'lonestrikecash')
    print('   memory:', memory()); code = d('exec', f'{TAG}-api', 'cat', '/proc/1/comm'); t0 = time.time(); d('stop', '-t', '60', f'{TAG}-api'); took = time.time() - t0; check(f'it stops when asked to ({took:.0f} s)', took < 45, f'process {code}')
finally:
    for n in ('web', 'api', 'pools', 'fulcrum', 'db', 'node'): d('rm', '-f', f'{TAG}-{n}', ok=False)
    d('volume', 'rm', f'{TAG}-mysql', ok=False); d('network', 'rm', NET, ok=False); shutil.rmtree(W, ignore_errors=True)
print(f'{sum(results)} of {len(results)} checks passed'); sys.exit(0 if all(results) and results else 1)
