#!/usr/bin/env python3
"""Run the bitcoin-cash-node image the way the Bitcoin Cash Node apps run it,
and the other LoneStrike apps' own images against it, on regtest.

Always (any platform):
  - the image runs bitcoind as uid 1000 by default and reports the version
    the Dockerfile names
  - it starts the way the community app starts it (its entrypoint script and
    exact bitcoind flags, rendered from the compose file as umbrelOS would),
    answers RPC with the per-device login and refuses the old shared login
    (29.1.48), publishes ZMQ hashblock, mines and indexes regtest blocks, and
    shuts down cleanly
  - storage mode: full by default; "pruned <MiB>" in node-mode prunes to that
    size and drops the tx index; back to "full" deletes the pruned chain (not
    the node's other files) and starts it fresh with the tx index
  - the memory cache (-dbcache) the start script gives the node fits the
    machine: 512 MiB below 7 GiB of memory, 1 GiB from 7, 2 GiB from 30
    (29.1.50; it was 12), and only for catching up: a node whose log shows it
    at the tip when it last ran starts with 512 MiB (29.1.50)
  - one malloc arena (MALLOC_ARENA_MAX=1 from the compose file, 29.1.51):
    32 RPC callers at once still leave the node with a single arena

--full (amd64) also:
  - upgrade    data directories written by the image the apps ran before
               (mainnet/bitcoin-cash-node:v29.0.0), as uid 1000 (App Store app)
               and as root (community app), open in this image without a
               reindex; chain and txindex intact
  - pool       the LoneStrike Cash pool image gets work from this node, and a
               block solved over stratum is accepted and pays the miner
  - sv2        the SV2 bridge (this repo's code) builds templates from this
               node; two refreshes of an unchanged mempool get different
               coinbases (issue #1), and a block solved on a template is
               accepted through the bridge's own submit path
  - fulcrum    Fulcrum v2.1.4 (the image both Fulcrum apps run) indexes this
               node's chain and logs the line its progress tap reads
  - dashboard  the node dashboard image reports this node, version and height
"""
import argparse, base64, hashlib, json, os, re, shutil, socket, struct, subprocess, sys, tempfile, time
import urllib.error, urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OLD_IMAGE = ('mainnet/bitcoin-cash-node:v29.0.0'
             '@sha256:5144a579369cbab859119b04c86e4e078cf8ef830a1cb721be96bdc0b7498a35')


def compose_image(app, name):
    """The image an app's compose file pins for `name` (name:tag@sha256:...),
    so this test runs exactly the builds users install, never a moving tag."""
    path = os.path.join(REPO, app, 'docker-compose.yml')
    with open(path) as f:
        for line in f:
            image = line.split('image:', 1)[1].strip() if line.strip().startswith('image:') else ''
            if image.split('@', 1)[0].rsplit(':', 1)[0] == name:
                return image
    raise SystemExit(f'{name} is not in {path}')


POOL_IMAGE = compose_image('sslabs-solostrike-cash', 'ghcr.io/danhaus93-ops/asicseer-pool')
DASH_IMAGE = compose_image('sslabs-bitcoin-cash-node', 'ghcr.io/danhaus93-ops/bchn-dashboard')
FULCRUM_IMAGE = compose_image('sslabs-fulcrum', 'cculianu/fulcrum')
PY_IMAGE = 'python:3.12-slim'
NET = 'bchn-test'
RPC_USER, RPC_PASS = 'lonestrike', 'a1' * 32
TOR_PASS = 'b2' * 32
LEGACY = ('bchn', 'bchn_local_rpc_pw_2f9c')   # the old shared login, refused since 29.1.48
RPC_PORT = 18443                             # regtest

ap = argparse.ArgumentParser()
ap.add_argument('--image', required=True)
ap.add_argument('--platform', default='linux/amd64')
ap.add_argument('--full', action='store_true')
args = ap.parse_args()
PLAT = args.platform
SLOW = 1 if PLAT.endswith('amd64') else 6     # arm64 runs under QEMU on the runner

results = []
def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond or detail == '' else '  -> ' + str(detail)[:600]), flush=True)

def sh(*cmd, check=True, env=None, timeout=900):
    r = subprocess.run(list(cmd), capture_output=True, text=True, env=env, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f'{" ".join(cmd[:6])}... exited {r.returncode}: {r.stderr[-800:]}')
    return r

def docker(*a, **k):
    return sh('docker', *a, **k)

def sudo(*cmd):
    return sh(*(([] if os.geteuid() == 0 else ['sudo', '-n']) + list(cmd)))

# ---- cashaddr (BCH address format), for a regtest payout address ----------------
CHARSET = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l'
def _polymod(values):
    c = 1
    for d in values:
        c0 = c >> 35
        c = ((c & 0x07ffffffff) << 5) ^ d
        for i, g in enumerate((0x98f2bc8e61, 0x79b76d99e2, 0xf33e5fb3c4, 0xae2eabe2a8, 0x1e4f43e470)):
            if (c0 >> i) & 1:
                c ^= g
    return c ^ 1
def _bits(data, frm, to):
    acc = bits = 0; out = []
    for b in data:
        acc = (acc << frm) | b; bits += frm
        while bits >= to:
            bits -= to; out.append((acc >> bits) & ((1 << to) - 1))
    if bits:
        out.append((acc << (to - bits)) & ((1 << to) - 1))
    return out
def cashaddr(prefix, hash160):
    data = _bits(bytes([0]) + hash160, 8, 5)                    # version 0: P2PKH, 160-bit
    cs = _polymod([ord(c) & 0x1f for c in prefix] + [0] + data + [0] * 8)
    return prefix + ':' + ''.join(CHARSET[d] for d in data + [(cs >> 5 * (7 - i)) & 0x1f for i in range(8)])
# the cashaddr spec's own test vector
assert cashaddr('bitcoincash', bytes.fromhex('f5bf48b397dae70be82b3cca4793f8eb2b6cdac9')) == \
    'bitcoincash:qr6m7j9njldwwzlg9v7v53unlr4jkmx6eylep8ekg2'
H160 = hashlib.sha256(b'lonestrike-regtest-miner').digest()[:20]   # any 20 bytes will do
ADDR = cashaddr('bchreg', H160)
SPK = '76a914' + H160.hex() + '88ac'

def dsha(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()

# ---- the app's bitcoind service, rendered as umbrelOS would ------------------------
def app_service():
    ovr = tempfile.mktemp(suffix='.yml')
    open(ovr, 'w').write('services:\n  app_proxy:\n    image: getumbrel/app-proxy:test\n')
    env = dict(os.environ, APP_DATA_DIR='/umbrel/app-data/sslabs-bitcoin-cash-node', APP_PASSWORD='p' * 64,
               DEVICE_DOMAIN_NAME='umbrel.local',
               APP_SSLABS_BITCOIN_CASH_NODE_RPC_USER=RPC_USER, APP_SSLABS_BITCOIN_CASH_NODE_RPC_PASS=RPC_PASS,
               APP_SSLABS_BITCOIN_CASH_NODE_TOR_CONTROL_PASS=TOR_PASS,
               APP_SSLABS_BITCOIN_CASH_NODE_TOR_IP='10.21.22.50', APP_SSLABS_BITCOIN_CASH_NODE_NODE_IP='10.21.21.50')
    r = sh('docker', 'compose', '-f', f'{REPO}/sslabs-bitcoin-cash-node/docker-compose.yml', '-f', ovr,
           'config', '--format', 'json', env=env)
    return json.loads(r.stdout)['services']['bitcoind']
SVC = app_service()
# `compose config` writes a literal $ back as $$
FLAGS = [a.replace('$$', '$') for a in SVC['command']]
ENTRY = [a.replace('$$', '$') for a in (SVC.get('entrypoint') or [])]
# the environment the app gives the node (29.1.51: MALLOC_ARENA_MAX)
ENV = SVC.get('environment') or {}
ENV = ENV if isinstance(ENV, dict) else dict(e.split('=', 1) for e in ENV)
check('the app gives the node one malloc arena (MALLOC_ARENA_MAX=1)', str(ENV.get('MALLOC_ARENA_MAX')) == '1', ENV)
check('app flags rendered from the compose file', f'-rpcpassword={RPC_PASS}' in FLAGS
      and any(f.startswith('-zmqpubhashblock=') for f in FLAGS), FLAGS)
# 29.1.42: the storage mode's flag (-txindex=1 or -prune=N) comes from the
# entrypoint script, which reads node-mode. It is inline in the compose file:
# an app update copies no other new file into the app's folder.
check('bitcoind starts through the storage-mode script in its entrypoint, flags without a mode',
      len(ENTRY) == 4 and ENTRY[:2] == ['/bin/sh', '-c'] and ENTRY[3] == 'node-start'
      and 'exec bitcoind "$@" -txindex=1 "-dbcache=$cache"' in ENTRY[2]
      and 'exec bitcoind "$@" -txindex=0 "-prune=$mib" "-dbcache=$cache"' in ENTRY[2]
      and not any(f.startswith(('-txindex', '-prune', '-dbcache')) for f in FLAGS)
      and all(v.get('target') == '/data' for v in SVC.get('volumes', [])), (ENTRY[:2], ENTRY[3:], SVC.get('volumes')))

# 29.1.47: the same script sizes the node's memory cache (-dbcache) to the
# machine; 29.1.50: 512 MiB below 7 GiB of memory, 1 GiB from 7 GiB, 2 GiB
# from 30 GiB, and those only for catching up. A node whose log shows it at
# the tip when it last ran starts with 512 MiB: a cache filled during a sync
# stayed filled until the node restarted (2.78 GB for Gavin's node on a 16 GB
# Umbrel, 2026-12-21). Run here with a stand-in bitcoind that prints what it
# was started with, in a data directory of its own (NODE_DATA_DIR).
def tip_line(progress, height=931203):
    return (f"2026-12-21T14:29:58Z UpdateTip: new best=0000000000000000014a2f9c8e5b7d6a3f1e0c9b8a7d6e5f4c3b2a1908f7e6d5 "
            f"height={height} version=0x20000000 log2_work=91.23456789 tx=412345678 date='2026-12-21T14:28:31Z' "
            f"progress={progress} cache=1912.4MiB(14012345txo)\n")
MEMINFO = {4: 'MemTotal:        3906250 kB\n', 8: 'MemTotal:        7812500 kB\n',
           16: 'MemTotal:       16106127 kB\n', 32: 'MemTotal:       32765612 kB\n'}
def cache_for(meminfo_text, log=None, pruned_before=False):
    stub = tempfile.mkdtemp(prefix='bchn-stub-')
    data = f'{stub}/data'
    os.makedirs(data)
    open(f'{stub}/bitcoind', 'w').write('#!/bin/sh\necho "bitcoind $*"\n')
    os.chmod(f'{stub}/bitcoind', 0o755)
    env = dict(os.environ, PATH=f'{stub}:' + os.environ['PATH'], NODE_DATA_DIR=data)
    if meminfo_text is not None:
        f = f'{stub}/meminfo'
        open(f, 'w').write(meminfo_text)
        env['NODE_MEMINFO'] = f
    else:
        env['NODE_MEMINFO'] = f'{stub}/no-such-file'
    if log is not None:
        open(f'{data}/debug.log', 'w').write(log)
    if pruned_before:
        open(f'{data}/.pruned', 'w').close()    # full after pruned: the chain is downloaded again
    r = subprocess.run(['sh', '-c', ENTRY[2], ENTRY[3], '-datadir=/nonexistent-test-data'], env=env, capture_output=True, text=True)
    m = re.search(r'-dbcache=(\d+)', r.stdout)
    return (int(m.group(1)) if m else None), r
SYNCING = tip_line('0.734512', 612345)
for label, text, log, pruned_before, want, why in [
        ('a 4 GB Pi', MEMINFO[4], None, False, 512, 'MiB of memory'),
        ('8 GB', MEMINFO[8], None, False, 1024, 'MiB of memory'),
        ("Gavin's 16 GB Umbrel, syncing (2 GiB before 29.1.50)", MEMINFO[16], None, False, 1024, 'MiB of memory'),
        ('32 GB, syncing', MEMINFO[32], None, False, 2048, 'MiB of memory'),
        ('unreadable memory', 'MemTotal:  lots kB\n', None, False, 512, 'MiB of memory'),
        ('no meminfo', None, None, False, 512, 'MiB of memory'),
        ('32 GB, still syncing when it last ran', MEMINFO[32], 'a line\n' + SYNCING + 'another\n', False, 2048, 'MiB of memory'),
        ('32 GB, at the tip when it last ran', MEMINFO[32], SYNCING + tip_line('1.000000') + 'later, no tip\n', False, 512,
         'at the tip when it last ran'),
        ("Gavin's 16 GB Umbrel, a few days short of the tip", MEMINFO[16], tip_line('0.999987'), False, 512,
         'at the tip when it last ran'),
        ('32 GB, at the tip, then behind again (the last tip counts)', MEMINFO[32], tip_line('1.000000') + SYNCING, False, 2048,
         'MiB of memory'),
        ('32 GB, at the tip, but pruned -> full downloads the chain again', MEMINFO[32], tip_line('1.000000'), True, 2048,
         'the whole chain to download')]:
    got, r = cache_for(text, log, pruned_before)
    check(f'memory cache for {label}: {want} MiB', got == want and r.returncode == 0
          and f'node-start: memory cache {want} MiB (' in r.stderr and why in r.stderr,
          (got, r.returncode, r.stdout[-200:], r.stderr[-300:]))

# ---- node helpers ---------------------------------------------------------------
def rpc(port, method, params=None, auth=(RPC_USER, RPC_PASS), timeout=120):
    req = urllib.request.Request(
        f'http://127.0.0.1:{port}/', data=json.dumps({'jsonrpc': '1.0', 'id': 1, 'method': method,
                                                       'params': params or []}).encode(),
        headers={'Authorization': 'Basic ' + base64.b64encode(f'{auth[0]}:{auth[1]}'.encode()).decode(),
                 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            out = json.loads(body)
        except Exception:
            raise RuntimeError(f'HTTP {e.code}')
    if out.get('error'):
        raise RuntimeError(out['error'])
    return out['result']

def wait(pred, timeout, what):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = pred()
            if v:
                return v
        except Exception as e:
            last = e
        time.sleep(1)
    raise RuntimeError(f'timed out waiting for {what}: {last}')

def datadir(owner):
    d = tempfile.mkdtemp(prefix='bchn-data-')
    os.chmod(d, 0o755)
    if owner:
        sudo('chown', owner, d)
    return d

def start_node(name, image, data, user=None, extra=(), chain='regtest'):
    # Test-only: a regtest node has no peers, and BCHN refuses getblocktemplate
    # ("Bitcoin is not connected!") without one unless told otherwise. Not an
    # app flag; only the image under test gets it on regtest (the bridge needs GBT).
    if image == args.image and chain == 'regtest':
        extra = ('-allowunconnectedmining=1',) + tuple(extra)
    rpc_port = RPC_PORT if chain == 'regtest' else 8332
    docker('rm', '-f', name, check=False)
    cmd = ['run', '-d', '--name', name, '--network', NET, '--platform', PLAT,
           '-p', f'127.0.0.1::{rpc_port}', '-v', f'{data}:/data']
    if user:
        cmd += ['--user', user]
    net = ['-regtest'] if chain == 'regtest' else []
    if image == args.image:
        # as the app runs it: its entrypoint script adds the storage mode's
        # flag, and its environment
        for k, v in ENV.items():
            cmd += ['-e', f'{k}={v}']
        docker(*cmd, '--entrypoint', ENTRY[0], image, *ENTRY[1:], *FLAGS, *net, *extra)
    else:
        # the image the apps ran before 29.1.42, with the flags they gave it
        docker(*cmd, '--entrypoint', 'bitcoind', image, *FLAGS, '-txindex=1', *net, *extra)
    port = int(docker('port', name, f'{rpc_port}/tcp').stdout.strip().splitlines()[0].rsplit(':', 1)[1])
    wait(lambda: rpc(port, 'getblockchaininfo'), 300 * SLOW, f'{name} RPC')
    return port

def stop_node(name):
    docker('stop', '-t', str(120 * SLOW), name)
    code = docker('inspect', '-f', '{{.State.ExitCode}}', name).stdout.strip()
    logs = docker('logs', name, check=False)
    return code, logs.stdout + logs.stderr

def cleanup():
    ids = docker('ps', '-aq', '--filter', f'network={NET}', check=False).stdout.split()
    if ids:
        docker('rm', '-f', *ids, check=False)

docker('network', 'rm', NET, check=False)
docker('network', 'create', NET)

# ---- every platform: the image itself ---------------------------------------------
want_version = None
for line in open(f'{REPO}/bchn/Dockerfile'):
    if line.startswith('ARG BCHN_VERSION='):
        want_version = line.split('=', 1)[1].strip()
        break
print(f'image {args.image} on {PLAT}: BCHN {want_version}', flush=True)
cfg_user = docker('inspect', '-f', '{{.Config.User}}', args.image).stdout.strip()
check('runs as uid 1000 unless told otherwise (USER 1000:1000)', cfg_user == '1000:1000', cfg_user)
ver = docker('run', '--rm', '--platform', PLAT, args.image, '-version').stdout.splitlines()[:1]
check(f'bitcoind reports v{want_version}', ver and f'v{want_version}' in ver[0], ver)

d = datadir('1000:1000')
try:
    port = start_node('bchn-new', args.image, d, user='1000:1000')
    ni = rpc(port, 'getnetworkinfo')
    check('starts with the app\'s exact flags, as uid 1000', True)
    check(f'subversion is BCHN {want_version}', f'Bitcoin Cash Node:{want_version}' in ni.get('subversion', ''), ni.get('subversion'))
    try:
        rpc(port, 'getblockcount', auth=LEGACY)
        check('the old shared login is refused (29.1.48)', False)
    except Exception as e:
        check('the old shared login is refused (29.1.48)', 'HTTP 401' in str(e), e)
    try:
        rpc(port, 'getblockcount', auth=('bchn', 'wrong'))
        check('a wrong password is refused', False)
    except Exception:
        check('a wrong password is refused', True)
    hashes = rpc(port, 'generatetoaddress', [3, ADDR])
    check('mines regtest blocks to a cashaddr', len(hashes) == 3 and rpc(port, 'getblockcount') == 3)
    cb = rpc(port, 'getblock', [hashes[0]])['tx'][0]
    check('txindex serves a coinbase by txid', rpc(port, 'getrawtransaction', [cb, True]).get('blockhash') == hashes[0])
    z = rpc(port, 'getzmqnotifications')
    check('ZMQ hashblock is published', any(n['type'] == 'pubhashblock' and n['address'].endswith(':28332') for n in z), z)
    check('validateaddress works with the wallet disabled (the pool needs it)',
          rpc(port, 'validateaddress', [ADDR]).get('isvalid') is True)
    gbt = rpc(port, 'getblocktemplate', [{'capabilities': ['coinbasetxn', 'workid', 'coinbase/append'], 'rules': []}])
    check('getblocktemplate answers the pool\'s request', gbt.get('height') == 4 and 'coinbasevalue' in gbt)
    # 29.1.51: busy RPC threads each got a malloc arena of their own and kept
    # what they freed in it (48 arenas, 2.3 GB on a 512 MiB cache, on a 6-core
    # Umbrel serving Fulcrum and the Explorer). With MALLOC_ARENA_MAX=1 they
    # share one, however many call at once.
    environ = docker('exec', 'bchn-new', 'sh', '-c', 'tr "\\0" "\\n" < /proc/1/environ', check=False).stdout
    check('the node runs with MALLOC_ARENA_MAX=1 in its environment', 'MALLOC_ARENA_MAX=1' in environ.splitlines(),
          [l for l in environ.splitlines() if 'MALLOC' in l])
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(32) as pool:
        got = list(pool.map(lambda i: rpc(port, 'getblock', [hashes[i % 3], 2]), range(480)))
    arenas = rpc(port, 'getmemoryinfo', ['mallocinfo']).count('<heap nr=')
    check('32 RPC callers at once leave the node with one malloc arena', len(got) == 480 and arenas == 1, arenas)
    code, logs = stop_node('bchn-new')
    check('shuts down cleanly (exit 0)', code == '0', (code, logs[-500:]))
finally:
    cleanup()

# ---- every platform: storage mode, as the dashboard switches it --------------------
print('storage mode: full -> pruned -> pruned (another size) -> full', flush=True)
d = datadir('1000:1000')
MIB = 1024 * 1024
def set_mode(text):
    sudo('sh', '-c', f'printf "%s\\n" "$0" > {d}/node-mode', text)
def gone(path):
    # the node writes as uid 1000; the runner may not be able to look inside
    return sh(*(([] if os.geteuid() == 0 else ['sudo', '-n']) + ['test', '!', '-e', path]), check=False).returncode == 0
# the memory cache for a sync on this machine (29.1.47, 29.1.50)
mib = next((int(l.split()[1]) // 1024 for l in open('/proc/meminfo') if l.startswith('MemTotal:')), 0)
want = 2048 if mib >= 30000 else 1024 if mib >= 7000 else 512
try:
    port = start_node('bchn-mode', args.image, d, user='1000:1000')
    hashes = rpc(port, 'generatetoaddress', [5, ADDR])
    cb = rpc(port, 'getblock', [hashes[0]])['tx'][0]
    bci = rpc(port, 'getblockchaininfo')
    # (a lookup by txid proves nothing here: BCHN still finds transactions with
    # unspent outputs without any index, a deprecated fallback; the index's
    # own directory is the evidence)
    TXINDEX = f'{d}/regtest/indexes/txindex'
    check('storage: full without a node-mode file (not pruned, tx index on)', bci.get('pruned') is False
          and not gone(TXINDEX), bci)
    _, logs = stop_node('bchn-mode')
    check(f'storage: a new node syncs with a {want} MiB memory cache ({mib} MiB of memory here)',
          f'node-start: memory cache {want} MiB ({mib} MiB of memory)' in logs, logs[-600:])
    # stands in for what pruned -> full must keep: peers, settings, the onion key
    sudo('sh', '-c', f'echo keep > {d}/regtest/onion_v3_private_key')

    set_mode('pruned 550')
    # a hand-added txindex line in bitcoin.conf must not stop pruned mode
    # (the dashboard writes only Tor lines there, but people edit it)
    # 29.1.52: a public address in it, as the dashboard wrote it until then, is
    # taken out before the node reads it (more in test_own_address.py)
    sudo('sh', '-c', f'printf "txindex=1\\nexternalip=44.66.0.5:8335\\n" > {d}/bitcoin.conf')
    port = start_node('bchn-mode', args.image, d, user='1000:1000')
    bci = rpc(port, 'getblockchaininfo')
    check('storage: "pruned 550" runs pruned with a 550 MiB target', bci.get('pruned') is True
          and bci.get('prune_target_size') == 550 * MIB and bci.get('blocks') == 5, bci)
    check('storage: pruned dropped the tx index (its directory is gone)', gone(TXINDEX))
    check('storage: pruned: a transaction is still found by its block',
          rpc(port, 'getrawtransaction', [cb, True, hashes[0]]).get('txid') == cb)
    rpc(port, 'generatetoaddress', [1, ADDR])
    gbt = rpc(port, 'getblocktemplate', [{'capabilities': ['coinbasetxn', 'workid', 'coinbase/append'], 'rules': []}])
    check('storage: pruned still mines and serves the pool its template', rpc(port, 'getblockcount') == 6 and gbt.get('height') == 7)
    code, logs = stop_node('bchn-mode')
    check('storage: the start script says what it does', 'node-start: pruned mode, keeping the newest 550 MiB' in logs, logs[-400:])
    kept = sh(*(([] if os.geteuid() == 0 else ['sudo', '-n']) + ['cat', f'{d}/bitcoin.conf']), check=False).stdout
    check('the start script takes the fixed public address out of the settings, and nothing else', kept == 'txindex=1\n'
          and 'node-start: took the fixed public address out of bitcoin.conf' in logs, (kept, logs[-400:]))
    # 29.1.50: this node mined its regtest blocks at the tip (regtest's
    # progress is always 1.000000), and its log says so: 512 MiB from now on
    check('storage: a node at the tip when it last ran starts with a 512 MiB memory cache, its own log says why',
          'node-start: memory cache 512 MiB (at the tip when it last ran)' in logs, logs[-600:])

    set_mode('pruned 2000')
    # 29.1.52: with all traffic over Tor the node waits for the peers Tor passes on at its own
    # address in Tor's network, since Tor is in another container (more in test_own_address.py)
    tor = docker('network', 'inspect', '-f', '{{(index .IPAM.Config 0).Gateway}}', NET).stdout.strip()
    sudo('sh', '-c', f'printf "txindex=1\\nproxy={tor}:9050\\nlistenonion=1\\ntorcontrol={tor}:9051\\n" > {d}/bitcoin.conf')
    port = start_node('bchn-mode', args.image, d, user='1000:1000')
    bci = rpc(port, 'getblockchaininfo')
    check('storage: a new size takes effect (2000 MiB), chain kept', bci.get('prune_target_size') == 2000 * MIB
          and bci.get('blocks') == 6, bci)
    own = docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', 'bchn-mode').stdout.strip()
    _, logs = stop_node('bchn-mode')
    bound = re.findall(r'Bound to (\S+)', logs)      # (a container of its own, so of this start alone)
    check('all traffic over Tor: the node listens where Tor can reach it, and nowhere else', own and sorted(bound) == sorted(['127.0.0.1:8335', f'{own}:8334']), (own, bound))
    sudo('sh', '-c', f'printf "txindex=1\\n" > {d}/bitcoin.conf')

    set_mode('full')
    port = start_node('bchn-mode', args.image, d, user='1000:1000')
    bci = rpc(port, 'getblockchaininfo')
    check('storage: back to full deletes the pruned chain and starts fresh (height 0, not pruned)',
          bci.get('blocks') == 0 and bci.get('pruned') is False, bci)
    check('storage: and keeps the node\'s other files (the onion key)',
          sh(*(([] if os.geteuid() == 0 else ['sudo', '-n']) + ['cat', f'{d}/regtest/onion_v3_private_key']),
             check=False).stdout.strip() == 'keep')
    check('storage: the pruned marker is gone', gone(f'{d}/.pruned'))
    rpc(port, 'generatetoaddress', [2, ADDR])
    check('storage: full again: tx index on again', not gone(TXINDEX) and rpc(port, 'getblockcount') == 2)
    code, logs = stop_node('bchn-mode')
    check('storage: full again shuts down cleanly', code == '0', (code, logs[-400:]))
    check(f'storage: the chain to download again gets the sync\'s {want} MiB, whatever the old log says',
          f'node-start: memory cache {want} MiB ({mib} MiB of memory, the whole chain to download)' in logs, logs[-600:])

    set_mode('pruned banana')
    port = start_node('bchn-mode', args.image, d, user='1000:1000')
    bci = rpc(port, 'getblockchaininfo')
    check('storage: an unreadable size falls back to 10000 MiB, never to an error',
          bci.get('pruned') is True and bci.get('prune_target_size') == 10000 * MIB, bci)
    stop_node('bchn-mode')
finally:
    cleanup()

# ---- --full: upgrade from the previous image, and the apps on top -------------------
if args.full:
    def upgrade(label, user):
        print(f'upgrade from 29.0.0 ({label})', flush=True)
        d = datadir(user if user != '0:0' else None)
        p = start_node('bchn-old', OLD_IMAGE, d, user=user)
        old_sub = rpc(p, 'getnetworkinfo')['subversion']
        hashes = rpc(p, 'generatetoaddress', [110, ADDR])
        tip = rpc(p, 'getbestblockhash')
        cb101 = rpc(p, 'getblock', [hashes[100]])['tx'][0]
        code, _ = stop_node('bchn-old')
        check(f'[{label}] the old node ({old_sub}) wrote 110 blocks and stopped cleanly', code == '0' and len(hashes) == 110)
        p = start_node('bchn-new', args.image, d, user=user)
        check(f'[{label}] {want_version} opens the same chain', rpc(p, 'getblockcount') == 110 and rpc(p, 'getbestblockhash') == tip)
        check(f'[{label}] txindex carried over', rpc(p, 'getrawtransaction', [cb101, True]).get('blockhash') == hashes[100])
        rpc(p, 'generatetoaddress', [1, ADDR])
        check(f'[{label}] and keeps mining on it', rpc(p, 'getblockcount') == 111)
        logs = docker('logs', 'bchn-new', check=False)
        text = (logs.stdout + logs.stderr).lower()
        bad = [l for l in text.splitlines() if 'please restart with -reindex' in l or 'corrupt' in l or 'error opening block database' in l]
        check(f'[{label}] no reindex or database error reported', not bad, bad[:5])
        return p

    try:
        upgrade('community app, runs as root', '0:0')
    finally:
        cleanup()
    node_port = upgrade('App Store app, runs as uid 1000', '1000:1000')

    # The pool. asicseer-pool keeps network difficulty in integer stats, and
    # regtest's (~5e-10) rounds to 0 there: on regtest it dies with SIGFPE.
    # So it runs on MAINNET parameters instead: a node holding only the genesis
    # block, peered with a second node of the same image (BCHN serves no
    # template to a node without peers), told the empty chain is current
    # (-minimumchainwork=0, -maxtipage) so it is not in initial download. That
    # gives real mainnet templates at difficulty 1. Nothing can be mined there
    # in a test, so the block path is proven through the SV2 bridge below; here
    # the pool is run A/B, the 29.0.0 node the apps ran before against this one.
    MAIN_ADDR = cashaddr('bitcoincash', H160)
    MAIN_EXTRA = ('-minimumchainwork=0', '-maxtipage=2000000000')

    def pool_probe(image, label):
        try:
            # -connect=0: no real mainnet peers (the runner is online); main-b is
            # its only peer, so the chain stays at genesis.
            pa = start_node('main-a', image, datadir('1000:1000'), user='1000:1000',
                            extra=MAIN_EXTRA + ('-connect=0',), chain='main')
            docker('run', '-d', '--name', 'main-b', '--network', NET, '--platform', PLAT, '--user', '1000:1000',
                   '-v', f'{datadir("1000:1000")}:/data', '--entrypoint', 'bitcoind', image,
                   '-datadir=/data', '-printtoconsole', '-connect=main-a:8335', '-port=8336', *MAIN_EXTRA)
            wait(lambda: rpc(pa, 'getconnectioncount') >= 1, 120 * SLOW, f'the second node to connect ({label})')
            gbt = rpc(pa, 'getblocktemplate', [{'capabilities': ['coinbasetxn', 'workid', 'coinbase/append'], 'rules': []}])
            docker('rm', '-f', 'pool', check=False)
            docker('run', '-d', '--name', 'pool', '--network', NET, '-p', '127.0.0.1::3333',
                   '-e', 'RPC_HOST=main-a', '-e', 'RPC_PORT=8332', '-e', f'RPC_USER={RPC_USER}',
                   '-e', f'RPC_PASS={RPC_PASS}', '-e', 'ZMQ_ENDPOINT=tcp://main-a:28332', '-e', f'BCH_ADDRESS={MAIN_ADDR}',
                   POOL_IMAGE)
            sport = int(docker('port', 'pool', '3333/tcp').stdout.strip().splitlines()[0].rsplit(':', 1)[1])

            def session():
                # In solo mode each authorized miner gets its own job (its coinbase
                # pays that miner): the notify after the authorize answer.
                sock = socket.create_connection(('127.0.0.1', sport), timeout=10)
                f = sock.makefile('rwb')
                for o in ({'id': 1, 'method': 'mining.subscribe', 'params': ['lonestrike-test/1.0']},
                          {'id': 2, 'method': 'mining.authorize', 'params': [MAIN_ADDR, 'x']}):
                    f.write((json.dumps(o) + '\n').encode()); f.flush()
                auth = notify = None
                t0 = time.time()
                while time.time() - t0 < 30 and not (auth is not None and notify):
                    line = f.readline()
                    if not line:
                        raise RuntimeError('pool closed the connection')
                    m = json.loads(line)
                    if m.get('id') == 2:
                        auth = m.get('result')
                    elif m.get('method') == 'mining.notify' and auth is not None:
                        notify = m['params']
                sock.close()
                if not notify:
                    raise RuntimeError(f'no work: auth={auth}')
                return auth, notify
            try:
                auth, notify = wait(session, 120, f'stratum work from the pool ({label})')
            except Exception as e:
                auth, notify = None, None
                print(f'    ({label}) no work: {e}', flush=True)
            tip = rpc(pa, 'getbestblockhash')
            on_tip = False
            if notify:
                pb = bytes.fromhex(notify[1])
                swapped = b''.join(pb[i:i + 4][::-1] for i in range(0, 32, 4))
                on_tip = swapped[::-1].hex() == tip or pb.hex() == tip
            time.sleep(15)
            log = docker('logs', 'pool', check=False)
            text = log.stdout + log.stderr
            tail = [l for l in text.splitlines() if 'H/s' not in l][-25:]
            print(f'    ---- pool log ({label}) ----\n      ' + '\n      '.join(tail), flush=True)
            return {'auth': auth, 'on_tip': on_tip, 'connected': 'Connected to bitcoind' in text,
                    'fpe': text.count('Floating point exception'), 'restarts': text.count('(re)starting'),
                    'gbt_height': gbt.get('height'), 'gbt_bits': gbt.get('bits'),
                    'job': (notify[5], notify[6]) if notify else None}
        finally:
            for c in ('pool', 'main-a', 'main-b'):
                docker('rm', '-f', c, check=False)

    print('LoneStrike Cash pool, mainnet templates: 29.0.0 node vs this node (A/B)', flush=True)
    old = pool_probe(OLD_IMAGE, '29.0.0 node')
    new = pool_probe(args.image, 'this node')
    print(f'    29.0.0: {old}\n    {want_version}: {new}', flush=True)
    check('the pool authorizes a mainnet payout address on this node', new['auth'] is True, new)
    check('the pool gets mainnet work from this node, built on its tip', new['connected'] and new['on_tip'], new)
    check('and runs without crashing or restarting', new['fpe'] == 0 and new['restarts'] <= 1, new)
    check('it gets the same job from this node as from the 29.0.0 node (height 1, version, bits)',
          new['job'] == old['job'] and new['gbt_height'] == old['gbt_height'] == 1 and old['on_tip'], (old, new))
    check('the pool behaves the same on both (no crash, no restart)',
          (old['fpe'], old['restarts'] <= 1, old['auth']) == (new['fpe'], new['restarts'] <= 1, new['auth']), (old, new))

    # A real block through the real pool. Mainnet rules, difficulty 1 (the
    # lowest any non-test chain allows): a node holding only the genesis block,
    # the pool image with its difficulty set to 1 the way the dashboard's
    # "Pool difficulty" card writes it, and a small CPU miner (tests/bchn/
    # miner.c) grinding the pool's own stratum job, about 2^32 hashes. The
    # share the miner submits is a block solve; the pool must hand it to this
    # node, and this node must make it the tip.
    print('LoneStrike Cash pool mines a real difficulty-1 block on this node', flush=True)
    import threading
    miner_bin = tempfile.mktemp(prefix='miner-')
    sh('gcc', '-O3', '-march=native', '-pthread', '-o', miner_bin, f'{REPO}/tests/bchn/miner.c', '-lcrypto')
    pool_dir = tempfile.mkdtemp(prefix='pool-')
    os.makedirs(f'{pool_dir}/config')
    open(f'{pool_dir}/config/diff', 'w').write('1 1 0')
    sudo('chmod', '-R', '777', pool_dir)
    try:
        pa = start_node('main-a', args.image, datadir('1000:1000'), user='1000:1000',
                        extra=MAIN_EXTRA + ('-connect=0',), chain='main')
        docker('run', '-d', '--name', 'main-b', '--network', NET, '--platform', PLAT, '--user', '1000:1000',
               '-v', f'{datadir("1000:1000")}:/data', '--entrypoint', 'bitcoind', args.image,
               '-datadir=/data', '-printtoconsole', '-connect=main-a:8335', '-port=8336', *MAIN_EXTRA)
        wait(lambda: rpc(pa, 'getconnectioncount') >= 1, 120, 'the second node to connect')
        genesis = rpc(pa, 'getbestblockhash')
        docker('run', '-d', '--name', 'pool', '--network', NET, '-p', '127.0.0.1::3333', '-v', f'{pool_dir}:/pool',
               '-e', 'RPC_HOST=main-a', '-e', 'RPC_PORT=8332', '-e', f'RPC_USER={RPC_USER}',
               '-e', f'RPC_PASS={RPC_PASS}', '-e', 'ZMQ_ENDPOINT=tcp://main-a:28332', '-e', f'BCH_ADDRESS={MAIN_ADDR}',
               POOL_IMAGE)
        sport = int(docker('port', 'pool', '3333/tcp').stdout.strip().splitlines()[0].rsplit(':', 1)[1])

        msgs, lock = [], threading.Lock()
        def open_session():
            sock = socket.create_connection(('127.0.0.1', sport), timeout=10)
            f = sock.makefile('rwb')
            for o in ({'id': 1, 'method': 'mining.subscribe', 'params': ['lonestrike-test/1.0']},
                      {'id': 2, 'method': 'mining.authorize', 'params': [MAIN_ADDR, 'x']}):
                f.write((json.dumps(o) + '\n').encode()); f.flush()
            sub = auth = notify = None
            t0 = time.time()
            while time.time() - t0 < 30 and not (sub and auth is not None and notify):
                line = f.readline()
                if not line:
                    raise RuntimeError('pool closed the connection')
                m = json.loads(line)
                if m.get('id') == 1:
                    sub = m['result']
                elif m.get('id') == 2:
                    auth = m.get('result')
                elif m.get('method') == 'mining.notify' and auth is not None:
                    notify = m['params']
            if not (sub and notify):
                raise RuntimeError(f'no work: auth={auth}')
            return sock, f, sub, auth, notify
        sock, f, sub, auth, notify = wait(open_session, 180, 'stratum work from the pool')
        sock.settimeout(None)
        def reader():                     # keep draining the pool's messages while the miner grinds
            try:
                for line in f:
                    with lock:
                        msgs.append(json.loads(line))
            except Exception:
                pass
        threading.Thread(target=reader, daemon=True).start()
        check('the pool authorizes the miner (difficulty set to 1)', auth is True, auth)

        en1, en2size = sub[1], sub[2]
        def on_genesis(prevhash):         # the parent as it stands in a header, in either byte order
            pb = bytes.fromhex(prevhash)
            swapped = b''.join(pb[i:i + 4][::-1] for i in range(0, 32, 4))
            return swapped if swapped[::-1].hex() == genesis else pb[::-1]
        check('the job builds on the genesis block', on_genesis(notify[1])[::-1].hex() == genesis, (notify[1], genesis))
        threads = str(os.cpu_count() or 2)
        t0, found = time.time(), None
        for e2 in range(64):
            # The pool forgets a job after ten minutes, and one run in fifty
            # needs longer than that to find a solution: every round takes the
            # newest job, like a miner does.
            with lock:
                notify = next((m['params'] for m in reversed(msgs) if m.get('method') == 'mining.notify'), notify)
            job, prevhash, coinb1, coinb2, branch, version, nbits, ntime = notify[:8]
            hprev = on_genesis(prevhash)
            target = (int(nbits, 16) & 0xffffff) << (8 * ((int(nbits, 16) >> 24) - 3))
            en2 = e2.to_bytes(en2size, 'big').hex()
            cbtx = bytes.fromhex(coinb1 + en1 + en2 + coinb2)
            root = dsha(cbtx)
            for b in branch:
                root = dsha(root + bytes.fromhex(b))
            hdr = (struct.pack('<I', int(version, 16)) + hprev + root + struct.pack('<I', int(ntime, 16))
                   + struct.pack('<I', int(nbits, 16)) + b'\0' * 4)
            out = sh(miner_bin, hdr.hex(), f'{target:064x}', threads, timeout=1800).stdout.split()
            print(f'    extranonce2 {en2}: {" ".join(out)} after {time.time() - t0:.0f}s', flush=True)
            if out and out[0] == 'FOUND':
                found = (en2, out[1], hdr[:76] + struct.pack('<I', int(out[1], 16)))
                break
            if time.time() - t0 > 1500:
                break
        check('the miner finds a difficulty-1 solution for the pool\'s job', found is not None)
        if found is None:
            raise RuntimeError('no difficulty-1 solution found in the time allowed')
        bh = dsha(found[2])[::-1].hex()
        f.write((json.dumps({'id': 4, 'method': 'mining.submit',
                             'params': [MAIN_ADDR, job, found[0], ntime, found[1]]}) + '\n').encode()); f.flush()
        got = None
        try:
            got = wait(lambda: rpc(pa, 'getblockcount') == 1 and rpc(pa, 'getbestblockhash'), 60, 'the pool\'s block')
        except Exception as e:
            print(f'    not accepted: {e}', flush=True)
        with lock:
            verdict = next((m for m in msgs if m.get('id') == 4), None)
        print(f'    pool answered the submit: {json.dumps(verdict)[:200]}', flush=True)
        log = docker('logs', 'pool', check=False)
        tail = [l for l in (log.stdout + log.stderr).splitlines() if 'H/s' not in l][-15:]
        print('    ---- pool log ----\n      ' + '\n      '.join(tail), flush=True)
        check('this node accepts the pool\'s block and makes it the tip', got == bh, (got, bh))
        if got == bh:
            cb = rpc(pa, 'getblock', [bh, 2])['tx'][0]
            check('the block pays the miner\'s address (solo)',
                  any(o['scriptPubKey']['hex'] == SPK for o in cb['vout']), [o['scriptPubKey'].get('hex') for o in cb['vout']])
            check('and carries the /LoneStrike Cash/ tag', '/LoneStrike Cash/'.encode().hex() in cb['vin'][0]['coinbase'])
        sock.close()
    finally:
        for c in ('pool', 'main-a', 'main-b'):
            docker('rm', '-f', c, check=False)

    print('SV2 bridge (this repo\'s code) on this node', flush=True)
    r = docker('run', '--rm', '--network', NET, '-v', f'{REPO}/sv2/bridge:/app:ro', '-v', f'{REPO}/tests/bchn:/t:ro',
               '-e', f'URL=http://bchn-new:{RPC_PORT}', '-e', f'U={RPC_USER}', '-e', f'P={RPC_PASS}', '-e', f'SPK={SPK}',
               PY_IMAGE, 'python3', '/t/bridge_block.py', check=False)
    out = r.stdout + r.stderr
    kv = dict(l.split(' ', 1) for l in r.stdout.splitlines() if l.startswith(('SAME_MEMPOOL ', 'PREFIX_DIFFERS ', 'ACCEPTED ', 'HEIGHTS ')))
    check('bridge: two refreshes of an unchanged mempool get different coinbases (issue #1)',
          kv.get('SAME_MEMPOOL') == 'True' and kv.get('PREFIX_DIFFERS') == 'True', out[-1500:])
    check('bridge: a block solved on its template is accepted through its submit path',
          kv.get('ACCEPTED') == 'True', out[-1500:])

    print('Fulcrum v2.1.4 on this node', flush=True)
    fd = tempfile.mkdtemp(prefix='fulcrum-')
    os.chmod(fd, 0o777)
    open(f'{fd}/fulcrum.conf', 'w').write(
        f'datadir = /data\nbitcoind = bchn-new:{RPC_PORT}\nrpcuser = {RPC_USER}\nrpcpassword = {RPC_PASS}\n'
        'tcp = 0.0.0.0:50001\nstats = 0.0.0.0:8080\npeering = false\nannounce = false\n')
    try:
        # started the way both Fulcrum apps start it (sh -c, so the image's
        # entrypoint adds nothing to the command line)
        docker('run', '-d', '--name', 'fulcrum', '--network', NET, '-p', '127.0.0.1::8080', '-v', f'{fd}:/data',
               FULCRUM_IMAGE, 'sh', '-c', 'exec Fulcrum /data/fulcrum.conf')
        h = rpc(node_port, 'getblockcount')
        line = f'Block height {h}, up-to-date'
        def synced():
            l = docker('logs', 'fulcrum', check=False)
            return line in (l.stdout + l.stderr)
        try:
            wait(synced, 300, 'Fulcrum to index the chain')
            ok = True
        except Exception:
            ok = False
        l = docker('logs', 'fulcrum', check=False)
        check(f'Fulcrum indexes all {h} blocks and logs "{line}" (the line its progress tap reads)', ok,
              (l.stdout + l.stderr)[-1200:])
    finally:
        docker('rm', '-f', 'fulcrum', check=False)

    print('node dashboard on this node', flush=True)
    try:
        docker('run', '-d', '--name', 'dash', '--network', NET, '-p', '127.0.0.1::3000',
               '-e', 'PORT=3000', '-e', 'RPC_HOST=bchn-new', '-e', f'RPC_PORT={RPC_PORT}',
               '-e', f'RPC_USER={RPC_USER}', '-e', f'RPC_PASS={RPC_PASS}', '-e', 'APP_PASSWORD=' + 'c3' * 16,
               '-e', 'APP_VERSION=vtest', '-e', 'TOR_IP=127.0.0.1', '-e', 'PUBLIC_HOST=umbrel.local', DASH_IMAGE)
        dport = int(docker('port', 'dash', '3000/tcp').stdout.strip().splitlines()[0].rsplit(':', 1)[1])
        def status():
            with urllib.request.urlopen(f'http://127.0.0.1:{dport}/api/status', timeout=30) as r:
                j = json.loads(r.read())
            return j if j.get('ready') else None
        st = wait(status, 120, 'the dashboard status')
        h = rpc(node_port, 'getblockcount')
        check('dashboard: reports the node online', st['node']['online'] is True)
        check(f'dashboard: shows BCHN {want_version}', want_version in (st['node'].get('subversion') or ''), st['node'])
        check('dashboard: shows the chain height', st['chain'].get('blocks') == h, st.get('chain'))
        check('dashboard: sees the ZMQ publisher', any('hashblock' in (z.get('type') or '') for z in (st.get('zmq') or [])), st.get('zmq'))
    finally:
        docker('rm', '-f', 'dash', check=False)
        cleanup()

docker('network', 'rm', NET, check=False)
print()
print(f'{sum(results)}/{len(results)} checks passed')
sys.exit(0 if results and all(results) else 1)
