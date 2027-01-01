#!/usr/bin/env python3
"""The Explorer's server comes back at another address, or isn't there yet (3.22.3).

Docker starts a container again whose program ended by itself, and gives it the lowest address that is free by then: another
one than before, as soon as some other app's container has gone meanwhile. The Explorer's web server (nginx) had looked its
neighbour's name up once, when it started, and went on asking at the old address, so that no page got an answer any more until
somebody restarted the whole app. It also didn't start at all while it couldn't look a name up: bchexplorer.cash, which stands
in its settings, on an Umbrel without internet.

This starts the front end as the compose file does, on a network without internet, with a stand-in for its server, which then
crashes while another container goes.

    python3 tests/explorer/test_moved.py --backend IMAGE --frontend IMAGE      (the backend's image only for its Node)
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument('--backend', required=True)
ap.add_argument('--frontend', required=True)
args = ap.parse_args()
NET, API, WEB, OTHER = 'explorer-moved', 'mv-bch-explorer_api_1', 'mv-bch-explorer_web_1', 'mv-other'      # (names as Umbrel makes them)
results = []
SERVER = r"""const s = require('http').createServer((q, r) => { let n = 0; q.on('data', (c) => { n += c.length; }); q.on('end', () => r.end(JSON.stringify({ url: q.url, method: q.method, n }))); });
s.on('upgrade', (q, k) => k.end('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nX-Asked: ' + q.url + '\r\n\r\n')); s.listen(8999);"""


def check(name, cond, detail=''):
    results.append(bool(cond))
    print(('ok   ' if cond else 'FAIL ') + name + ('' if cond or detail == '' else '  -> ' + str(detail)[:600]), flush=True)


def sh(*cmd):
    r = subprocess.run(list(cmd), capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f'{" ".join(cmd[:6])}... exited {r.returncode}: {r.stderr[-600:]}')
    return r.stdout.strip()


def ip(name):
    return sh('docker', 'inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', name)


def ask(path, data=None):
    """→ (status, text); status 0 when nothing answers"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(urllib.request.Request(f'http://{ip(WEB)}:8080{path}', data=data), timeout=6) as r:
            return r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.code, ''
    except OSError:
        return 0, ''


def server(path, data=None):
    """→ what the server got to see, or None"""
    try:
        return json.loads(ask(path, data)[1])
    except ValueError:
        return None


def live(path):
    """the address a WebSocket was asked for at, as the server got to see it"""
    try:
        with socket.create_connection((ip(WEB), 8080), timeout=6) as s:
            s.sendall(f'GET {path} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n'.encode())
            head = s.recv(4096).decode('latin-1')
        return next((x.split(': ', 1)[1] for x in head.split('\r\n') if x.lower().startswith('x-asked:')), head[:80])
    except OSError as e:
        return str(e)


def until(what, seconds):
    t0 = time.time()
    while time.time() - t0 < seconds:
        if what():
            return True
        time.sleep(1)
    return False


def start(name, image, *cmd, opts=()):
    sh('docker', 'run', '-d', '--name', name, '--network', NET, '--restart', 'on-failure', '--user', '1000:1000', *opts, image, *cmd)


try:
    subprocess.run(['docker', 'rm', '-f', API, WEB, OTHER], capture_output=True)
    subprocess.run(['docker', 'network', 'rm', NET], capture_output=True)
    sh('docker', 'network', 'create', '--internal', NET)                     # no way out: no name of the internet is known in there
    node = ('--entrypoint', 'node')
    start(OTHER, args.backend, '-e', 'setInterval(() => {}, 1e6)', opts=node)            # another app of the same Umbrel
    start(WEB, args.frontend, 'nginx', '-g', 'daemon off;', opts=('-e', 'FRONTEND_HTTP_PORT=8080', '-e', f'BACKEND_MAINNET_HTTP_HOST={API}', '-e', 'BACKEND_MAINNET_HTTP_PORT=8999', '-e', 'MAINNET_ENABLED=true'))
    check('without internet, and before its server is there, the page comes up', until(lambda: ask('/')[0] == 200, 30), subprocess.run(['docker', 'logs', '--tail', '5', WEB], capture_output=True, text=True).stderr)
    check('  on the first try', sh('docker', 'inspect', '-f', '{{.RestartCount}}', WEB) == '0', sh('docker', 'inspect', '-f', '{{.RestartCount}}', WEB))
    start(API, args.backend, '-e', SERVER, opts=node)
    check('once its server is there, it answers', until(lambda: server('/api/v1/blocks'), 30))
    for asked, got in (('/api/v1/blocks/5?x=a%20b', '/api/v1/blocks/5?x=a%20b'), ('/api/tx/abc', '/api/v1/tx/abc'), ('/api/block-height/1', '/api/v1/block-height/1'), ('/chipnet/api/v1/blocks', '/api/v1/blocks'), ('/testnet4/api/mempool', '/api/v1/mempool')):
        has = server(asked)
        check(f'{asked}: asked for as before', has and has['url'] == got, has)
    has = server('/api/tx', data=b'0' * 200000)
    check('a transaction of 200 KB that somebody sends', has and (has['url'], has['method'], has['n']) == ('/api/v1/tx', 'POST', 200000), has)
    for asked in ('/api/v1/ws', '/ws', '/chipnet/api/v1/ws'):
        check(f'{asked}: the live connection', live(asked) in ('/', '/api/v1/ws'), live(asked))
    check('the maintenance addresses stay closed', ask('/api/v1/internal/x')[0] == 403, ask('/api/v1/internal/x'))

    was = ip(API)
    sh('docker', 'rm', '-f', OTHER)
    sh(*([] if os.geteuid() == 0 else ['sudo', '-n']), 'kill', '-9', sh('docker', 'inspect', '-f', '{{.State.Pid}}', API))      # its program ends by itself. (`docker kill` would count as stopped by hand)
    back = until(lambda: sh('docker', 'inspect', '-f', '{{.RestartCount}} {{.State.Running}}', API) == '1 true' and ip(API), 30)
    check('the server crashed, and is back at another address', back and ip(API) != was, (was, ip(API)))
    check('the page finds it there', until(lambda: server('/api/v1/blocks'), 40), ask('/api/v1/blocks'))
    check('the live connection, too', live('/api/v1/ws') in ('/', '/api/v1/ws'), live('/api/v1/ws'))
finally:
    if not results or not all(results):
        r = subprocess.run(['docker', 'logs', '--tail', '12', WEB], capture_output=True, text=True)
        print(f'--- {WEB}\n{(r.stdout + r.stderr)[-2000:]}')
    subprocess.run(['docker', 'rm', '-f', API, WEB, OTHER], capture_output=True)
    subprocess.run(['docker', 'network', 'rm', NET], capture_output=True)

print(f'\n{sum(results)}/{len(results)} checks passed', flush=True)
sys.exit(0 if results and all(results) else 1)
