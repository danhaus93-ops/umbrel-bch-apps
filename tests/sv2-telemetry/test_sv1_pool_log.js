#!/usr/bin/env node
'use strict';
// 1.5.11: the engine reads asicseer-pool's log where asicseer writes it.
//
// asicseer-pool names its log after itself, in its logdir:
// /pool/logs/asicseer-pool.log (src/asicseer-pool.c: "%s%s.log", logdir,
// name). The engine looked in pool.log, pool/pool.log and the pool folder,
// where asicseer writes nothing, so the pool's own "Block solved after N
// shares at X% effort" -- an SV1 block's true effort -- was never read, and the
// block's effort fell back to the engine's estimate (the dashboard-side
// snapshot that once stamped 0.1% on a block the pool declared at 11.1%).
// Reads are bounded to the log's last 4 MB.
//
// Runs the shipped readers from server.js against a log in asicseer's own format.
const fs = require('fs');
const os = require('os');
const path = require('path');
const vm = require('vm');

const SERVER = process.argv[2] || path.join(__dirname, '../../sslabs-solostrike-cash/dashboard/server.js');
const src = fs.readFileSync(SERVER, 'utf8');
function fn(head) {                         // a top-level function, to its closing brace
  const i = src.indexOf(head);
  if (i < 0) throw new Error('not in server.js: ' + head);
  return src.slice(i, src.indexOf('\n}\n', i) + 3);
}
function line(head) {
  const i = src.indexOf(head);
  if (i < 0) throw new Error('not in server.js: ' + head);
  return src.slice(i, src.indexOf('\n', i) + 1);
}
let failed = 0;
const check = (name, ok, detail) => {
  console.log((ok ? 'PASS  ' : 'FAIL  ') + name + (ok ? '' : '  ' + JSON.stringify(detail)));
  if (!ok) failed++;
};

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'sv1-log-'));
const LOGDIR = path.join(root, 'pool', 'logs');
fs.mkdirSync(LOGDIR, { recursive: true });
// asicseer's own lines: "[YYYY-MM-DD HH:MM:SS.mmm] message" (logmsg, UTC), worded as
// src/stratifier.c words them
const stamp = (ms) => '[' + new Date(ms).toISOString().replace('T', ' ').replace('Z', '') + ']';
const solveAt = Date.parse('2026-12-19T15:04:05.250Z');
const filler = [];
for (let i = 0; i < 70000; i++) filler.push(`${stamp(solveAt - 7200e3 + i * 100)} Pool:{"runtime": ${i}, "Users": 1, "Workers": 2}`);
fs.writeFileSync(path.join(LOGDIR, 'asicseer-pool.log'), [
  ...filler,
  `${stamp(solveAt - 1100)} Possible block solve diff 512345678901.000000 (network diff: 423456789012.000000) !`,
  `${stamp(solveAt - 1000)} Solved block 942150 by bitcoincash:qr6m7j9njldwwzlg9v7v53unlr4jkmx6eylep8ekg2.rig7`,
  `${stamp(solveAt)} Block solved after 47520286401 shares at 11.1% effort`,
  `${stamp(solveAt + 5000)} Pool:{"runtime": 1, "Users": 1, "Workers": 2}`,
].join('\n') + '\n');
check('the log, past 4 MB like a day-old one', fs.statSync(path.join(LOGDIR, 'asicseer-pool.log')).size > 4 * 1024 * 1024);

const ctx = { require, console, Buffer, JSON, Math, Number, String, Date, RegExp };
vm.createContext(ctx);
vm.runInContext(`
  const fs = require('fs'); const path = require('path');
  const POOL_LOGDIR = ${JSON.stringify(LOGDIR)}; const POOL_DIR = ${JSON.stringify(path.dirname(LOGDIR))};
  const SV2_DIR = ${JSON.stringify(root)};
  ${fn('function shortName(')}
  ${line('const SV1_LOG_TAIL')}
  ${fn('function sv1LogTail(')}
  ${fn('function solveDiffFromLog(')}
  ${fn('function solveWorkerFromLog(')}
  ${line('const SV1_DECL_FILE')}
  let sv1Decls = [];
  ${fn('function sv1DeclScan(')}
  ${fn('function sv1SolveEffortFromLog(')}
  sv1DeclScan();
  globalThis.out = {
    decls: sv1Decls,
    effort: sv1SolveEffortFromLog(${Math.floor(solveAt / 1000) + 30}),
    diff: solveDiffFromLog(942150),
    worker: solveWorkerFromLog(942150),
  };`, ctx);
const o = ctx.out;
check("the pool's own solve declaration is captured from asicseer-pool.log", o.decls.length === 1 && o.decls[0].pct === 11.1 && o.decls[0].shares === 47520286401, o.decls);
check('...at the time asicseer stamped it', o.decls[0] && o.decls[0].ts === Math.floor(solveAt / 1000), o.decls[0]);
check("the block's effort is the pool's declaration", o.effort === 11.1, o.effort);
check('the solving share\'s difficulty, from the log', o.diff === 512345678901, o.diff);
check('the miner that solved it, from the log', o.worker === 'rig7', o.worker);
const big = 'fs.readFileSync(f, \'utf8\').split(\'\\n\')';
check('no SV1 log reader reads a whole log any more', !fn('function solveDiffFromLog(').includes(big) && !fn('function solveWorkerFromLog(').includes(big));

console.log(failed ? `\n${failed} FAILED` : '\nall SV1 pool log checks passed');
process.exit(failed ? 1 : 0);
