#!/usr/bin/env node
// 1.4.79: SV2 shares per minute defaults to 18 (6 before). sv2MigrateSpmDefault()
// moves an install still on the old untouched default up, once; any rate set
// afterwards, 6 included, is left alone.
'use strict';
const fs = require('fs'); const path = require('path'); const os = require('os'); const vm = require('vm');
const DASH = path.join(__dirname, '../../sslabs-solostrike-cash/dashboard');
const SRC = fs.readFileSync(path.join(DASH, 'server.js'), 'utf8');
const HTML = fs.readFileSync(path.join(DASH, 'public/index.html'), 'utf8');
let failures = 0;
const check = (name, ok, detail) => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail !== undefined ? ' (' + detail + ')' : ''}`); if (!ok) failures++; };

const m = /const SV2_SPM_DEFAULT = (\d+);\nfunction sv2MigrateSpmDefault\(\) \{[\s\S]*?\n\}\n/.exec(SRC);
check('server.js defines the default and the migration', !!m);
if (!m) process.exit(1);
check('the default is 18', m[1] === '18', m[1]);

function run(initial, markerFirst) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'spm-'));
  const file = path.join(dir, 'shares_per_minute');
  if (initial !== null) fs.writeFileSync(file, initial);
  if (markerFirst) fs.writeFileSync(path.join(dir, '.spm_default_18'), 'x');
  const ctx = { fs, path, SV2_DIR: dir, SV2_SPM_FILE: file, Date };
  vm.createContext(ctx);
  vm.runInContext(m[0] + '\nsv2MigrateSpmDefault(); sv2MigrateSpmDefault();', ctx);
  const out = fs.existsSync(file) ? fs.readFileSync(file, 'utf8').trim() : null;
  const marked = fs.existsSync(path.join(dir, '.spm_default_18'));
  fs.rmSync(dir, { recursive: true, force: true });
  return { out, marked };
}
let r;
r = run(null, false);   check('no saved rate: 18 is written', r.out === '18' && r.marked, JSON.stringify(r));
r = run('6', false);    check('the old untouched default 6 moves up to 18', r.out === '18' && r.marked, JSON.stringify(r));
r = run('6.0\n', false); check('"6.0" counts as the old default too', r.out === '18', JSON.stringify(r));
r = run('12', false);   check('a rate the user chose (12) is left alone', r.out === '12' && r.marked, JSON.stringify(r));
r = run('6', true);     check('after the one-time move, a 6 set on purpose stays 6', r.out === '6', JSON.stringify(r));

check('the settings API falls back to the same default', /let savedSpm = SV2_SPM_DEFAULT;/.test(SRC));
check('the migration runs at start-up', /\ntry \{ sv2MigrateSpmDefault\(\); \} catch \(_\) \{\}\n/.test(SRC));
check('the SV2 card shows 18 when nothing is saved', HTML.includes('spmEl.value=d.savedSpm||18;') && HTML.includes('id="sv2SpmInput" inputmode="decimal" placeholder="18"'));
process.exit(failures ? 1 : 0);
