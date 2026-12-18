#!/usr/bin/env python3
"""Pin our own images in the store apps' compose files to image-digests.json.

Every image a store app runs is written as name:tag@sha256:<digest>, so an
install or update pulls exactly the build that was tested, never whatever
`latest` happens to be. publish-digests.yml runs this after each image build:
image-digests.json gets the new build, the compose files get the same pin,
and both are committed together.

The pin uses the build's commit tag (immutable) and the digest of the
multi-arch index, never a single architecture (an amd64-only pin breaks
installs on ARM). scripts/verify_pins.py checks both in the registry.

bitcoin-cash-node is left alone: its version is chosen on purpose in
sslabs-bitcoin-cash-node/docker-compose.yml, not by whatever built last.

  python3 scripts/pin_images.py          rewrite the compose files
  python3 scripts/pin_images.py --check  exit 1 if any pin is out of date
"""
import glob, json, os, re, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 'ghcr.io/danhaus93-ops/'
# Pinned by hand: the node's builds, and LoneStrike's dashboard images (built and
# tagged in danhaus93-ops/solostrike-umbrel), which LoneStrike Cash runs in Cash mode
MANUAL = {'bitcoin-cash-node', 'solostrike-api', 'solostrike-ui'}
COMMIT_TAG = re.compile(r'^[0-9a-f]{40}$')
LINE = re.compile(r'^(?P<indent>\s*image:\s*)' + re.escape(OWNER) +
                  r'(?P<name>[a-z0-9._-]+)(?P<rest>[^\s#]*)(?P<tail>.*)$')


def load_digests():
    with open(os.path.join(REPO, 'image-digests.json')) as f:
        data = json.load(f)
    pins = {}
    for name, row in data.items():
        if name in MANUAL:
            continue
        if not row or not re.fullmatch(r'sha256:[0-9a-f]{64}', row.get('digest') or ''):
            continue
        tags = [t for t in row.get('tags', []) if COMMIT_TAG.match(t)]
        if not tags:
            continue
        pins[name] = f'{OWNER}{name}:{tags[0]}@{row["digest"]}'
    return pins


def main():
    check = '--check' in sys.argv[1:]
    pins = load_digests()
    stale, missing = [], []
    for path in sorted(glob.glob(os.path.join(REPO, 'sslabs-*', 'docker-compose.yml'))):
        with open(path) as f:
            lines = f.read().split('\n')
        changed = False
        for i, line in enumerate(lines):
            m = LINE.match(line)
            if not m or m.group('name') in MANUAL:
                continue
            want = pins.get(m.group('name'))
            if not want:
                missing.append(f'{os.path.relpath(path, REPO)}: {m.group("name")}')
                continue
            new = m.group('indent') + want + m.group('tail')
            if new != line:
                stale.append(f'{os.path.relpath(path, REPO)}: {line.strip()} -> {want}')
                lines[i] = new
                changed = True
        if changed and not check:
            with open(path, 'w') as f:
                f.write('\n'.join(lines))
    for s in stale:
        print(('STALE ' if check else 'PINNED ') + s)
    for m in missing:
        print(f'MISSING {m}: no usable entry in image-digests.json')
    if missing or (check and stale):
        return 1
    if not stale:
        print('all own images already pinned to image-digests.json')
    return 0


if __name__ == '__main__':
    sys.exit(main())
