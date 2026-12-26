#!/usr/bin/env node
// 1.5.33: the SV2 pool's part of a week, for the dashboard's "Luckiest Striker" race on Pulse: the
// best share and the work since Monday, 0:00 UTC, and those of the week before. On the shipped
// server.js:
//   - the work is what the pool credited (its own counter), the best share the best of the log's
//     lines and of the pool's count for a connection, a block's share included
//   - a week begins on Monday, 0:00 UTC; the last one stays, older ones go
//   - a restart of the dashboard loses nothing and counts nothing twice
const fs = require('fs'), path = require('path'), vm = require('vm');
const SERVER = process.argv[2] || path.join(__dirname, '../../sslabs-solostrike-cash/dashboard/server.js');
const src = fs.readFileSync(SERVER, 'utf8');
const start = src.indexOf('const SV2_RESETS_FILE'), end = src.indexOf('// pool.status is several JSON objects');
const core = (() => {
  const out = []; let depth = 0;
  const open = (l) => (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length;
  for (const l of src.slice(start, end).split('\n')) {
    if (depth === 0 && l.trim().startsWith('setInterval(')) { depth = Math.max(0, open(l)); continue; }
    if (depth > 0) { depth = Math.max(0, depth + open(l)); continue; }
    out.push(l);
  }
  return out.join('\n');
})();
function engine(dir, clock) {
  const pool = fs.mkdtempSync('/tmp/week-pool-'); fs.mkdirSync(path.join(pool, 'config'));
  const ctx = { require, console, Buffer, BigInt, Math, JSON, Number, String, Object, Array, Set, Map, Date: class extends Date {
      constructor(...a) { if (!a.length) super(clock.now); else super(...a); } static now() { return clock.now; } static parse(s) { return Date.parse(s); } },
    AbortSignal, fetch: async () => { throw new Error('no api'); }, setTimeout: () => 0, clearTimeout, process };
  vm.createContext(ctx);
  vm.runInContext(`const fs = require('fs'); const path = require('path');
    const SV2_DIR = ${JSON.stringify(dir)}; const POOL_DIR = ${JSON.stringify(pool)};
    const SV2_ADDR_FILE = path.join(SV2_DIR, 'payout_address'); const SV2_LOG_FILE = path.join(SV2_DIR, 'pool_sv2.log');
    const SV2_BLOCKS_FILE = path.join(SV2_DIR, 'sv2_blocks.jsonl'); const SV2_PUB_FILE = path.join(SV2_DIR, 'k');
    ${core}
    globalThis.E = { sv2Ingest, sv2WorkPoll, sv2WeeksNow, workersSave, weeks: sv2Weeks };`, ctx);
  return ctx.E;
}
const D1 = 0xffffn << 208n; let salt = 1, bad = 0;
const hash = (d) => ((D1 / BigInt(Math.round(d))) - BigInt(salt++)).toString(16).padStart(64, '0');
const iso = (ms) => new Date(ms).toISOString().replace('Z', '000Z');
const share = (t, seq, d, w) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: valid share | downstream_id: 2, channel_id: 1, sequence_number: ${seq}, share_hash: ${hash(d)}, share_work: ${w}\n`;
const check = (what, ok, got) => { console.log(`${ok ? '  ok  ' : 'FAIL  '}${what}${ok ? '' : '  ' + JSON.stringify(got)}`); if (!ok) bad++; };
const near = (a, b) => Math.abs(a - b) <= b * 1e-3;

const dir = fs.mkdtempSync('/tmp/week-sv2-'), MONDAY = Date.parse('2026-12-21T00:00:00Z'), W = (MONDAY - Date.parse('1970-01-05T00:00:00Z')) / 604800000;
const clock = { now: MONDAY - 60000 }, log = (s) => fs.appendFileSync(path.join(dir, 'pool_sv2.log'), s);
fs.writeFileSync(path.join(dir, 'payout_address'), 'x'); log('');
let E = engine(dir, clock);
const poll = (work, best, blocks = 0) => E.sv2WorkPoll({ '2:1': { name: 'white1', workSum: work, accepted: work / 1000, rejected: 0, blocks, best } }, clock.now);
check('weeks are counted from the first Monday of 1970', Number.isInteger(W) && E.sv2WeeksNow().cur === null && E.sv2WeeksNow().before === null, [W, E.sv2WeeksNow()]);

// the last minute of a week
poll(0, 0);
clock.now += 10000; log(share(clock.now - 5000, 1, 40000, 1000)); poll(1000, 40000); E.sv2Ingest();
let w = E.sv2WeeksNow();
check('the work the pool credited, and the best share', w.cur && w.cur.w === W - 1 && near(w.cur.k, 1000) && near(w.cur.b, 40000), w);
// Monday
clock.now = MONDAY + 5000; log(share(clock.now - 1000, 2, 2500, 1000)); poll(2000, 40000); E.sv2Ingest(); w = E.sv2WeeksNow();
check('a new week begins on Monday, 0:00 UTC', w.cur.w === W && near(w.cur.k, 1000) && near(w.cur.b, 2500), w);
check('the last one stays', w.before && w.before.w === W - 1 && near(w.before.k, 1000) && near(w.before.b, 40000), w);
// a best only the pool's own count tells of (no line in the log), and the share that solved a block
clock.now += 10000; poll(3000, 90000); w = E.sv2WeeksNow();
check('a best share the log has no line for, with its miner', near(w.cur.b, 90000) && near(w.cur.k, 2000) && w.cur.who === 'white1' && clock.now - w.cur.at < 11000, w);
clock.now += 10000; poll(4000, 7e11, 1); w = E.sv2WeeksNow();
check("the share that solved a block is the week's best", near(w.cur.b, 7e11) && near(w.cur.k, 3000), w);
// a restart: read back from the file, the log's tail read once more
E.workersSave(); const was = JSON.stringify(E.sv2WeeksNow()); clock.now += 30000; E = engine(dir, clock); E.sv2Ingest(); w = E.sv2WeeksNow();
check('a restart loses nothing and counts nothing twice', JSON.stringify(w) === was, [was, w]);
poll(9000, 7e11, 1); w = E.sv2WeeksNow();
check('the work done meanwhile is in it, too', near(w.cur.k, 8000), w);
// two weeks later nothing of it is left
clock.now = MONDAY + 2 * 604800000 + 1000; poll(10000, 7e11, 1); clock.now += 10000; poll(11000, 7e11, 1); w = E.sv2WeeksNow();
check('older weeks go', w.before === null && w.cur && w.cur.w === W + 2 && near(w.cur.k, 1000) && w.cur.b === 0 && Object.keys(E.weeks).length === 1, [w, E.weeks]);
process.exit(bad ? 1 : 0);
