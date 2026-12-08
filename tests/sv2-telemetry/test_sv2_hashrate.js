#!/usr/bin/env node
// SV2 hashrate accuracy: the dashboard's own SV2 telemetry engine against
// simulated miners whose delivered work is known exactly.
//
// The engine is sliced out of server.js (as run_tests.js does) and fed what the
// SRI pool really produces: a pool_sv2.log with Poisson share arrivals at the
// configured shares-per-minute, every 10th accepted share acknowledged in a
// batch line instead of a "valid share" line, a few stale rejects; and the
// pool's monitoring snapshot (share_work_sum per channel, refreshed every 5 s)
// polled every 10 s, as sv2ApiPoll() does. Deterministic: a seeded PRNG.
//
// What 1.4.78 did on the same input (for the record):
//   one 4.8 TH/s miner, 6 shares/min: read ~3% low, and 1 reading in 10 was
//     more than 29% off (90% band 67-129%)
//   a 20 TH/s rental name over 5 connections: the pool total showed ~15% of
//     it -- the "stale twin" filter dropped every connection but the freshest
'use strict';
const fs = require('fs'); const path = require('path'); const cp = require('child_process');
const SERVER = process.argv[2] || path.join(__dirname, '../../sslabs-solostrike-cash/dashboard/server.js');
const src = fs.readFileSync(SERVER, 'utf8');
const start = src.indexOf('const SV2_RESETS_FILE');
const end = src.indexOf('// pool.status is several JSON objects');
if (start < 0 || end < 0) { console.error('engine markers not found'); process.exit(2); }
const core = (() => {
  const out = []; let depth = 0;
  for (const l of src.slice(start, end).split('\n')) {
    if (depth === 0 && l.trim().startsWith('setInterval(')) {
      depth = (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length;
      if (depth <= 0) depth = 0;
      continue;
    }
    if (depth > 0) {
      depth += (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length;
      if (depth < 0) depth = 0;
      continue;
    }
    // no start-up side effects in the sandbox: the scenario loads state itself
    if (/^try \{ workersLoad\(\); \} catch/.test(l.trim())) continue;
    out.push(l);
  }
  return out.join('\n');
})();

function run(scen) {
  const dir = fs.mkdtempSync('/tmp/sv2hr-');
  const pooldir = fs.mkdtempSync('/tmp/sv2hrp-');
  fs.mkdirSync(path.join(pooldir, 'config'), { recursive: true });
  fs.writeFileSync(path.join(dir, 'payout_address'), 'x');
  fs.writeFileSync(path.join(dir, 'sv2_blocks.jsonl'), '');
  fs.writeFileSync(path.join(dir, 'pool_sv2.log'), '');
  const sim = `
'use strict';
const fs = require('fs'); const path = require('path');
const SV2_DIR = ${JSON.stringify(dir)}; const POOL_DIR = ${JSON.stringify(pooldir)};
const SV2_ADDR_FILE = path.join(SV2_DIR, 'payout_address');
const SV2_LOG_FILE  = path.join(SV2_DIR, 'pool_sv2.log');
const SV2_BLOCKS_FILE = path.join(SV2_DIR, 'sv2_blocks.jsonl');
let NOW = Date.parse('2026-12-07T00:00:00Z');
const T0 = NOW;
Date.now = () => NOW;
globalThis.fetch = async () => { throw new Error('no network here'); };
let seed = ${scen.seed} >>> 0;
const rnd = () => { seed = (seed + 0x6D2B79F5) >>> 0; let t = seed;
  t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
${core}
const SC = ${JSON.stringify(scen)};
SV2_API_LAG_MS = 2500;                              // a pool refreshing its API every 5 s
const R = 5000;
const D1 = 0xffffn << 208n;
const lam = SC.spm / 60 / 1000;                     // shares per ms per connection
const D = (SC.H / SC.conns) * 60 / (SC.spm * 2 ** 32);
const T = D1 * 1000000n / BigInt(Math.round(D * 1e6));
const hex64 = () => { let s = ''; for (let i = 0; i < 8; i++) s += Math.floor(rnd() * 4294967296).toString(16).padStart(8, '0'); return s; };
let nextDs = 1;
function conn(t) {
  const ds = nextDs++;
  const c = { key: ds + ':1', ds, seq: 0, acc: 0, work: 0, next: t - Math.log(rnd()) / lam,
              dies: SC.churnMs ? t - Math.log(rnd()) * SC.churnMs : Infinity };
  sv2Chan(c.key).name = SC.name;
  return c;
}
const conns = Array.from({ length: SC.conns }, () => conn(NOW));
const fmt = (ms) => new Date(ms).toISOString();
const snapshot = {};
let lastRefresh = -1, workAll = 0, workEval = 0;
const out = { rows: [], pool: [], src: {}, maxRows: 0, missing: 0, reload: null };
for (let t = NOW + 1000; t <= T0 + SC.hours * 3600000; t += 1000) {
  const lines = [];
  for (let i = 0; i < conns.length; i++) {
    const c = conns[i];
    while (c.next <= t) {
      c.seq++;
      if (rnd() < 0.005) {
        lines.push(fmt(c.next) + ' ERROR pool_sv2::channel_manager::mining_message_handler: SubmitSharesError: downstream_id: ' + c.ds + ', channel_id: 1, sequence_number: ' + c.seq + ', error_code: stale-share');
      } else {
        c.acc++; c.work += D; workAll += D;
        if (c.next >= T0 + SC.warmMin * 60000) workEval += D;
        if (c.acc % 10 === 0) {
          lines.push(fmt(c.next) + '  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: SubmitSharesSuccess(channel_id: 1, last_sequence_number: ' + c.seq + ', new_submits_accepted_count: 10, new_shares_sum: ' + Math.round(10 * D) + ')');
        } else {
          const h = (BigInt('0x' + hex64()) % T) || 1n;
          lines.push(fmt(c.next) + '  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: valid share | downstream_id: ' + c.ds + ', channel_id: 1, sequence_number: ' + c.seq + ', share_hash: ' + h.toString(16).padStart(64, '0') + ', share_work: ' + D);
        }
      }
      c.next += -Math.log(rnd()) / lam;
    }
    if (c.dies <= t) conns[i] = conn(t);
  }
  if (lines.length) fs.appendFileSync(SV2_LOG_FILE, lines.join('\\n') + '\\n');
  NOW = t;
  const rk = Math.floor((t - 1700) / R);              // the pool's snapshot refresh
  if (rk !== lastRefresh) {
    lastRefresh = rk;
    for (const k of Object.keys(snapshot)) delete snapshot[k];
    for (const c of conns) snapshot[c.key] = { workSum: c.work, name: SC.name };
  }
  if ((t - T0) % 10000 !== 0) continue;               // the dashboard polls every 10 s
  if (SC.api) {
    const closed = new Set([...sv2WorkPrevKeys].filter((k) => !snapshot[k]));
    sv2WorkPoll(Object.assign({}, snapshot), t - SV2_API_LAG_MS, closed);
  }
  if (SC.restartAtMin && t - T0 === SC.restartAtMin * 60000) {
    // a dashboard restart: snapshot to disk, forget everything, load it back
    workersSave();
    for (const k of Object.keys(sv2Work)) delete sv2Work[k];
    for (const k of Object.keys(sv2Cov)) delete sv2Cov[k];
    for (const k of Object.keys(workerMins)) delete workerMins[k];
    sv2WorkLastT = 0; sv2WorkPrevKeys = new Set();
    workersLoad();
    out.reload = { recs: Object.keys(sv2Work).length };
  }
  const s = sv2Stats();
  const rows = s.workerList.filter((w) => w.name === SC.name);
  if (t - T0 >= SC.warmMin * 60000) {
    out.maxRows = Math.max(out.maxRows, rows.length);
    // a live connection that has had a share accepted must have its row
    out.missing = Math.max(out.missing, conns.filter((c) => c.acc > 0).length - rows.length);
  }
  if (out.reload && out.reload.h1 === undefined && SC.restartAtMin && t - T0 === SC.restartAtMin * 60000 + 20000) {
    out.reload.h1 = rows.length ? rows[0].hs['1h'] : 0;
    out.reload.src = rows.length ? rows[0].hsSource : '';
  }
  if (t - T0 < SC.warmMin * 60000) continue;
  for (const r of rows) out.src[r.hsSource] = (out.src[r.hsSource] || 0) + 1;
  if (SC.conns === 1 && rows.length) out.rows.push(hashToHs(rows[0].hashrate));
  out.pool.push(s.hs);
}
out.realized = workEval * 2 ** 32 / ((SC.hours * 60 - SC.warmMin) * 60);
console.log(JSON.stringify(out));
`;
  const f = path.join(dir, 'sim.js');
  fs.writeFileSync(f, sim);
  const res = cp.execFileSync('node', [f], { encoding: 'utf8', maxBuffer: 1 << 26 });
  fs.rmSync(dir, { recursive: true, force: true }); fs.rmSync(pooldir, { recursive: true, force: true });
  return JSON.parse(res.trim().split('\n').pop());
}

const stats = (a, truth) => {
  const r = a.map((v) => v / truth).sort((x, y) => x - y);
  return { mean: r.reduce((p, v) => p + v, 0) / r.length, p05: r[Math.floor(r.length * 0.05)], p95: r[Math.floor(r.length * 0.95)] };
};
let failures = 0;
function check(name, ok, detail) {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' (' + detail + ')' : ''}`);
  if (!ok) failures++;
}
const pct = (x) => (x * 100).toFixed(1) + '%';

// 1. one 4.8 TH/s miner at the default 6 shares a minute, the pool API polled
{
  const o = run({ seed: 11, name: 'nerdq', H: 4.8e12, conns: 1, spm: 6, hours: 6, warmMin: 30, api: 1, churnMs: 0 });
  const r = stats(o.rows, o.realized);
  check('one miner: hashrate comes from the pool\'s work counter', (o.src.pool || 0) > 0 && !o.src.log, JSON.stringify(o.src));
  check('one miner: no bias (mean within 3% of delivered)', Math.abs(r.mean - 1) < 0.03, 'mean ' + pct(r.mean));
  check('one miner: 90% of readings within 25% (1.4.78: 67-129%)', r.p05 > 0.75 && r.p95 < 1.25, pct(r.p05) + '-' + pct(r.p95));
}
// 2. a 20 TH/s rental name over 5 connections that each last ~3 minutes
{
  const o = run({ seed: 23, name: 'rental', H: 20e12, conns: 5, spm: 6, hours: 3, warmMin: 30, api: 1, churnMs: 180000 });
  const r = stats(o.pool, o.realized);
  check('rental fleet: every live connection is a row (1.4.78 kept only the freshest)', o.missing <= 0, 'most missing ' + o.missing);
  check('rental fleet: closed connections leave the rows promptly', o.maxRows <= 7, 'most rows ' + o.maxRows);
  check('rental fleet: pool total within 3% of delivered (1.4.78: ~15% of it)', Math.abs(r.mean - 1) < 0.03, 'mean ' + pct(r.mean));
  check('rental fleet: 90% of readings within 15%', r.p05 > 0.85 && r.p95 < 1.15, pct(r.p05) + '-' + pct(r.p95));
}
// 3. the pool API unreachable: the log estimator carries on
{
  const o = run({ seed: 37, name: 'nerdq', H: 4.8e12, conns: 1, spm: 6, hours: 2, warmMin: 30, api: 0, churnMs: 0 });
  const r = stats(o.rows, o.realized);
  check('no pool API: falls back to the log estimator', (o.src.log || 0) > 0 && !o.src.pool, JSON.stringify(o.src));
  check('no pool API: still in the right range', r.mean > 0.85 && r.mean < 1.10, 'mean ' + pct(r.mean));
}
// 4. a dashboard restart keeps the history and picks the counter straight back up
{
  const o = run({ seed: 41, name: 'nerdq', H: 4.8e12, conns: 1, spm: 6, hours: 3, warmMin: 30, api: 1, churnMs: 0, restartAtMin: 120 });
  const r = stats(o.rows, o.realized);
  check('restart: the saved work history loads back', o.reload && o.reload.recs >= 1, JSON.stringify(o.reload));
  check('restart: the hourly window survives it', o.reload && o.reload.h1 > 0.5 * o.realized, o.reload && ((o.reload.h1 / 1e12).toFixed(2) + ' TH/s'));
  check('restart: back on the pool counter within 20 s', o.reload && o.reload.src === 'pool', o.reload && o.reload.src);
  check('restart: no bias across it', Math.abs(r.mean - 1) < 0.04, 'mean ' + pct(r.mean));
}
process.exit(failures ? 1 : 0);
