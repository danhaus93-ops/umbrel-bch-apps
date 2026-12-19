#!/usr/bin/env node
// 1.5.11: how the SV2 engine reads the pool's log, on the shipped server.js.
//   - a line the pool is part-way through writing is read whole on the next
//     pass (through 1.5.10 it was parsed in two halves: a share, a channel's
//     name or a miner's IP cut in two was lost -- the miner came up as
//     "sv2-2.2" without its IP)
//   - a channel opened seconds before the 2-minute sweep keeps its record and
//     name (through 1.5.10 one without a share yet was swept at once)
//   - reading the log again (its in-place rotation, at 12 MB) counts no
//     reject twice, and no share or reject from before a channel opened
const fs = require('fs'), path = require('path'), vm = require('vm');
const SERVER = process.argv[2] || path.join(__dirname, '../../sslabs-solostrike-cash/dashboard/server.js');
const src = fs.readFileSync(SERVER, 'utf8');
const start = src.indexOf('const SV2_RESETS_FILE'), end = src.indexOf('// pool.status is several JSON objects');
// keep the 120 s prune timer's body as a function; drop the other timers
let pruneBody = null;
const core = (() => {
  const out = []; let depth = 0, grab = null;
  for (const l of src.slice(start, end).split('\n')) {
    if (depth === 0 && l.trim().startsWith('setInterval(')) {
      depth = Math.max(0, (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length);
      grab = depth > 0 ? [] : null; continue;
    }
    if (depth > 0) {
      depth = Math.max(0, depth + (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length);
      if (grab) grab.push(l);
      if (depth === 0) { if (grab && grab.join('\n').includes('workerTtlSec()') && grab.join('\n').includes('ghost')) pruneBody = grab.slice(0, -1).join('\n'); grab = null; }
      continue;
    }
    out.push(l);
  }
  return out.join('\n');
})();
function engine() {
  const dir = fs.mkdtempSync('/tmp/probe-sv2-'), pool = fs.mkdtempSync('/tmp/probe-pool-');
  fs.mkdirSync(path.join(pool, 'config'));
  fs.writeFileSync(path.join(dir, 'payout_address'), 'x');
  const clock = { now: Date.parse('2026-12-19T12:00:00Z') };
  const ctx = { require, console, Buffer, BigInt, Math, JSON, Number, String, Object, Array, Set, Map, Date: class extends Date {
      constructor(...a) { if (!a.length) super(clock.now); else super(...a); } static now() { return clock.now; } static parse(s) { return Date.parse(s); } },
    AbortSignal, fetch: async () => { throw new Error('no api'); }, setTimeout, clearTimeout, process };
  vm.createContext(ctx);
  vm.runInContext(`const fs = require('fs'); const path = require('path');
    const SV2_DIR = ${JSON.stringify(dir)}; const POOL_DIR = ${JSON.stringify(pool)};
    const SV2_ADDR_FILE = path.join(SV2_DIR, 'payout_address'); const SV2_LOG_FILE = path.join(SV2_DIR, 'pool_sv2.log');
    const SV2_BLOCKS_FILE = path.join(SV2_DIR, 'sv2_blocks.jsonl'); const SV2_PUB_FILE = path.join(SV2_DIR, 'k');
    ${core}
    globalThis.E = { sv2Ingest, sv2Stats, sv2State, sv2ApplyCountReset, sv2ApplyReset, sv2Api, sv2ApiPoll, sv2Chan,
      prune: () => { ${pruneBody || 'throw new Error("no prune body")'} } };`, ctx);
  const log = (lines) => fs.appendFileSync(path.join(dir, 'pool_sv2.log'), lines);
  return { E: ctx.E, clock, log, ctx, dir };
}
const iso = (ms) => new Date(ms).toISOString().replace('Z', '000Z');
const D1 = 0xffffn << 208n; let salt = 1;
const hash = (d) => ((D1 / BigInt(Math.round(d))) - BigInt(salt++)).toString(16).padStart(64, '0');
const open = (t, ds, ch, ident, ip) => [
  `${iso(t - 300)}  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=${ds} ip=${ip}`,
  `${iso(t - 100)}  INFO pool_sv2::channel_manager::mining_message_handler: Received OpenExtendedMiningChannel: OpenExtendedMiningChannel(request_id: 1, user_identity: ${ident}, nominal_hash_rate: 5450000000000.0, max_target: U256(ff), min_extranonce_size: 4)`,
  `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: Sending OpenExtendedMiningChannel.Success (downstream_id: ${ds}): OpenExtendedMiningChannelSuccess(request_id: 1, channel_id: ${ch}, target: U256(00000000005471473ea9ced93d5b55b5bc90015607b21b4dace0124d0e718e98), extranonce_size: 16, extranonce_prefix: B032(01000000), group_channel_id: 1)`,
].join('\n') + '\n';
const share = (t, ds, ch, seq) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: valid share | downstream_id: ${ds}, channel_id: ${ch}, sequence_number: ${seq}, share_hash: ${hash(4377 * 2)}, share_work: 4377.0 ✅\n`;
const reject = (t, ds, ch) => `${iso(t)}  ERROR pool_sv2::channel_manager::mining_message_handler: SubmitSharesError(channel_id: ${ch}, sequence_number: 5, error_code: invalid-job-id) downstream_id: ${ds}, channel_id: ${ch}\n`;
const row = (E, name) => E.sv2Stats().workerList.find((w) => w.name === name) || null;
let bad = 0; const report = (name, ok, detail) => { console.log((ok ? 'PASS  ' : 'FAIL  ') + name + (ok ? '' : '  ' + JSON.stringify(detail))); if (!ok) bad++; };

// a line the pool is part-way through writing
{
  const { E, clock, log } = engine(); let t = clock.now - 60e3;
  log(open(t, 1, 2, 'qq.white1', '192.168.50.43'));
  for (let s = 1; s <= 5; s++) log(share(t += 5000, 1, 2, s));
  const l = share(t += 5000, 1, 2, 6); const c1 = l.indexOf('sequence_number');
  log(l.slice(0, c1)); E.sv2Ingest(); log(l.slice(c1)); E.sv2Ingest();
  const o = open(t += 1000, 2, 2, 'qq.black2', '192.168.50.44'); const cut = o.indexOf('channel_id: 2, target');
  log(o.slice(0, cut)); E.sv2Ingest(); log(o.slice(cut));
  log(share(t += 1000, 2, 2, 1)); clock.now = t + 1000; E.sv2Ingest();
  const s = E.sv2Stats().workerList.map((w) => [w.name, w.accepted, w.ip]);
  report('a share line cut in two by a read counts once, whole', s.some(([n, a]) => n === 'white1' && a === 6), s);
  report('a channel-open line cut in two still names its miner, with its IP', s.some(([n, , ip]) => n === 'black2' && ip === '192.168.50.44'), s);
}
// the 2-minute sweep, seconds after a miner opened its channel
{
  const { E, clock, log } = engine(); const t = clock.now - 2000;
  log(open(t, 3, 2, 'qq.black2', '192.168.50.44'));
  E.sv2Ingest(); E.prune();
  log(share(clock.now + 1000, 3, 2, 1)); clock.now += 3000; E.sv2Ingest();
  const names = E.sv2Stats().workerList.map((w) => w.name);
  report('the sweep keeps a channel opened seconds ago, and its name', names.includes('black2') && !names.some((n) => /^sv2-/.test(n)), names);
  log(open(clock.now, 4, 2, 'qq.ghost4', '192.168.50.46')); E.sv2Ingest();
  clock.now += 60e3; E.prune();
  report('...a channel with no share yet is kept for its first minutes', !!E.sv2State.channels['4:2'], Object.keys(E.sv2State.channels));
  clock.now += 200e3; E.prune();
  report('...and retired once it has stayed silent past them (3 minutes)', !E.sv2State.channels['4:2'], Object.keys(E.sv2State.channels));
}
// the log read again (its in-place rotation): rejects, and the last session's lines
{
  const { E, clock, log } = engine(); let t = clock.now - 600e3;
  log(open(t, 1, 2, 'qq.white1', '192.168.50.43'));
  for (let s = 1; s <= 5; s++) log(share(t += 5000, 1, 2, s));
  log(reject(t += 1000, 1, 2)); log(reject(t += 1000, 1, 2));
  clock.now = t + 1000; E.sv2Ingest();
  const before = row(E, 'white1').rejected;
  E.sv2State.offset = 0; E.sv2Ingest();
  report('reading the log again counts no reject twice', row(E, 'white1').rejected === before, { before, after: row(E, 'white1').rejected });
  // the pool restarts; the miner is back on the same id, no share of its own yet; the log is read again
  log('[entrypoint] pool_sv2 stopped; starting it again in 5 s\n[entrypoint] starting pool_sv2\n');
  t += 20000; log(open(t, 1, 2, 'qq.white1', '192.168.50.43'));
  clock.now = t + 500; E.sv2Ingest(); E.sv2State.offset = 0; E.sv2Ingest();
  const ch = E.sv2State.channels['1:2'];
  report('...nor puts the last session\'s shares or rejects on the new channel', ch && ch.accepted === 0 && ch.rejected === 0, ch && { accepted: ch.accepted, rejected: ch.rejected });
}
// a rescan (the in-place rotation) past an old pool restart: the live session's records stay
{
  const { E, clock, log } = engine(); let t = clock.now - 900e3;
  log(open(t, 1, 2, 'qq.white1', '192.168.50.43'));
  for (let s = 1; s <= 20; s++) log(share(t += 5000, 1, 2, s));
  log('[entrypoint] pool_sv2 stopped; starting it again in 5 s\n[entrypoint] starting pool_sv2\n');
  t += 20000; log(open(t, 1, 2, 'qq.white1', '192.168.50.43'));
  for (let s = 0; s < 30; s++) log(share(t += 5000, 1, 2, s));
  clock.now = t + 1000; E.sv2Ingest();
  const ch = E.sv2State.channels['1:2'];
  const before = { accepted: ch.accepted, round: E.sv2State.roundWork, shares: E.sv2State.shares.length };
  E.sv2State.offset = 0; E.sv2Ingest();
  const ch2 = E.sv2State.channels['1:2'];
  const after = { accepted: ch2 && ch2.accepted, round: E.sv2State.roundWork, shares: E.sv2State.shares.length, same: ch2 === ch };
  report('a rescan past an old pool restart keeps the live record and counts nothing twice',
    after.same && after.accepted === 30 && after.round === before.round && after.shares === before.shares, { before, after });
  report('...the old session is a closed record, set aside', Object.keys(E.sv2State.channels).some((k) => k.startsWith('was-')), Object.keys(E.sv2State.channels));
}
console.log(bad ? `\n${bad} FAILED` : '\nall SV2 log-reading checks passed');
process.exit(bad ? 1 : 0);
