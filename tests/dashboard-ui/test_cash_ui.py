#!/usr/bin/env python3
"""LoneStrike Cash dashboard, in a real browser (1.4.82).

    pip install playwright && python3 tests/dashboard-ui/test_cash_ui.py [--chrome PATH]

Serves sslabs-solostrike-cash/dashboard/public and answers its API calls with
the status a NerdQAxe on the SV2 pool really reported (34 rejects: 10
difficulty-too-low, 12 stale-share since the pool started). The page is opened
as http://cash.lonestrike.test, a name Chrome maps to 127.0.0.1 but does not
treat as secure, so copies take the plain-http path most Umbrel users get.

Checks:
  * tapping an SV2 miner's reject count shows the pool's reasons, and tapping
    again hides them;
  * the SV2 URL carries the authority key (host:port/key, for Braiins OS);
  * Copy over plain http puts the whole text on the clipboard (read back from a
    secure page) and says Copied;
  * when the browser refuses the copy, the button does not say Copied and the
    whole text opens in a box to copy by hand.
"""
import argparse
import functools
import http.server
import json
import os
import socketserver
import sys
import threading

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PUBLIC = os.environ.get('CASH_PUBLIC') or os.path.join(ROOT, 'sslabs-solostrike-cash', 'dashboard', 'public')
KEY = '9bZBweHhn6px2Quf1hADVUTrWxX65vtRBweWHP66kfkKGFTQRHs'
HOST = 'cash.lonestrike.test'

STATUS = {
    'poolUp': True, 'nodeUp': True, 'hashrate': {'val': '5.33', 'unit': 'TH/s'},
    'workers': 1, 'users': 1, 'accepted': 18495708833, 'rejected': 163318050,
    'bestShare': 17750155523.59759, 'blocks': 0, 'netDiff': 589539738402.9467,
    'height': 981187, 'chain': 'main', 'stratum': 'stratum+tcp://umbrel.local:3335',
    'workerList': [{
        'name': 'white1', 'proto': 'SV2', 'conns': 1, 'declared': 5292816300000,
        'accepted': 46902, 'rejected': 34,
        'rejectReasons': {'difficulty-too-low': 10, 'stale-share': 12},
        'hashrate': '5.33 TH/s',
        'hs': {'1m': 6.47e12, '5m': 5.79e12, '1h': 5.23e12, '1d': 5.53e12},
        'trend': [5.16e12, 6.54e12, 4.50e12, 6.31e12, 6.47e12], 'hsSource': 'pool',
        'idle': False, 'best': 447542060.5576916, 'last': 1796933493,
        'firstSeen': 1796783793, 'uptime': 149700,
    }],
    'version': 'v1.4.82', 'address': 'qqtestaddressqqqqqqqqqqqqqqqqqqqqqqqqqqqq',
    'blockList': [], 'diff': {'min': 1, 'start': 8000, 'max': 0},
    'roundShares': 18476273728.424347, 'poolHs': 5329265208893.898,
    'poolHs1h': 5230840181057.454, 'logShares': False,
    'sv2': {'enabled': True, 'workers': 1, 'xn': 16, 'hashrate': '5.33 TH/s',
            'accepted': 46823, 'rejected': 34, 'best': 447542060.5576916},
}
SV2 = {'ok': True, 'enabled': True, 'endpoint': 'umbrel.local:33333', 'authorityPub': KEY,
       'address': 'bitcoincash:qqtestaddressqqqqqqqqqqqqqqqqqqqqqqqqqqqq', 'savedSpm': 18,
       'savedXn': 16, 'activeXn': 16, 'workerTtlMin': 60}
API = {'/api/status': STATUS, '/api/sv2': SV2, '/api/auth': {'source': 'umbrel'},
       '/api/electricity': {'ok': True}, '/api/logshares': {'ok': True, 'on': False}}

failures = []


def check(name, ok, detail=''):
    print(('  ok   ' if ok else '  FAIL ') + name + ('' if ok else f'  [{detail}]'))
    if not ok:
        failures.append(name)


def serve():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = socketserver.TCPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=PUBLIC))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--chrome', default=os.environ.get('CHROME_PATH', '/usr/bin/google-chrome'))
    args = ap.parse_args()
    srv, port = serve()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.chrome, headless=True,
                                    args=[f'--host-resolver-rules=MAP {HOST} 127.0.0.1',
                                          '--disable-background-networking', '--disable-component-update',
                                          '--disable-sync', '--no-first-run'])
        ctx = browser.new_context(viewport={'width': 390, 'height': 844})
        ctx.grant_permissions(['clipboard-read', 'clipboard-write'], origin=f'http://127.0.0.1:{port}')

        def route(r):
            path = r.request.url.split(f':{port}', 1)[-1].split('?')[0]
            if r.request.method == 'GET' and path in API:
                return r.fulfill(status=200, content_type='application/json', body=json.dumps(API[path]))
            return r.fulfill(status=404, content_type='application/json', body='{}')
        ctx.route('**/api/**', route)

        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(f'http://{HOST}:{port}/')
        page.wait_for_selector('#workersTable .wr')
        check('the page is a plain-http (not secure) page', page.evaluate('window.isSecureContext') is False)

        def run(fn):
            try:
                fn()
            except Exception as e:  # a missing element ends that section, not the run
                check(fn.__name__ + ' ran to the end', False, str(e).splitlines()[0][:120])

        def section0():
            rc = page.locator('#workersTable .rejc')
            check("white1's reject count is tappable", rc.count() == 1 and rc.inner_text().replace('\n', '') == '34r',
                  rc.all_inner_texts())
            check('no reasons before the tap', page.locator('#workersTable .wrej').count() == 0)
            rc.click()
            txt = page.locator('#workersTable .wrej').inner_text() if page.locator('#workersTable .wrej').count() else ''
            check('tapping shows the reasons, most first',
                  txt.startswith('Since the pool last started: stale-share 12 (came in after a new block, normal)')
                  and "difficulty-too-low 10 (below the miner's difficulty)" in txt, txt)
            page.evaluate('render(window.__lastStatus)')
            check('the reasons stay open when the dashboard refreshes', page.locator('#workersTable .wrej').count() == 1)
            page.locator('#workersTable .rejc').click()
            check('tapping again hides them', page.locator('#workersTable .wrej').count() == 0)
        print('reject reasons')
        run(section0)
        def section1():
            page.wait_for_function("document.getElementById('sv2url').textContent.startsWith('stratum2+tcp://')")
            url = page.locator('#sv2url').inner_text()
            check('the SV2 URL carries the authority key', url == f'stratum2+tcp://umbrel.local:33333/{KEY}', url)
        print('SV2 URL')
        run(section1)
        def section2():
            url = page.locator('#sv2url').inner_text()
            btn = page.locator('button.copy[data-c="sv2url"]')
            btn.click()
            page.wait_for_timeout(150)
            check('the button says Copied', btn.text_content() == 'Copied', btn.text_content())
            reader = ctx.new_page()
            reader.goto(f'http://127.0.0.1:{port}/manifest.webmanifest')
            clip = reader.evaluate('navigator.clipboard.readText()')
            check('the whole URL, key included, is on the clipboard', clip == url and url.endswith('/' + KEY), clip)
            page.wait_for_timeout(1300)
            check('the label comes back', btn.text_content() == 'Copy', btn.text_content())
        print('Copy over plain http')
        run(section2)
        def section3():
            dialogs = []

            def on_dialog(d):
                dialogs.append((d.type, d.message, d.default_value))
                d.dismiss()
            page.on('dialog', on_dialog)
            page.evaluate("document.execCommand = () => false")
            keybtn = page.locator('button.copy[data-c="sv2pub"]')
            keybtn.click()
            page.wait_for_timeout(300)
            check('the button does not say Copied', keybtn.text_content() == 'Copy', keybtn.text_content())
            check('the whole key opens in a box to copy by hand',
                  dialogs == [('prompt', 'Copy this', KEY)], dialogs)
        print('a refused copy')
        run(section3)
        check('no page errors', not errors, errors)
        browser.close()
    srv.shutdown()
    print(f'\n{"FAILED: " + ", ".join(failures) if failures else "all checks passed"}')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
