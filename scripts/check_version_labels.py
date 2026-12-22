#!/usr/bin/env python3
"""Every version label in an app's docker-compose.yml matches its umbrel-app.yml.

Some dashboards show their app's version from an environment variable in the
compose file (APP_VERSION: v<version>, LS_APP_VERSION: "<version>"). Those
are written by hand at each release, and a release that forgot one left the
dashboard naming an older version: Bitcoin Cash Node 29.1.49 to 29.1.51 still
said v29.1.48, and its App Store update had to be fixed in review.

    python3 scripts/check_version_labels.py [repo root]

Exits 1, naming each label that doesn't match.
"""
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else '.')
LABELS = {'APP_VERSION': 'v', 'LS_APP_VERSION': ''}   # the label, and what goes before the version
bad, seen = [], 0
for app in sorted(root.glob('sslabs-*')):
    manifest, compose = app / 'umbrel-app.yml', app / 'docker-compose.yml'
    if not manifest.is_file() or not compose.is_file():
        continue
    m = re.search(r'^version:\s*"?([^"\s]+)"?\s*$', manifest.read_text(), re.M)
    if not m:
        bad.append(f'{app.name}: no version in umbrel-app.yml')
        continue
    version = m.group(1)
    for n, line in enumerate(compose.read_text().splitlines(), 1):
        k = re.match(r'^\s*(?:-\s*)?([A-Z_]+)\s*[:=]\s*"?([^"\s#]+)"?', line)
        if not k or k.group(1) not in LABELS:
            continue
        seen += 1
        want = LABELS[k.group(1)] + version
        if k.group(2) != want:
            bad.append(f'{app.name}/docker-compose.yml:{n}: {k.group(1)} is {k.group(2)}, the app is {version} (want {want})')
        else:
            print(f'ok   {app.name}: {k.group(1)} {want}')
for b in bad:
    print('FAIL ' + b)
print(f'{seen} version label(s) checked, {len(bad)} wrong')
sys.exit(1 if bad else 0)
