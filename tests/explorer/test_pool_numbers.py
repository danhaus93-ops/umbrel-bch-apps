#!/usr/bin/env python3
"""Every pool keeps its number on the list (pools-v2.json).

Every installed Explorer reads that file from master once a week, whatever version it is,
and knows a pool by its number. Up to 3.11.30, a number that belongs to somebody else
renames the pool and leaves all its blocks with the new name: with the numbers of the
project's own list, where 208 is SoloFury, LoneStrike Cash's blocks would have become
SoloFury's. So a pool never gets a number that was another's, and LoneStrike Cash is 208.
"""
import json, os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SAME = {}                                                          # a pool with a new name: {number: name}
now = json.load(open(f'{ROOT}/pools-v2.json'))
old = subprocess.run(['git', '-C', ROOT, 'show', 'origin/master:pools-v2.json'], capture_output=True, text=True)
if old.returncode: sys.exit(f'the list on master is not here (git fetch origin master): {old.stderr.strip()}')
numbers, bad = {p['id']: p for p in now}, []
if len(numbers) != len(now): bad.append('two pools have the same number')
if numbers.get(208, {}).get('name') != 'LoneStrike Cash': bad.append('208 is LoneStrike Cash')
for p in json.loads(old.stdout):
    n = numbers.get(p['id'])
    if not n: bad.append(f"{p['id']} ({p['name']}) is gone")
    elif n['name'] != p['name'] and SAME.get(p['id']) != n['name']: bad.append(f"{p['id']} was {p['name']} and would be {n['name']}: give {n['name']} a number of its own")
for p in now:
    if not (p['name'] and p['tags'] + p['addresses']): bad.append(f"{p['id']} ({p['name']}) has nothing to know it by")
print('\n'.join(['FAIL', *bad]) if bad else f'ok   {len(now)} pools, each with the number it had'); sys.exit(bool(bad))
