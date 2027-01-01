#!/usr/bin/env python3
"""End-to-end test of LoneStrike Cash's Stratum V2 pool on a regtest BCH chain.

Everything runs the way the app runs it, in docker, on one network:

  bitcoind (regtest)  <--RPC/ZMQ--  sv2-bridge  <--TDP--  [noise shim + pool_sv2]  <--SV2--  miners

  - node    the Bitcoin Cash Node image the Node app pins
  - bridge  the sv2-bridge image the Cash app pins, or --bridge-image (built from sv2/bridge)
  - pool    the image under test (--pool-image)
  - miners  SRI's CPU mining device on a standard channel, twice (named after a Bitcoin
            address, as a miner that came over from Bitcoin is, and in other letters),
            and SRI's translator on an extended channel with a small SV1 CPU miner
            (below) behind it, from the test kit image (--testkit-image:
            sv2/pool/Dockerfile, target testkit)

Regtest's network target is far easier than any share target, so every share a
miner sends is a block. The test checks that real blocks are made through both
channel kinds and the node accepts them, paying the pool's payout script with
the pool's tag; that the pool's monitoring API and log carry what the Cash
dashboard reads; and (unless --no-restart) that after the bridge restarts the
pool comes back by itself and blocks follow again.

Prints "ok"/"FAIL" per check and exits non-zero if any failed.
"""
import argparse, base64, datetime, hashlib, json, os, re, socket, subprocess, sys, tempfile
import time, urllib.error, urllib.request

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
NET = 'sv2e2e'
RPC_USER, RPC_PASS = 'e2e', 'e2e-pass'
TAG = 'LoneStrike Cash'
CONTAINERS = ('node', 'bridge', 'pool', 'miner-std', 'miner-name', 'miner-late', 'tproxy')
# 1.5.49: a miner that mined Bitcoin before still has its Bitcoin address as its name. SRI's pool
# takes that for a wish about the payout, and a bc1 address cannot be spent on Bitcoin Cash.
OLD_NAME = 'bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4.worker1'
OTHER_LETTERS = 'K\u00fcche.\u77ff\u673a'

ap = argparse.ArgumentParser()
ap.add_argument('--pool-image', required=True)
ap.add_argument('--testkit-image', required=True)
ap.add_argument('--bridge-image', help='default: the sv2-bridge image the Cash app pins')
ap.add_argument('--platform', default='linux/amd64')
ap.add_argument('--mine-secs', type=int, default=120)
ap.add_argument('--no-restart', action='store_true', help='skip the bridge-restart check (old pools)')
args = ap.parse_args()
PLAT = args.platform
SLOW = 1

failures = []


def check(name, cond, detail=''):
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond else f'  -- {detail}'), flush=True)
    if not cond:
        failures.append(name)


def sh(*cmd, check=True, timeout=900):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f'{" ".join(cmd)} -> {r.returncode}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}')
    return r


def docker(*a, **k):
    return sh('docker', *a, **k)


def wait(pred, timeout, what):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = pred()
            if v:
                return v
        except Exception as e:  # noqa: BLE001 -- retried until the deadline
            last = e
        time.sleep(1)
    raise RuntimeError(f'timed out waiting for {what}: {last}')


def compose_image(app, name):
    """The image an app's compose file pins for `name`: the builds users install."""
    with open(os.path.join(REPO, app, 'docker-compose.yml')) as f:
        for line in f:
            s = line.strip()
            if s.startswith('image:'):
                image = s.split('image:', 1)[1].strip()
                if image.split('@', 1)[0].rsplit(':', 1)[0] == name:
                    return image
    raise SystemExit(f'{name} is not pinned in {app}')


# ---- BCH helpers -------------------------------------------------------------
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'sv2', 'pool', 'sv2-helpers'))
import addr_to_script  # noqa: E402  (the pool's own address -> script code)


def cashaddr(prefix, hash160):
    data, acc, bits = [], 0, 0
    for b in bytes([0]) + hash160:                 # version 0: P2PKH, 160-bit hash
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


HASH160 = hashlib.sha256(b'lonestrike-e2e').digest()[:20]      # any 20 bytes make a P2PKH
PAYOUT = cashaddr('bchreg', HASH160)
PAYOUT_SCRIPT = addr_to_script.to_script(PAYOUT)
# 1.5.57: and another one, saved while the pool runs
PAYOUT2 = cashaddr('bchreg', hashlib.sha256(b'lonestrike-e2e-2').digest()[:20])


def rpc(port, method, params=None, timeout=60):
    req = urllib.request.Request(
        f'http://127.0.0.1:{port}/', data=json.dumps({'jsonrpc': '1.0', 'id': 1, 'method': method,
                                                       'params': params or []}).encode(),
        headers={'Authorization': 'Basic ' + base64.b64encode(f'{RPC_USER}:{RPC_PASS}'.encode()).decode(),
                 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as e:
        out = json.loads(e.read() or b'{}')
    if out.get('error'):
        raise RuntimeError(out['error'])
    return out['result']


def get_json(port, path, timeout=5):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=timeout) as r:
        return json.loads(r.read())


def host_port(name, port):
    return int(docker('port', name, f'{port}/tcp').stdout.strip().splitlines()[0].rsplit(':', 1)[1])


def logs(name):
    r = docker('logs', name, check=False)
    return r.stdout + r.stderr


from sv1_miner import Sv1Miner  # noqa: E402


# ---- the run -----------------------------------------------------------------
def cleanup():
    for c in CONTAINERS:
        docker('rm', '-f', c, check=False)
    docker('network', 'rm', NET, check=False)


def blocks_by_pool(port, since, script=PAYOUT_SCRIPT):
    """Blocks above `since` whose coinbase carries the pool's tag and pays its script."""
    out = []
    for h in range(since + 1, rpc(port, 'getblockcount') + 1):
        b = rpc(port, 'getblock', [rpc(port, 'getblockhash', [h]), 2])
        cb = b['tx'][0]
        tagged = TAG.encode().hex() in cb['vin'][0]['coinbase']
        pays = any(o['scriptPubKey']['hex'] == script for o in cb['vout'])
        out.append((h, tagged, pays))
    return out


def channels(mport):
    clients = []
    for off in range(0, 1000, 100):
        pg = get_json(mport, f'/api/v1/clients?limit=100&offset={off}')
        clients += pg.get('items') or []
        if len(pg.get('items') or []) < 100:
            break
    std, ext = [], []
    for c in clients:
        ch = get_json(mport, f"/api/v1/clients/{c['client_id']}/channels?limit=50")
        std += ch.get('standard_channels') or []
        ext += ch.get('extended_channels') or []
    return std, ext


def start_pool(data):
    docker('run', '-d', '--name', 'pool', '--network', NET, '--platform', PLAT, '-v', f'{data}:/data',
           '-p', '127.0.0.1::9090', '-e', 'PAYOUT_ADDRESS=', '-e', 'BRIDGE_ADDR=bridge:8443',
           args.pool_image)


def start_std(name, pub, user):
    docker('run', '-d', '--name', name, '--network', NET, '--platform', PLAT, args.testkit_image,
           'mining_device', '--address-pool', 'pool:33333', '--pubkey-pool', pub, '--id-user', user, '--cores', '1')


def shown_key(name):
    """the static key the pool showed this miner in the handshake (SRI's miner logs it)"""
    m = re.search(r'server static pubkey ([1-9A-HJ-NP-Za-km-z]+)', logs(name))
    return m and m.group(1)


def start_miners(pub, tproxy_cfg, pool_starts):
    # the pool binds its miner port only after it has its template provider, and SRI's
    # translator gives up after three quick connection attempts: wait for the pool first
    wait(lambda: logs('pool').count('Starting downstream server at') >= pool_starts, 180,
         'the pool to open its miner port')
    time.sleep(3)
    docker('rm', '-f', 'miner-std', 'miner-name', 'tproxy', check=False)
    start_std('miner-std', pub, OLD_NAME)
    start_std('miner-name', pub, OTHER_LETTERS)
    docker('run', '-d', '--name', 'tproxy', '--network', NET, '--platform', PLAT, '-p', '127.0.0.1::34255',
           '-v', f'{tproxy_cfg}:/cfg/tproxy.toml:ro', args.testkit_image, 'translator_sv2', '-c', '/cfg/tproxy.toml')
    for _ in range(5):                    # still too early: start it again (it keeps its config)
        time.sleep(5)
        if docker('inspect', '-f', '{{.State.Running}}', 'tproxy').stdout.strip() == 'true':
            break
        print('  the translator stopped (pool not ready yet); starting it again', flush=True)
        docker('start', 'tproxy')
    tport = host_port('tproxy', 34255)

    def listening():
        with socket.create_connection(('127.0.0.1', tport), timeout=2):
            return True
    wait(listening, 120, 'the translator to listen')
    miner = Sv1Miner(tport, 'e2e-ext.sv1worker')
    miner.start()
    try:
        wait(lambda: miner.job is not None, 90, 'work for the SV1 miner')
    except RuntimeError as e:
        print(f'  {e}\n---- tproxy\n' + '\n'.join(logs('tproxy').splitlines()[-30:]), flush=True)
    return miner


def main():
    node_image = compose_image('sslabs-bitcoin-cash-node', 'ghcr.io/danhaus93-ops/bitcoin-cash-node')
    bridge_image = args.bridge_image or compose_image('sslabs-solostrike-cash', 'ghcr.io/danhaus93-ops/bchn-sv2-bridge')
    print(f'pool under test: {args.pool_image}\nnode:   {node_image}\nbridge: {bridge_image}\n'
          f'payout: {PAYOUT} (script {PAYOUT_SCRIPT})\nplatform: {PLAT}', flush=True)
    cleanup()
    docker('network', 'create', NET)
    tmp = tempfile.mkdtemp(prefix='sv2e2e-')
    nodedir, data = os.path.join(tmp, 'node'), os.path.join(tmp, 'sv2')
    for d in (nodedir, data):
        os.makedirs(d)
        os.chmod(d, 0o777)
    with open(os.path.join(data, 'shares_per_minute'), 'w') as f:
        f.write('6')
    with open(os.path.join(data, 'payout_address'), 'w') as f:      # as the dashboard saves it
        f.write(PAYOUT)

    # node: regtest, no peers, so it is told it may mine without them (test only)
    docker('run', '-d', '--name', 'node', '--network', NET, '--platform', PLAT, '--user', '1000:1000',
           '-p', '127.0.0.1::18443', '-v', f'{nodedir}:/data', '--entrypoint', 'bitcoind', node_image,
           '-regtest', '-datadir=/data', '-printtoconsole', '-server', '-rpcbind=0.0.0.0', '-rpcallowip=0.0.0.0/0',
           f'-rpcuser={RPC_USER}', f'-rpcpassword={RPC_PASS}', '-zmqpubhashblock=tcp://0.0.0.0:28332',
           '-allowunconnectedmining=1')
    nport = host_port('node', 18443)
    wait(lambda: rpc(nport, 'getblockcount') is not None, 300, 'the node RPC')
    rpc(nport, 'generatetoaddress', [1, PAYOUT])          # out of initial block download
    h0 = rpc(nport, 'getblockcount')

    docker('run', '-d', '--name', 'bridge', '--network', NET, '--platform', PLAT, '-v', f'{data}:/data',
           '-e', 'BCHN_RPC_URL=http://node:18443', '-e', f'BCHN_RPC_USER={RPC_USER}',
           '-e', f'BCHN_RPC_PASS={RPC_PASS}', '-e', 'TP_PORT=8443', '-e', 'SV2_DATA=/data',
           '-e', 'ZMQ_ADDR=tcp://node:28332', '-e', 'PYTHONUNBUFFERED=1', bridge_image)
    start_pool(data)
    mport = host_port('pool', 9090)
    print('waiting for the pool to start, connect to the bridge and get work', flush=True)
    wait(lambda: 'Noise handshake complete' in logs('pool'), 180, 'the shim handshake')
    pub = wait(lambda: open(os.path.join(data, 'keys', 'authority.pub')).read().strip(), 60, 'the pool key')
    wait(lambda: get_json(mport, '/api/v1/health') is not None, 120, 'the monitoring API')

    cfg = os.path.join(tmp, 'tproxy.toml')
    with open(cfg, 'w') as f:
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
shares_per_minute = 6.0
enable_vardiff = true
job_keepalive_interval_secs = 60
[[upstreams]]
address = "pool"
port = 33333
authority_pubkey = "{pub}"
user_identity = "e2e-ext"
''')
    miner = start_miners(pub, cfg, 1)
    print(f'mining for {args.mine_secs} s', flush=True)
    time.sleep(args.mine_secs)

    mined = blocks_by_pool(nport, h0)
    h1 = rpc(nport, 'getblockcount')
    std, ext = channels(mport)
    plog = logs('pool')
    print(f'  node height {h0} -> {h1}; SV1 miner: {miner.submitted} sent, {miner.accepted} accepted, '
          f'{miner.rejected} rejected {miner.errors[:3]}', flush=True)
    for c in std + ext:
        print('  channel', {k: c.get(k) for k in ('channel_id', 'user_identity', 'nominal_hashrate',
                                                  'shares_accepted', 'shares_rejected', 'shares_rejected_by_reason',
                                                  'blocks_found', 'share_work_sum', 'target_hex')}, flush=True)

    print('blocks', flush=True)
    check('the node accepted at least 3 blocks the pool made', len(mined) >= 3, mined)
    check("every new block carries the pool's tag in its coinbase", mined and all(t for _, t, _ in mined), mined)
    check('every new block pays the payout script', mined and all(p for _, _, p in mined), mined)
    print('standard channel (SRI mining device)', flush=True)
    check('it opened', len(std) >= 1, std)
    check('its shares were accepted', any((c.get('shares_accepted') or 0) > 0 for c in std), std)
    check('it found blocks', any((c.get('blocks_found') or 0) > 0 for c in std), std)
    # (whom they pay is checked above: every block, these included, pays the payout script)
    check('the miner named after a Bitcoin address found some of them',
          any(c.get('user_identity') == OLD_NAME and (c.get('blocks_found') or 0) > 0 for c in std), std)
    check('a miner may have any letters in its name',
          any(c.get('user_identity') == OTHER_LETTERS and (c.get('shares_accepted') or 0) > 0 for c in std),
          [c.get('user_identity') for c in std] + logs('miner-name').splitlines()[-5:])
    print('extended channel (SRI translator, SV1 miner behind it)', flush=True)
    check('it opened', len(ext) >= 1, ext)
    check('its shares were accepted', any((c.get('shares_accepted') or 0) > 0 for c in ext), ext)
    check('it found blocks', any((c.get('blocks_found') or 0) > 0 for c in ext), ext)
    check('the SV1 miner behind it had shares accepted', miner.accepted > 0, (miner.accepted, miner.errors[:3]))
    print('what the Cash dashboard reads', flush=True)
    fields = ('user_identity', 'nominal_hashrate', 'shares_accepted', 'shares_rejected', 'shares_rejected_by_reason',
              'best_diff', 'blocks_found', 'target_hex', 'expected_shares_per_minute', 'share_work_sum')
    check('every channel in the monitoring API has the fields it reads',
          std + ext and all(all(k in c for k in fields) for c in std + ext), std + ext)
    check('share_work_sum counts the work', all((c.get('share_work_sum') or 0) > 0 for c in std + ext), std + ext)
    # (on regtest every share is a block, so the pool logs no plain 'valid share' lines here; the
    # image build fails if that line's format ever changes -- see sv2/pool/Dockerfile)
    ts_re = re.compile(r'^(\d{4}-\d{2}-\d{2}T[0-9:.]+Z)', re.M)
    check('log lines start with the timestamp it parses', bool(ts_re.search(plog)))
    check("the pool log reports the blocks ('Block Found')", 'Block Found' in plog)
    check('no panic in the pool', 'panicked' not in plog and 'panic:' not in plog)
    # 1.5.6: each miner's IP with its downstream_id (patches/0004), which the
    # Cash engine reads to give an SV2 miner its IP and telemetry. Only a pool
    # built from this tree has it: the released one predates the patch.
    if args.pool_image.startswith('test/'):
        addr = re.findall(r'LoneStrike: downstream address[^\n]*?downstream_id[=:\s]+(\d+)[^\n]*?\bip(?:=|:\s+)"?(?:::ffff:)?([0-9a-fA-F.:]+)', plog)
        check('the pool logs each miner\'s IP with its downstream_id', len(addr) >= 2, addr[:4])
        check('the IPs are the test miners\' private ones', addr and all(re.match(r'^(10|172|192)\.', ip) for _, ip in addr), addr[:4])
        check('one IP per downstream_id', len({d for d, _ in addr}) == len(addr), addr[:6])
        # the dashboard names a channel by the downstream_id its open-success
        # line gives (SV2_RE_OPEN_OK2) and looks the IP up by that same id
        opened = sorted(set(re.findall(r'\(downstream_id[=:\s]+(\d+)\)[^\n]*?MiningChannelSuccess\(request_id[=:\s]+\d+,\s*channel_id[=:\s]+\d+', plog)))
        print(f'  downstream addresses {addr[:6]}; channels opened by downstream {opened}', flush=True)
        check('every miner that opened a channel has its IP, under the id the dashboard keys it by',
              bool(opened) and set(opened) <= {d for d, _ in addr}, (opened, addr[:6]))
    # 1.5.57: behind the first job of every block comes an ordinary one with the same work, within a second. A miner
    # that gets the first one wrong (TNA-OS does) worked for nothing until the next refresh, up to 30 s
    if (args.bridge_image or '').startswith('test/'):
        said = re.findall(r'^(\S+)Z [^\n]*?Received: (SetNewPrevHash|NewTemplate\(template_id: \d+, future_template: \w+)', plog, re.M)
        at = lambda t: datetime.datetime.fromisoformat(t[:26]).timestamp()
        behind = [(said[i + 1][1].endswith('false'), round(at(said[i + 1][0]) - at(t), 3)) for i, (t, w) in enumerate(said[:-1]) if w == 'SetNewPrevHash']
        print(f'  behind a new block: {behind[:8]}', flush=True)
        check('behind the first job of every block comes an ordinary one, at once', len(behind) >= 3 and all(f and d < 2 for f, d in behind), behind)
    # a solution on a tip that already moved is a race every pool loses sometimes; anything
    # else the node refuses (high-hash, bad merkle root, bad height...) is a broken block
    verdicts = re.findall(r'!! submitblock returned: (\S+)', logs('bridge'))
    bad = [v for v in verdicts if v not in ('bad-prevblk', 'inconclusive', 'duplicate', 'duplicate-inconclusive')]
    print(f'  node verdicts on stale solutions: {verdicts.count("bad-prevblk")} bad-prevblk', flush=True)
    check('the node refused no block for any other reason', not bad, bad)

    # 1.5.50: one confirmation for each share, not one for ten. (Here every share is a block, and the
    # pool confirms a block's share on its own anyway: so this reads the setting the pool runs with.)
    if args.pool_image.startswith('test/'):
        check('the pool confirms each share, not groups of ten', docker(
            'exec', 'pool', 'grep', '-cx', 'share_batch_size = 1', '/data/pool-config.toml', check=False).stdout.strip() == '1')

    if docker('exec', 'pool', 'test', '-x', '/usr/local/bin/sv2-certificate', check=False).returncode == 0:
        print('the certificate the pool shows its miners (since sv2-apps 0.10)', flush=True)
        check('the file with the static key is for root alone',
              docker('exec', 'pool', 'stat', '-c', '%a', '/data/keys/static.toml').stdout.strip() == '600')
        check("the pool's settings no longer hold the authority's secret key", docker(
            'exec', 'pool', 'sh', '-c', 'grep -cF "$(cat /data/keys/authority.prv)" /data/pool-config.toml',
            check=False).stdout.strip() == '0')
        # what the entrypoint does every day, with the pool running
        docker('exec', 'pool', 'sh', '-c', 'cd /data/keys && SV2_AUTHORITY_SECRET_KEY="$(cat authority.prv)" sv2-certificate'
               ' issue-certificate --valid-from "$(($(date +%s) - 86400))" --valid-for 2678400 --toml static-new.toml'
               ' > /dev/null && mv static-new.toml static.toml')
        start_std('miner-late', pub, 'e2e-late.worker1')
        wait(lambda: shown_key('miner-late'), 60, 'a miner to connect after the certificate was renewed')
        check('a new certificate counts at once, without a restart, and under the same pool key',
              shown_key('miner-std') and shown_key('miner-late') != shown_key('miner-std'),
              (shown_key('miner-std'), shown_key('miner-late')))
        docker('rm', '-f', 'miner-late', check=False)

    if not args.no_restart:
        print('the bridge restarts (as when the node or the app restarts)', flush=True)
        miner.stop.set()
        docker('restart', 'bridge')
        wait(lambda: logs('pool').count('pool_sv2 stopped; starting it again') >= 1, 180,
             'the pool to notice the bridge went away and restart itself')
        wait(lambda: logs('pool').count('Noise handshake complete') >= 2, 180, 'a new bridge session')
        check('the pool restarted itself and reconnected', True)
        check('the pool container kept running', docker('inspect', '-f', '{{.State.Running}}', 'pool')
              .stdout.strip() == 'true')
        h2 = rpc(nport, 'getblockcount')
        miner = start_miners(pub, cfg, 2)
        print('mining for 60 s after the restart', flush=True)
        time.sleep(60)
        after = blocks_by_pool(nport, h2)
        check('blocks are made again after the restart', len(after) >= 1, after)
        miner.stop.set()

    # 1.5.57: a payout address saved in the app counts within seconds. Until then the pool went on with the old one
    # until the app was restarted, and nothing said so
    if not args.no_restart and args.pool_image.startswith('test/'):
        print('another payout address is saved', flush=True)
        ups = logs('pool').count('Starting downstream server at')
        docker('exec', 'pool', 'sh', '-c', f'printf %s {PAYOUT2} > /data/payout_address')
        t = time.time()
        wait(lambda: logs('pool').count('[entrypoint] starting pool_sv2') >= 3, 90, 'the pool to start again with it')
        print(f'  after {time.time() - t:.0f} s', flush=True)
        miner = start_miners(pub, cfg, ups + 1)
        h3 = rpc(nport, 'getblockcount')
        time.sleep(60)
        script2 = addr_to_script.to_script(PAYOUT2)
        new, old = blocks_by_pool(nport, h3, script2), blocks_by_pool(nport, h3)
        check('it pays the new address, without a restart of the app', len([b for b in new if b[1]]) >= 1 and all(p for _, t, p in new if t), new)
        check('and the old one no more', not any(p for _, _, p in old), old)
        check('the pool container kept running', docker('inspect', '-f', '{{.State.Running}}', 'pool')
              .stdout.strip() == 'true')
        miner.stop.set()

    for name in ('pool', 'bridge', 'tproxy', 'miner-std'):
        tail = '\n'.join(logs(name).splitlines()[-25:])
        print(f'---- {name} (last lines)\n{tail}', flush=True)
    cleanup()
    print(f'\n{len(failures)} failed' if failures else '\nall checks passed', flush=True)
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        for name in CONTAINERS:
            print(f'---- {name}\n' + '\n'.join(logs(name).splitlines()[-60:]), flush=True)
        cleanup()
        raise
