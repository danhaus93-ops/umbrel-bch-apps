#!/usr/bin/env node
// 1.5.10: an SV2 miner back on a restarted pool stays on the Crew.
//
// Gavin (2026-12-19), LoneStrike Cash 1.5.9: "Miner dont automatically
// reconnect. Although its webpage shows it connected!" The app had restarted
// (every container up 52 minutes). The pool's log showed his NerdQAxe back
// within seconds of the restart -- "downstream address downstream_id=1
// ip=192.168.50.43", then OpenExtendedMiningChannel.Success(request_id: 1,
// channel_id: 2) -- and it mined. But a new pool_sv2 numbers connections and
// channels from 1 again, so the first miner back gets the very
// downstream_id:channel_id the last session gave it, with its share sequence
// numbers starting over. The engine dropped any share whose number was not
// above the highest it had seen on that id (its replay guard), so every share
// of the new session was a "replay" of the old one: the Crew showed the miner
// offline, last share frozen at the restart, until the new numbers would have
// climbed past the old ones, hours later.
//
// Replays the log exactly as the pool writes it, as the engine reads it:
//   - after an engine restart (the whole tail at once, as in Gavin's case),
//   - live (the old session first, the restart and the new session appended),
//   - read again (a rescan after the log is rotated in place) changes nothing,
//   - a different miner on the reused id gets a clean record of its own.
//
// Uses the shipped engine from server.js, as run_tests.js does.
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const SERVER = process.argv[2] || path.join(__dirname, '../../sslabs-solostrike-cash/dashboard/server.js');
const src = fs.readFileSync(SERVER, 'utf8');
const start = src.indexOf('const SV2_RESETS_FILE');
const end = src.indexOf('// pool.status is several JSON objects');
if (start < 0 || end < 0) { console.error('engine markers not found'); process.exit(2); }
// no timers here: drop setInterval(...) calls, multi-line bodies included
const core = (() => {
  const out = [];
  let depth = 0;
  for (const l of src.slice(start, end).split('\n')) {
    if (depth === 0 && l.trim().startsWith('setInterval(')) {
      depth = Math.max(0, (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length);
      continue;
    }
    if (depth > 0) { depth = Math.max(0, depth + (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length); continue; }
    out.push(l);
  }
  return out.join('\n');
})();

// ---- the pool's log, as Gavin's showed it ------------------------------------
const D1 = 0xffffn << 208n;
const iso = (ms) => new Date(ms).toISOString().replace('Z', '000Z');
const T = (hms) => Date.parse('2026-12-19T' + hms + 'Z');
let salt = 1;
function hashFor(diff) {                 // a share hash whose difficulty is diff
  const h = (D1 / BigInt(Math.max(1, Math.round(diff)))) - BigInt(salt++);
  return h.toString(16).padStart(64, '0');
}
function session(ident, ip, openAt, from, to, every, seq0, best) {
  const L = [
    '[entrypoint] starting pool_sv2',
    `${iso(openAt - 300)}  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=1 ip=${ip}`,
    `${iso(openAt - 100)}  INFO pool_sv2::channel_manager::mining_message_handler: Received OpenExtendedMiningChannel: OpenExtendedMiningChannel(request_id: 1, user_identity: ${ident}, nominal_hash_rate: 5450000000000.0, max_target: U256(ff), min_extranonce_size: 4)`,
    `${iso(openAt)}  INFO pool_sv2::channel_manager::mining_message_handler: Sending OpenExtendedMiningChannel.Success (downstream_id: 1): OpenExtendedMiningChannelSuccess(request_id: 1, channel_id: 2, target: U256(00000000005471473ea9ced93d5b55b5bc90015607b21b4dace0124d0e718e98), extranonce_size: 16, extranonce_prefix: B032(01000000), group_channel_id: 1)`,
  ];
  let seq = seq0, n = 0;
  for (let t = from; t <= to; t += every, seq++, n++) {
    if (seq % 10 === 0) {
      // every 10th share is acknowledged in a batch, without a valid-share line
      L.push(`${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: SubmitSharesSuccess(channel_id=2, last_sequence_number=${seq}, new_submits_accepted_count=10, new_shares_sum=0)`);
      continue;
    }
    const d = n === 7 ? best : 4377 * (1 + (n % 5));
    L.push(`${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: valid share | downstream_id: 1, channel_id: 2, sequence_number: ${seq}, share_hash: ${hashFor(d)}, share_work: 4377.0`);
  }
  return L;
}
const ADDR = 'qqfmmzsm';
// the session before the restart: hours of shares, sequence numbers far up
const before = session(ADDR + '.white1', '192.168.50.43', T('11:00:00'), T('11:00:01'), T('15:21:00'), 4000, 61000, 73.25e6);
const restart = ['[entrypoint] pool_sv2 stopped; starting it again in 5 s'];
// the session after: the same miner back on downstream 1, channel 2, numbers from 0
const after = session(ADDR + '.white1', '192.168.50.43', T('15:21:19.957'), T('15:21:22'), T('15:44:40'), 4000, 0, 2.2e6);
const NOW = '2026-12-19T15:45:00Z';

function run(name, steps, check) {
  const dir = fs.mkdtempSync('/tmp/sv2r-');
  const pooldir = fs.mkdtempSync('/tmp/sv2rp-');
  fs.mkdirSync(path.join(pooldir, 'config'), { recursive: true });
  fs.writeFileSync(path.join(dir, 'payout_address'), 'x');
  fs.writeFileSync(path.join(dir, 'sv2_blocks.jsonl'), '');
  fs.writeFileSync(path.join(dir, 'pool_sv2.log'), '');
  const js = `
    const fs = require('fs'); const path = require('path');
    const SV2_DIR = ${JSON.stringify(dir)}; const POOL_DIR = ${JSON.stringify(pooldir)};
    const SV2_ADDR_FILE = path.join(SV2_DIR, 'payout_address');
    const SV2_LOG_FILE  = path.join(SV2_DIR, 'pool_sv2.log');
    const SV2_BLOCKS_FILE = path.join(SV2_DIR, 'sv2_blocks.jsonl');
    ${core}
    const out = [];
    const steps = ${JSON.stringify(steps)};
    for (const st of steps) {
      Date.now = () => Date.parse(st.now);
      if (st.append) fs.appendFileSync(SV2_LOG_FILE, st.append.join('\\n') + '\\n');
      if (st.rescan) sv2State.offset = 0;
      const s = sv2Stats();
      out.push({ rows: s.workerList.map((w) => ({ name: w.name, last: w.last, idle: w.idle, accepted: w.accepted,
                                                  best: w.best, ip: w.ip, firstSeen: w.firstSeen })),
                 accepted: s.accepted });
    }
    console.log(JSON.stringify(out));
  `;
  const f = path.join(dir, 'run.js');
  fs.writeFileSync(f, js);
  let res;
  try { res = JSON.parse(execFileSync('node', [f], { encoding: 'utf8' }).trim().split('\n').pop()); }
  catch (e) { res = null; console.log(String(e.stdout || '') + String(e.stderr || '')); }
  const fails = res ? check(res) : ['the engine did not run'];
  console.log(`${fails.length ? 'FAIL' : 'PASS'}  ${name}${fails.length ? ': ' + fails.join('; ') : ''}`);
  return fails.length;
}

const sec = (hms) => Math.floor(T(hms) / 1000);
const lastAfter = (() => {                 // the new session's last valid-share line
  const ls = after.filter((l) => l.includes('valid share')).pop();
  return Math.floor(Date.parse(ls.slice(0, 27).replace(/(\.\d{3})\d{3}Z$/, '$1Z')) / 1000);
})();
const validAfter = after.filter((l) => l.includes('valid share')).length;

function onCrew(res, label) {
  const f = [];
  const rows = res.rows.filter((r) => r.name === 'white1');
  if (rows.length !== 1) f.push(`${label}: ${rows.length} white1 rows (want 1)`);
  const r = rows[0] || {};
  if (r.last !== lastAfter) f.push(`${label}: last share ${r.last ? new Date(r.last * 1000).toISOString() : r.last}, want the new session's ${new Date(lastAfter * 1000).toISOString()}`);
  if (r.idle) f.push(`${label}: idle`);
  if (r.ip !== '192.168.50.43') f.push(`${label}: ip ${r.ip}`);
  if (r.firstSeen !== sec('15:21:19')) f.push(`${label}: on since ${r.firstSeen ? new Date(r.firstSeen * 1000).toISOString() : r.firstSeen}, want the reconnect at 15:21:19`);
  if (r.accepted !== validAfter) f.push(`${label}: ${r.accepted} accepted, want the new session's ${validAfter}`);
  return f;
}

let failures = 0;
// Gavin's case: the engine restarted with the pool and read the whole tail
failures += run('after an app restart, the miner back on the reused id is on the Crew, mining',
  [{ now: NOW, append: [...before, ...restart, ...after] }],
  (res) => onCrew(res[0], 'restart'));
// the engine running all along: the restart and the new session arrive live
failures += run('live: the pool restarts under a running engine',
  [{ now: '2026-12-19T15:21:05Z', append: before }, { now: '2026-12-19T15:32:00Z', append: [...restart, ...after.slice(0, 160)] },
   { now: NOW, append: after.slice(160) }],
  (res) => {
    const f = [];
    const w0 = res[0].rows.find((r) => r.name === 'white1');
    if (!w0 || w0.idle) f.push('before the restart: white1 not on the Crew');
    const w1 = res[1].rows.filter((r) => r.name === 'white1');
    if (w1.length !== 1 || w1[0].last < sec('15:31:00') || w1[0].idle) f.push(`10 minutes after the restart: ${JSON.stringify(w1)}`);
    return f.concat(onCrew(res[2], 'live'));
  });
// a rescan after the log is rotated in place reads it all again: nothing changes
failures += run('reading the log again changes nothing',
  [{ now: NOW, append: [...before, ...restart, ...after] }, { now: NOW, rescan: true }],
  (res) => {
    const f = onCrew(res[1], 'rescan');
    if (res[1].accepted !== res[0].accepted) f.push(`pool accepted ${res[0].accepted} -> ${res[1].accepted}`);
    return f;
  });
// a different miner takes the reused id: its own record, not the last one's
const other = after.map((l) => l.replace(ADDR + '.white1', ADDR + '.black2').replace('192.168.50.43', '192.168.50.44'));
failures += run('a different miner on the reused id starts clean',
  [{ now: NOW, append: [...before, ...restart, ...other] }],
  (res) => {
    const f = [];
    const b = res[0].rows.find((r) => r.name === 'black2');
    const w = res[0].rows.find((r) => r.name === 'white1');
    if (!b || b.idle || b.last !== lastAfter) f.push(`black2 ${JSON.stringify(b)}`);
    if (b && b.best >= 73e6) f.push(`black2 inherited white1's best (${b.best})`);
    if (b && b.accepted !== validAfter) f.push(`black2 ${b.accepted} accepted, want ${validAfter}`);
    if (b && b.ip !== '192.168.50.44') f.push(`black2 ip ${b.ip}`);
    if (!w || w.last !== sec('15:20:57') || w.ip !== null) f.push(`white1 (gone since the restart) ${JSON.stringify(w)}`);
    return f;
  });
process.exit(failures ? 1 : 0);
