#!/usr/bin/env python3
"""1.5.49: the certificate the SV2 pool shows its miners (sv2/pool/sv2-helpers/entrypoint.sh).

Since sv2-apps 0.10 the pool reads a static key and a certificate over it from a
file before every handshake, and the entrypoint makes that file with the
authority key the install has had since its first start:

  - it is good for a day back (a miner whose clock is behind) and 30 days ahead
  - a new one takes the place of the last one in one step, and one that could not
    be made leaves the last one where it is
  - the authority's secret key goes to the tool in its environment, never on its
    command line or into the pool's settings
  - it is renewed while the pool runs, long before it ends

Runs the script's own function, its paths moved into a scratch folder, with a
stand-in for SRI's tool; tests/sv2-pool runs the real one.
"""
import os, re, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
HELPERS = os.path.join(HERE, '..', '..', 'sv2', 'pool', 'sv2-helpers')
SRC = open(os.path.join(HELPERS, 'entrypoint.sh')).read()
CFG = open(os.path.join(HELPERS, 'pool-config.template.toml')).read()
FAILURES = []


def check(name, cond, detail=''):
    print(('PASS  ' if cond else 'FAIL  ') + name + ('' if cond else f': {detail}'))
    if not cond:
        FAILURES.append(name)


m = re.search(r'^issue_certificate\(\) \{\n.*?^\}\n', SRC, re.S | re.M)
if not m:
    raise SystemExit('issue_certificate() not found in entrypoint.sh')
root = tempfile.mkdtemp(prefix='sv2cert-')
tool = os.path.join(root, 'sv2-certificate')
with open(tool, 'w') as f:
    # writes what it was called with, as a new file only (the real one never overwrites)
    f.write('#!/bin/sh\n[ -f "' + root + '/broken" ] && exit 1\necho "$*" >> "' + root + '/calls"\n'
            'for a; do last=$a; done\n[ -e "$last" ] && exit 1\n'
            'echo "$SV2_AUTHORITY_SECRET_KEY $*" > "$last"\n')
os.chmod(tool, 0o755)
FUNC = m.group(0).replace('/usr/local/bin/sv2-certificate', tool)
KEY = os.path.join(root, 'static.toml')


def issue(tail=''):
    r = subprocess.run(['/bin/sh', '-c', f'set -e\nKEYDIR="{root}"\nPRV=geheim\nSTATIC_KEY="{KEY}"\n{FUNC}\nissue_certificate\n{tail}'],
                       capture_output=True, text=True)
    return r


print("the certificate of the SV2 pool:")
r = issue()
text = open(KEY).read() if os.path.exists(KEY) else ''
check('the file is made', r.returncode == 0 and text.startswith('geheim '), (r.returncode, r.stdout, r.stderr))
a = text.split()
since, span = (int(a[a.index('--valid-from') + 1]), int(a[a.index('--valid-for') + 1])) if '--valid-from' in a else (0, 0)
check('it counts from a day back', abs(time.time() - 86400 - since) < 30, since)
check('and to 30 days ahead', abs(since + span - time.time() - 30 * 86400) < 30, span)
check('the secret key is not on the command line', 'geheim' not in open(os.path.join(root, 'calls')).read())
check('nothing is left over', sorted(os.listdir(root)) == ['calls', 'static.toml', 'sv2-certificate'], os.listdir(root))

with open(os.path.join(root, 'static-new.toml'), 'w') as f:
    f.write('half a file, from a stop in the middle')
time.sleep(1.1)
r = issue()
check('a new one takes its place, over leftovers', r.returncode == 0 and open(KEY).read() not in ('', text), r.stdout + r.stderr)

last = open(KEY).read()
open(os.path.join(root, 'broken'), 'w').close()
r = issue('echo went-on')
check('one that could not be made: the last one stays, and the pool goes on',
      r.returncode == 0 and 'went-on' in r.stdout and 'WARNING' in r.stdout and open(KEY).read() == last, r.stdout + r.stderr)

print("the entrypoint and the pool's settings:")
loop = re.search(r'if \[ "\$MIN" -ge (\d+) \]; then MIN=0; issue_certificate; fi', SRC)
check('it is renewed while the pool runs, well within its 30 days', loop and 60 <= int(loop.group(1)) <= 7 * 1440 and 'while sleep 60; do' in SRC)
check('made before the shim and the pool start',
      SRC.index('\nissue_certificate\n') < SRC.index('noise-tp-shim &') < SRC.index('/usr/local/bin/pool_sv2 -c'))
check('and again before the pool starts, should it be missing', '[ -f "$STATIC_KEY" ] || issue_certificate' in SRC)
check('the shim gets the same file', 'export SHIM_AUTH_PUB="$PUB" SHIM_STATIC_KEY="$STATIC_KEY"' in SRC)
check("the pool's settings name the file, and no secret key",
      'active_static_key = "__STATIC_KEY__"' in CFG and 'secret' not in CFG and '__AUTH_PRV__' not in CFG + SRC)
check('the pool checks the bridge by the same authority key',
      re.search(r'\[template_provider_type\.Sv2Tp\][^\[]*public_key = "__AUTH_PUB__"', CFG) is not None)
check('the key of an install is made once and kept', 'if [ ! -f "$KEYDIR/authority.pub" ] || [ ! -f "$KEYDIR/authority.prv" ]; then' in SRC)

if FAILURES:
    print(f'\n{len(FAILURES)} FAILURE(S): {FAILURES}')
    sys.exit(1)
print('\nALL SV2 CERTIFICATE TESTS PASSED')
