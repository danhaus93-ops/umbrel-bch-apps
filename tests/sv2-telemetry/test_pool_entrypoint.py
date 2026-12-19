#!/usr/bin/env python3
"""1.5.11: the SV1 pool's supervisor (sslabs-solostrike-cash/pool/entrypoint.sh).

  - asicseer-pool's own log (<logdir>/asicseer-pool.log) grew without end, a
    line a second: past 64 MB it is moved to asicseer-pool.log.1 (one kept),
    and the pool, which opens its log afresh every minute, carries on in a new
    one
  - the reset after a block rewrote EVERY file under the logdir (that log, and
    every share log) with the pool stopped: now only the files the pool reads
    its bests back from -- each user's file, workers' and pool.status -- and
    the lifetime best (bestshare_alltime) is kept

Runs the script's own functions, its paths moved into a scratch folder.
"""
import os, re, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(HERE, '..', '..', 'sslabs-solostrike-cash', 'pool', 'entrypoint.sh')).read()
FAILURES = []


def check(name, cond, detail=''):
    print(('PASS  ' if cond else 'FAIL  ') + name + ('' if cond else f': {detail}'))
    if not cond:
        FAILURES.append(name)


def func(name):
    m = re.search(r'^' + name + r'\(\) \{\n.*?^\}\n', SRC, re.S | re.M)
    if not m:
        raise SystemExit(f'{name}() not found in entrypoint.sh')
    return m.group(0)


root = tempfile.mkdtemp(prefix='poolep-')


def moved(text):
    """the script's absolute /pool/... paths, under the scratch folder"""
    return re.sub(r'(?<![\w.])/pool/', P + '/', text)

P = os.path.join(root, 'pool')
for d in ('logs/users', 'logs/workers', 'logs/pool/blocks', 'logs/0e5a1c', 'config'):
    os.makedirs(os.path.join(P, d))
files = {
    'logs/users/qq': '{"bestshare": 123.5, "bestever": 456, "bestshare_alltime": 789, "worker": [{"bestshare": 12, "bestever": 34}]}',
    'logs/pool/pool.status': '{"runtime": 1}\n{"diff": "0.3", "accepted": 5, "bestshare": 9840000000.0, "bestshare_alltime": 1.47e10}\n',
    'logs/asicseer-pool.log': '[2026-12-19 15:04:05.250] Pool:{"bestshare": 999}\n',
    'logs/0e5a1c/0001.sharelog': '{"workername": "qq.rig", "sdiff": 7, "bestshare": 5}\n',
    'logs/pool/blocks/942150.confirmed': '{"height": 942150, "bestshare": 3}\n',
}
for rel, text in files.items():
    with open(os.path.join(P, rel), 'w') as f:
        f.write(text)
old = time.time() - 3600
for rel in ('logs/asicseer-pool.log', 'logs/0e5a1c/0001.sharelog', 'logs/pool/blocks/942150.confirmed'):
    os.utime(os.path.join(P, rel), (old, old))

script = ['set -uo pipefail', f'RESET_FILE={P}/config/reset_request', 'CUR_ADDR=qq',
          'stop_pool() { echo stopped >> "$TRACE"; }', 'start_pool() { echo started >> "$TRACE"; }',
          moved(func('rotate_log')), moved(func('do_reset')),
          f'POOL_LOG={P}/logs/asicseer-pool.log', 'do_reset all > /dev/null']
trace = os.path.join(root, 'trace')
r = subprocess.run(['bash', '-c', '\n'.join(script)], capture_output=True, text=True, env={**os.environ, 'TRACE': trace})
check('the reset ran', r.returncode == 0, r.stderr[-400:])
read = lambda rel: open(os.path.join(P, rel)).read()
check("a user's bests are zeroed (the worker's too)", '"bestshare": 0' in read('logs/users/qq') and '"bestever": 0' in read('logs/users/qq')
      and '"bestshare": 12' not in read('logs/users/qq'), read('logs/users/qq'))
check('...its lifetime best is kept', '"bestshare_alltime": 789' in read('logs/users/qq'), read('logs/users/qq'))
check("pool.status's best is zeroed, its lifetime best kept", '"bestshare": 0' in read('logs/pool/pool.status')
      and '1.47e10' in read('logs/pool/pool.status'), read('logs/pool/pool.status'))
for rel in ('logs/asicseer-pool.log', 'logs/0e5a1c/0001.sharelog', 'logs/pool/blocks/942150.confirmed'):
    st = os.stat(os.path.join(P, rel))
    check(f'{rel.split("/", 1)[1]} is not rewritten', read(rel) == files[rel] and abs(st.st_mtime - old) < 2, read(rel))
check('the pool was stopped for it and started again', open(trace).read().split() == ['stopped', 'started'], open(trace).read())

# rotation: a log past 64 MB moves aside; a smaller one stays
log = os.path.join(P, 'logs', 'asicseer-pool.log')
rot = ['set -uo pipefail', func('rotate_log'), f'POOL_LOG={log}', 'rotate_log']
r = subprocess.run(['bash', '-c', '\n'.join(rot)], capture_output=True, text=True)
check('a small log stays where it is', os.path.exists(log) and not os.path.exists(log + '.1'), r.stdout + r.stderr)
with open(log, 'r+b') as f:
    f.truncate(65 * 1024 * 1024)        # sparse: 65 MB on paper
r = subprocess.run(['bash', '-c', '\n'.join(rot)], capture_output=True, text=True)
check('past 64 MB it moves to asicseer-pool.log.1', not os.path.exists(log) and os.path.getsize(log + '.1') == 65 * 1024 * 1024,
      r.stdout + r.stderr)
check('...and says so in the pool\'s output', 'moved to' in r.stdout, r.stdout)
open(log, 'w').write('x' * 100)
with open(log, 'r+b') as f:
    f.truncate(70 * 1024 * 1024)
subprocess.run(['bash', '-c', '\n'.join(rot)], capture_output=True, text=True)
check('only one old log is kept (the next one replaces it)', os.path.getsize(log + '.1') == 70 * 1024 * 1024
      and not any(n.endswith('.2') for n in os.listdir(os.path.dirname(log))))
check('the supervisor loop rotates it', re.search(r'while true; do\n  sleep 5\n  rotate_log\n', SRC) is not None)

print(f"\n{'all SV1 pool supervisor checks passed' if not FAILURES else str(len(FAILURES)) + ' FAILED'}")
sys.exit(1 if FAILURES else 0)
