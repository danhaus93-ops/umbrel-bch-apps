#!/usr/bin/env python3
"""LoneStrike Cash's SV1 pool alone (asicseer-pool with this repo's patches) on
a regtest Bitcoin Cash Node: rentals and home miners on its one port
(rental_checks.py). The settings are the ones its entrypoint writes.

    python3 tests/cash-app/test_pool_rentals.py --pool /path/asicseer-pool --node /path/bitcoind

test_cash_app.py runs the same checks on the whole app, in its containers.
"""
import argparse, base64, json, os, re, shutil, signal, socket, subprocess, sys, tempfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rental_checks import rental_checks, Miner  # noqa: E402

SRC = open(os.path.join(HERE, '..', '..', 'sslabs-solostrike-cash', 'pool', 'entrypoint.sh')).read()
failures = []


def check(name, cond, detail=''):
    print(('ok   ' if cond else 'FAIL ') + name + ('' if cond else f'  [{detail}]'), flush=True)
    if not cond:
        failures.append(name)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pool', required=True)
    ap.add_argument('--node', required=True)
    a = ap.parse_args()
    root = tempfile.mkdtemp(prefix='poolrent-')
    procs = []
    try:
        rpc_port, port = free_port(), free_port()
        os.makedirs(f'{root}/node')
        procs.append(subprocess.Popen([a.node, '-regtest', f'-datadir={root}/node', f'-rpcport={rpc_port}', '-rpcuser=u', '-rpcpassword=p',
                                       '-listen=0', '-server=1', '-printtoconsole=0', '-fallbackfee=0.0001', '-allowunconnectedmining=1'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

        def rpc(method, *params):
            r = urllib.request.Request(f'http://127.0.0.1:{rpc_port}/', json.dumps({'id': 1, 'method': method, 'params': list(params)}).encode(),
                                       {'Authorization': 'Basic ' + base64.b64encode(b'u:p').decode(), 'Content-Type': 'application/json'})
            return json.load(urllib.request.urlopen(r, timeout=10))['result']
        for _ in range(120):
            try:
                rpc('getblockcount')
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        addr = rpc('getnewaddress')
        rpc('generatetoaddress', 2, addr)

        # write_conf() and the JSON it writes, straight from the entrypoint
        write_conf = re.search(r'^write_conf\(\) \{\n.*?^JSON\n\}\n', SRC, re.S | re.M).group(0)

        def run_pool(diff='', env=None):
            """the pool with the settings its own entrypoint writes"""
            P = tempfile.mkdtemp(prefix='pool-', dir=root)
            os.makedirs(f'{P}/config'); os.makedirs(f'{P}/logs')
            if diff:
                open(f'{P}/config/diff', 'w').write(diff)
            script = 'set -uo pipefail\n' + f'DIFF_FILE={P}/config/diff\n' + re.sub(r'(?<![\w.])/pool/', P + '/', write_conf) + f'\nwrite_conf "{addr}"\n'
            r = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                               env={**os.environ, 'RPC_HOST': '127.0.0.1', 'RPC_PORT': str(rpc_port), 'RPC_USER': 'u', 'RPC_PASS': 'p', **(env or {})})
            if r.returncode:
                raise SystemExit(r.stderr)
            conf = open(f'{P}/asicseer-pool.conf').read().replace('0.0.0.0:3333', f'127.0.0.1:{port}').replace('"/pool/logs"', f'"{P}/logs"')
            json.loads(conf)                                   # the entrypoint must write valid JSON
            open(f'{P}/asicseer-pool.conf', 'w').write(conf)
            sock = f'{P}/s'
            p = subprocess.Popen([a.pool, '-B', '-L', '-c', f'{P}/asicseer-pool.conf', '-s', sock], stdout=open(f'{P}/out', 'w'), stderr=subprocess.STDOUT)
            procs.append(p)
            for _ in range(80):
                try:
                    socket.create_connection(('127.0.0.1', port), timeout=1).close()
                    break
                except OSError:
                    if p.poll() is not None:
                        raise SystemExit('the pool stopped: ' + open(f'{P}/out').read()[-1500:])
                    time.sleep(0.25)
            time.sleep(1.5)                                    # its first work from the node
            return p, P

        def stop(p):
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()
            time.sleep(0.5)

        print('-- as installed')
        p, P = run_pool()
        rental_checks(check, addr, port=port)
        check('the pool is still running', p.poll() is None, open(f'{P}/out').read()[-600:])
        stop(p)

        print('-- the owner has set a highest difficulty of 100,000 and a start of 5,000')
        p, P = run_pool('1 5000 100000')
        m = Miner(f'{addr}.bitaxe', port=port); n = Miner(f'{addr}.x', agent='NiceHash/1.0.0', port=port); b = Miner(f'{addr}.braiins', port=port)
        check('a home miner starts at 5,000', m.at_first_job == 5000, m.log[:4])
        check('NiceHash still starts at 500,000', n.difficulties[:1] == [500000] and n.at_first_job == 500000, n.log[:4])
        check('a .braiins rental still starts at 500,000', b.at_first_job == 500000, b.log[:4])
        for x in (m, n, b):
            x.close()
        stop(p)

        print('-- the owner starts everyone at 2,000,000')
        p, P = run_pool('1 2000000 0')
        n = Miner(f'{addr}.x', agent='NiceHash/1.0.0', port=port)
        check('a rental starts there too, not lower', n.difficulties[:1] == [2000000] and n.at_first_job == 2000000, n.log[:4])
        n.close(); stop(p)

        print('-- RENTAL_DIFF=0')
        p, P = run_pool(env={'RENTAL_DIFF': '0'})
        n = Miner(f'{addr}.braiins', agent='NiceHash/1.0.0', port=port)
        check('off: a rental starts like everyone, as before 1.5.19', n.at_first_job == 42, n.log[:4])
        n.close(); stop(p)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        shutil.rmtree(root, ignore_errors=True)
    print(f'\n{len(failures)} failed' if failures else '\nall passed')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
