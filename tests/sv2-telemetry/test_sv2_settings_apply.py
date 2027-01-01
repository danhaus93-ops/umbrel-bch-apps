#!/usr/bin/env python3
"""1.5.57: what is saved for the SV2 pool counts within seconds (sv2/pool/sv2-helpers/entrypoint.sh).

pool_sv2 reads its config once, as it starts. Through 1.5.56 the entrypoint made
that config once, too: a new payout address counted only after the app had been
restarted, and a block found in between would have paid the old one. Gavin, with a
new address in the Pool menu: "This should change when it is entered/updated
through the pool setting menu???"

The real entrypoint runs here, with stand-ins for the programs of its image: a
pool that writes down the config it was started with and runs until it is stopped.
Python 3 stdlib and sh only.
"""
import os, re, signal, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
HELPERS = os.path.join(HERE, '..', '..', 'sv2', 'pool', 'sv2-helpers')
ROOT = tempfile.mkdtemp(prefix='sv2-set-')
DATA, BIN = os.path.join(ROOT, 'data'), os.path.join(ROOT, 'bin')
# two addresses of the cash address specification's own examples, and the first with its prefix
A, B = 'qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6a', 'qr95sy3j9xwd2ap32xkykttr4cvcu7as4y0qverfuy'
fails = []


def check(name, good, seen=''):
    print(('  ok   ' if good else '  FAIL ') + name + ('' if good else f'  -> {str(seen)[:700]}'), flush=True)
    if not good:
        fails.append(name)


def script(name, text):
    f = os.path.join(BIN, name)
    with open(f, 'w') as h:
        h.write(text)
    os.chmod(f, 0o755)


def save(name, text):
    """as the dashboard writes them: in place, or the file is taken away"""
    f = os.path.join(DATA, name)
    if text is None:
        os.unlink(f)
    else:
        with open(f, 'w') as h:
            h.write(text)


for d in (DATA, BIN):
    os.makedirs(d)
script('sri-keygen', '#!/bin/sh\necho PUB=9bPub; echo PRV=9bPrv\n')
script('sv2-certificate', '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = --toml ] && echo x > "$2"; shift; done\n')
script('noise-tp-shim', '#!/bin/sh\nexec sleep 1000\n')
script('pool_sv2', f"""#!/bin/sh
{{ echo "== $$ $SV2_EXTRANONCE2_BYTES"; cat "$2"; }} >> {ROOT}/runs
echo "pool_sv2: up"
exec sleep 1000
""")
src = open(os.path.join(HELPERS, 'entrypoint.sh')).read()
for a, b in (('/tmp/', f'{ROOT}/'), ('DATA=/data', f'DATA={DATA}'), ('/app/pool-config', f'{HELPERS}/pool-config'), ('/usr/local/bin/addr_to_script.py', f'{HELPERS}/addr_to_script.py'),
             ('/usr/local/bin/', f'{BIN}/')):
    assert a in src, a
    src = src.replace(a, b)
script('entrypoint.sh', src)


def runs():
    try:
        text = open(os.path.join(ROOT, 'runs')).read()
    except OSError:
        return []
    return [{'pid': int(r.split()[0]), 'xn': r.split()[1], 'pays': (re.search(r'raw\((\w+)\)', r) or [0, ''])[1],
             'spm': (re.search(r'^shares_per_minute = ([\d.]+)', r, re.M) or [0, ''])[1]} for r in text.split('== ')[1:]]


def alive(pid):
    try:
        os.kill(pid, 0)
        return 'sleep' in open(f'/proc/{pid}/cmdline').read()
    except OSError:
        return False


def until(what, secs=25):
    t = time.time()
    while time.time() - t < secs:
        if what():
            return round(time.time() - t, 1)
        time.sleep(0.2)
    return None


def pays(addr):
    return subprocess.run([sys.executable, os.path.join(HELPERS, 'addr_to_script.py'), addr], capture_output=True, text=True).stdout.strip()


log = open(os.path.join(ROOT, 'out'), 'w')
ep = subprocess.Popen(['sh', os.path.join(BIN, 'entrypoint.sh')], stdout=log, stderr=subprocess.STDOUT, env={**os.environ, 'PAYOUT_ADDRESS': ''}, start_new_session=True)
said = lambda: open(os.path.join(ROOT, 'out')).read()
try:
    check('without an address it waits, and says so', until(lambda: 'SV2 idle: waiting for payout address' in said(), 15) is not None and not runs(), said())
    save('payout_address', A)
    check('the first address starts it', until(lambda: len(runs()) == 1) is not None and runs()[0]['pays'] == pays(A) and pays(A), (runs(), said()))
    time.sleep(8)
    check('nothing saved: it is left alone', len(runs()) == 1 and alive(runs()[0]['pid']), runs())
    save('payout_address', B)
    t = until(lambda: len(runs()) == 2)
    check(f'another address: it starts again with that one (after {t} s)', t is not None and t < 15 and runs()[1]['pays'] == pays(B) != pays(A), (runs(), said()))
    check('  and the old one has stopped', until(lambda: not alive(runs()[0]['pid']), 5) is not None and alive(runs()[1]['pid']), runs())
    save('payout_address', 'qr95sy3j9xwd2ap32xkykttr4cvcu7as4y0qverfuX')
    time.sleep(12)
    check('an address that cannot be paid changes nothing', len(runs()) == 2 and alive(runs()[1]['pid']), (runs(), said()))
    os.kill(runs()[1]['pid'], signal.SIGKILL)
    check('  and when the pool stops by itself then, it comes back with the last good one', until(lambda: len(runs()) == 3) is not None and runs()[2]['pays'] == pays(B), (runs(), said()))
    save('payout_address', B)
    time.sleep(8)
    check('the same address again: nothing to do', len(runs()) == 3, runs())
    save('shares_per_minute', '25')
    save('extranonce2_bytes', '8')
    check('shares per minute and extranonce2 bytes count as well, with one restart', until(lambda: len(runs()) == 4) is not None and (runs()[3]['spm'], runs()[3]['xn'], runs()[3]['pays']) == ('25', '8', pays(B)), (runs(), said()))
    time.sleep(8)
    check('  (one, not two)', len(runs()) == 4, runs())
    save('payout_address', None)
    check('SV2 switched off: the pool stops', until(lambda: not alive(runs()[3]['pid'])) is not None, said())
    time.sleep(8)
    check('  and stays stopped', len(runs()) == 4 and said().rstrip().endswith('dashboard toggle or PAYOUT_ADDRESS env)'), said()[-600:])
    save('payout_address', A)
    check('on again: it starts with the address', until(lambda: len(runs()) == 5) is not None and runs()[4]['pays'] == pays(A), (runs(), said()))
    plog = open(os.path.join(DATA, 'pool_sv2.log')).read()
    check("the log has each start and stop in the dashboard's words, and what the pool says",
          plog.count('[entrypoint] starting pool_sv2') == 5 and plog.count('[entrypoint] pool_sv2 stopped') == 4 and plog.count('pool_sv2: up') == 5, plog)
finally:
    os.killpg(ep.pid, signal.SIGKILL)
print(f'\n{len(fails)} failed' if fails else '\nall settings checks passed')
sys.exit(1 if fails else 0)
