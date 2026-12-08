#!/usr/bin/env python3
"""Every image a store app runs is pinned to one exact, tested build.

  - each image line in sslabs-*/docker-compose.yml is name:tag@sha256:<digest>,
    never a bare tag and never :latest (a moving tag lets a new build reach
    users without a version bump, the way Fulcrum's fast-sync removal did)
  - our own images match image-digests.json, i.e. what publish-digests.yml
    last built and verified (scripts/pin_images.py --check)
  - an image used by two services or apps is pinned the same everywhere
  - the node test runs the images the apps pin, not :latest

What only the registry can tell (multi-arch index, tag really published,
anonymous pull) is checked by scripts/verify_pins.py in verify-pins.yml.
"""
import glob, os, re, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PIN = re.compile(r'^(?P<name>[^\s@]+):(?P<tag>[^\s:@/]+)@(?P<digest>sha256:[0-9a-f]{64})$')
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


seen = {}
for path in sorted(glob.glob(os.path.join(REPO, 'sslabs-*', 'docker-compose.yml'))):
    app = os.path.basename(os.path.dirname(path))
    with open(path) as f:
        for n, line in enumerate(f, 1):
            m = re.match(r'^\s*image:\s*(\S+)', line)
            if not m:
                continue
            image = m.group(1)
            p = PIN.match(image)
            check(p is not None, f'{app}:{n} {image} is not name:tag@sha256:<digest>')
            if not p:
                continue
            check(p.group('tag') != 'latest', f'{app}:{n} {image} is pinned as :latest')
            other = seen.setdefault(p.group('name'), (image, f'{app}:{n}'))
            check(other[0] == image, f'{app}:{n} {image} differs from {other[1]} {other[0]}')

r = subprocess.run([sys.executable, os.path.join(REPO, 'scripts', 'pin_images.py'), '--check'],
                   capture_output=True, text=True)
check(r.returncode == 0, 'own images out of step with image-digests.json:\n' + r.stdout.strip())

with open(os.path.join(REPO, 'tests', 'bchn', 'test_bchn_image.py')) as f:
    node_test = f.read()
check(':latest' not in node_test, 'tests/bchn/test_bchn_image.py still runs a :latest image')
check('compose_image(' in node_test, 'tests/bchn/test_bchn_image.py does not read the pinned images')

if fails:
    print('FAIL test_image_pins:\n  ' + '\n  '.join(fails))
    sys.exit(1)
print(f'test_image_pins: {len(seen)} images, all pinned to one build')
