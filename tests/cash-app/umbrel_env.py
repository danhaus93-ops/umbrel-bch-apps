"""What umbrelOS hands an app's docker-compose.yml, for the tests.

Before it runs an app, umbrelOS sources, in one bash shell, the exports.sh of
each app the app depends on (the one chosen for each dependency, or the
dependency itself when none was chosen), then the app's own (legacy-compat
app-script, source_app). Each file is read from that app's own folder, so a
dependency that isn't installed adds nothing. derive_entropy is umbrelOS's: an
HMAC-SHA256 of the name, keyed with the Umbrel's seed (a test seed here).
"""
import hashlib, hmac, os, subprocess

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
SEED = 'lonestrike-e2e-umbrel-seed-0123456789abcdef'

# the apps' exports.sh files
LS_NODE = os.path.join(REPO, 'sslabs-bitcoin-cash-node', 'exports.sh')       # LoneStrike Labs' node
STORE_NODE = os.path.join(REPO, 'tests', 'cash-app', 'fixtures', 'bitcoin-cash-node-exports.sh')  # the App Store's
CASH = os.path.join(REPO, 'sslabs-solostrike-cash', 'exports.sh')

DERIVE = 'derive_entropy() { printf "%s" "$1" | openssl dgst -sha256 -hmac "$UMBREL_TEST_SEED" | sed "s/^.* //"; }'


def derive(name):
    """umbrelOS's derive_entropy(name), on the test seed"""
    return hmac.new(SEED.encode(), name.encode(), hashlib.sha256).hexdigest()


def sourced(*exports_files):
    """The APP_* settings after sourcing these exports.sh files in this order,
    under umbrelOS's set -euo pipefail. A file that doesn't exist is skipped,
    as umbrelOS skips a dependency that isn't installed."""
    script = ('set -euo pipefail; ' + DERIVE + '; '
              'for f in "$@"; do [ ! -f "$f" ] || . "$f"; done; env -0')
    r = subprocess.run(['bash', '-c', script, 'umbrel-env', *exports_files], capture_output=True,
                       env={'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'UMBREL_TEST_SEED': SEED})
    if r.returncode:
        raise RuntimeError(f'sourcing {exports_files} failed: {r.stderr.decode(errors="replace")[-500:]}')
    env = dict(kv.split('=', 1) for kv in r.stdout.decode().split('\0') if '=' in kv)
    return {k: v for k, v in env.items() if k.startswith('APP_')}
