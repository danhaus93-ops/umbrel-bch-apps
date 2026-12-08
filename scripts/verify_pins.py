#!/usr/bin/env python3
"""Check, in the registry, every image the store apps pin.

For each image line in sslabs-*/docker-compose.yml:
  - it is written name:tag@sha256:<digest>, and the tag is not `latest`
  - the digest is a multi-arch index with linux/amd64 and linux/arm64
    (a single-architecture pin breaks installs on the other kind of box,
    and Umbrel's App Store review rejects it)
  - it can be pulled without logging in (run this without docker login)
  - our own images (ghcr.io/danhaus93-ops): the tag points at that same
    digest, so the pin names a build that really exists under that tag
    (a pinned tag that was never published fails Umbrel's image.pullable
    check). Other people's tags may move after we pin them; that is
    reported but not fatal, because the pinned digest is what gets pulled.

Needs docker with buildx (GitHub's runners have it).

  python3 scripts/verify_pins.py                  check every pin
  python3 scripts/verify_pins.py --resolve REF..  print what tags point at now
"""
import glob, json, os, re, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWN = 'ghcr.io/danhaus93-ops/'
NEED = {'linux/amd64', 'linux/arm64'}
INDEX_TYPES = {'application/vnd.oci.image.index.v1+json',
               'application/vnd.docker.distribution.manifest.list.v2+json'}


def imagetools(*args):
    r = subprocess.run(['docker', 'buildx', 'imagetools', 'inspect', *args],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1][:300])
    return r.stdout


def tag_digest(ref):
    for line in imagetools(ref).splitlines():
        if line.startswith('Digest:'):
            return line.split()[1]
    raise RuntimeError('no Digest line')


def platforms(ref):
    raw = json.loads(imagetools('--raw', ref))
    if raw.get('mediaType') not in INDEX_TYPES and 'manifests' not in raw:
        return None   # a single-architecture manifest
    out = set()
    for m in raw.get('manifests', []):
        p = m.get('platform') or {}
        if p.get('os') and p.get('architecture') and p['os'] != 'unknown':
            variant = p.get('variant')
            if p['architecture'] == 'arm64' and variant == 'v8':
                variant = None   # arm64/v8 is plain arm64 (Docker Hub writes it out)
            out.add(f"{p['os']}/{p['architecture']}" + (f"/{variant}" if variant else ''))
    return out


def pins():
    found = []
    for path in sorted(glob.glob(os.path.join(REPO, 'sslabs-*', 'docker-compose.yml'))):
        app = os.path.basename(os.path.dirname(path))
        with open(path) as f:
            for n, line in enumerate(f, 1):
                m = re.match(r'^\s*image:\s*(\S+)', line)
                if m:
                    found.append((app, n, m.group(1)))
    return found


def split(image):
    ref, _, digest = image.partition('@')
    name, tag = ref, ''
    if ':' in ref.rsplit('/', 1)[-1]:
        name, tag = ref.rsplit(':', 1)
    return name, tag, digest


def check():
    failures = warnings = 0
    for app, line, image in pins():
        name, tag, digest = split(image)
        where = f'{app}:{line}'
        problems = []
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            problems.append('not pinned to a digest')
        if not tag:
            problems.append('no tag')
        elif tag == 'latest':
            problems.append('pinned as :latest')
        if problems:
            print(f'FAIL {where} {image}: ' + '; '.join(problems))
            failures += 1
            continue
        try:
            plats = platforms(f'{name}@{digest}')
        except RuntimeError as e:
            print(f'FAIL {where} {image}: cannot pull the pinned digest without logging in ({e})')
            failures += 1
            continue
        if plats is None:
            print(f'FAIL {where} {image}: single-architecture pin (needs the multi-arch index)')
            failures += 1
            continue
        if not NEED <= plats:
            print(f'FAIL {where} {image}: platforms {sorted(plats)} lack {sorted(NEED - plats)}')
            failures += 1
            continue
        try:
            now = tag_digest(f'{name}:{tag}')
        except RuntimeError as e:
            now = None
            err = str(e)
        if now == digest:
            print(f'ok   {where} {name}:{tag} -> {digest[:19]}… {sorted(plats)}')
        elif name.startswith(OWN):
            why = f'tag now points at {now}' if now else f'tag not found ({err})'
            print(f'FAIL {where} {image}: {why}')
            failures += 1
        else:
            why = f'tag has moved to {now}' if now else f'tag not found ({err})'
            print(f'WARN {where} {image}: {why}; the pinned digest still pulls')
            warnings += 1
    print(f'\n{len(pins())} pins, {failures} failed, {warnings} warnings')
    return 1 if failures else 0


def resolve(refs):
    for ref in refs:
        try:
            d = tag_digest(ref)
            plats = platforms(f'{ref.rsplit(":", 1)[0] if ":" in ref.rsplit("/", 1)[-1] else ref}@{d}')
            print(f'{ref} -> {d} {sorted(plats) if plats is not None else "single-arch"}')
        except RuntimeError as e:
            print(f'{ref} -> not found ({e})')
    return 0


if __name__ == '__main__':
    args = sys.argv[1:]
    if args[:1] == ['--resolve']:
        sys.exit(resolve(args[1:]))
    sys.exit(check())
