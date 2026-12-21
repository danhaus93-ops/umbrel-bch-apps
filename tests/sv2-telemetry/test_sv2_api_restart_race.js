#!/usr/bin/env node
// 1.5.18: a poll of the SV2 pool's API that was still out when the pool
// restarted does not bring the old pool's channels back.
//
// A CI run of the lifecycle test (real miners through restarts) showed white1
// back on the Crew at its old count, 25, right after a pool restart. The
// engine drops the API's last answer when the log shows the restart, but a
// poll takes up to a few seconds (longer while the pool shuts down): one that
// started before the restart came back after the drop with the old pool's
// channels, put them back, and marked them fresh. The pool numbers its
// connections and channels from 1 again, so the miners back on those ids took
// the old ones' names and share counts until the next poll.
//
// Replays it on the shipped engine (server.js), as test_sv2_pool_restart.js:
//   - the old pool's answer taken; the restart and the new session read
//   - the poll that started before the restart comes back: refused, and the
//     Crew shows each miner's new session, not the last one's count or name
//   - the next poll, from the new pool: taken, its names on the right rows
//   - an engine that starts after the restart (it reads the whole log at
//     once), and a rescan of the log, refuse no poll made after they read it
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const SERVER = process.argv[2] || path.join(__dirname, '../../sslabs-solostrike-cash/dashboard/server.js');
const src = fs.readFileSync(SERVER, 'utf8');
const start = src.indexOf('const SV2_RESETS_FILE');
const end = src.indexOf('// pool.status is several JSON objects');
if (start < 0 || end < 0) { console.error('engine markers not found'); process.exit(2); }
const core = (() => {
  const out = [];
  let depth = 0;
  for (const l of src.slice(start, end).split('\n')) {
    if (depth === 0 && (l.trim().startsWith('setInterval(') || l.trim().startsWith('setTimeout('))) {
      depth = Math.max(0, (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length);
      continue;
    }
    if (depth > 0) { depth = Math.max(0, depth + (l.match(/\(/g) || []).length - (l.match(/\)/g) || []).length); continue; }
    out.push(l);
  }
  return out.join('\n');
})();

const iso = (ms) => new Date(ms).toISOString().replace('Z', '000Z');
const T = (hms) => Date.parse('2026-12-21T' + hms + 'Z');
let salt = 1;
const hash = () => (0xffffn << 200n) - BigInt(salt++);
const ADDR = 'bchreg:qz90sms26t3urqpt99j5l2jkq93ks5zfyggkrfy8qa';
const H = 'INFO pool_sv2::channel_manager::mining_message_handler:';

// a standard channel (its opening is not logged) and an extended one (it is)
function std(ds, ip, at, n, every) {
  const L = [`${iso(at - 400)}  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=${ds} ip=${ip}`];
  for (let i = 1; i <= n; i++) {
    L.push(`${iso(at + i * every)}  ${H} SubmitSharesStandard: valid share | downstream_id: ${ds}, channel_id: 1, sequence_number: ${i}, share_hash: ${hash().toString(16).padStart(64, '0')}, share_work: 0.00622`);
  }
  return L;
}
function ext(ds, ip, at, n, every) {
  const L = [
    `${iso(at - 400)}  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=${ds} ip=${ip}`,
    `${iso(at - 200)}  ${H} Received OpenExtendedMiningChannel: OpenExtendedMiningChannel(request_id: 1, user_identity: ${ADDR}.translator-proxy, nominal_hash_rate: 200000, max_target: U256(00))`,
    `${iso(at)}  ${H} Sending OpenExtendedMiningChannel.Success (downstream_id: ${ds}): OpenExtendedMiningChannelSuccess(request_id: 1, channel_id: 1, target: U256(00))`,
  ];
  for (let i = 1; i <= n; i++) {
    L.push(`${iso(at + i * every)}  ${H} SubmitSharesExtended: valid share | downstream_id: ${ds}, channel_id: 1, sequence_number: ${i}, share_hash: ${hash().toString(16).padStart(64, '0')}, share_work: 0.00023`);
  }
  return L;
}
// the old pool: white1 on 1:1 (25 shares), the translator on 2:1 (66)
const OLD = ['[entrypoint] starting pool_sv2', ...std(1, '172.18.0.10', T('15:33:40'), 25, 1500), ...ext(2, '172.18.0.11', T('15:33:20'), 66, 800)];
const oldAnswer = {
  '1:1': { identity: ADDR + '.white1', name: 'white1', accepted: 25, rejected: 0, best: 0, nominal: 8e6, reasons: {}, workSum: null },
  '2:1': { identity: ADDR + '.translator-proxy', name: 'translator-proxy', accepted: 66, rejected: 0, best: 0, nominal: 2e5, reasons: {}, workSum: null },
};
// the restart; the miners back in the other order: the translator on 1:1 now, white1 on 2:1
const RESTART = ['[entrypoint] pool_sv2 stopped; starting it again in 5 s', '[entrypoint] starting pool_sv2',
  `${iso(T('15:35:30'))}  INFO pool_sv2::channel_manager: Required template data received, ready to accept connections`];
const NEW = [...ext(1, '172.18.0.11', T('15:35:33'), 5, 900), ...std(2, '172.18.0.10', T('15:35:34'), 4, 1500)];
const newAnswer = {
  '1:1': { identity: ADDR + '.translator-proxy', name: 'translator-proxy', accepted: 5, rejected: 0, best: 0, nominal: 2e5, reasons: {}, workSum: null },
  '2:1': { identity: ADDR + '.white1', name: 'white1', accepted: 4, rejected: 0, best: 0, nominal: 8e6, reasons: {}, workSum: null },
};

function run(name, steps, check) {
  const dir = fs.mkdtempSync('/tmp/sv2race-');
  const pooldir = fs.mkdtempSync('/tmp/sv2racep-');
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
    const keys = (a) => new Set(Object.keys(a).map((k) => k.split(':')[0]));
    for (const st of steps) {
      Date.now = () => Date.parse(st.now);
      if (st.append) fs.appendFileSync(SV2_LOG_FILE, st.append.join('\\n') + '\\n');
      if (st.rescan) sv2State.offset = 0;
      let took = null;
      if (st.answer) {
        const a = JSON.parse(JSON.stringify(st.answer));
        took = sv2ApiTake(a, keys(a), keys(a), Date.parse(st.from), Date.parse(st.from) - SV2_API_LAG_MS);
      }
      const s = sv2Stats();
      out.push({ took, rows: s.workerList.map((w) => ({ name: w.name, ip: w.ip, accepted: w.accepted, idle: w.idle, last: w.last })) });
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

const live = (r) => r.rows.filter((w) => !w.idle && w.ip);
let failures = 0;
failures += run('a poll still out when the pool restarted does not bring the old channels back', [
  // the old pool, read, and its answer taken
  { now: '2026-12-21T15:34:30Z', append: OLD, answer: oldAnswer, from: '2026-12-21T15:34:28Z' },
  // the restart and the new session, read
  { now: '2026-12-21T15:35:41Z', append: [...RESTART, ...NEW] },
  // the poll that started at 15:34:58, before the restart, comes back now
  { now: '2026-12-21T15:35:42Z', answer: oldAnswer, from: '2026-12-21T15:34:58Z' },
  // the next one, from the new pool
  { now: '2026-12-21T15:35:52Z', answer: newAnswer, from: '2026-12-21T15:35:50Z' },
], (res) => {
  const f = [];
  if (res[0].took !== true) f.push('the old pool\'s answer, before the restart, was not taken');
  if (res[2].took !== false) f.push('the poll from before the restart was taken after it');
  const after = live(res[2]);
  const old = after.filter((w) => w.accepted >= 25);
  if (old.length) f.push(`after the restart, rows at the old counts: ${JSON.stringify(old)}`);
  const w1 = after.find((w) => w.ip === '172.18.0.10'), tp = after.find((w) => w.ip === '172.18.0.11');
  if (!w1 || w1.accepted !== 4) f.push(`white1's connection: ${JSON.stringify(w1)} (want its new session's 4)`);
  if (!tp || tp.accepted !== 5) f.push(`the translator's connection: ${JSON.stringify(tp)} (want its new session's 5)`);
  if (w1 && w1.name === 'translator-proxy') f.push('white1\'s connection under the translator\'s old name');
  if (res[3].took !== true) f.push('the new pool\'s answer was not taken');
  const n1 = live(res[3]).find((w) => w.ip === '172.18.0.10'), n2 = live(res[3]).find((w) => w.ip === '172.18.0.11');
  if (!n1 || n1.name !== 'white1' || n1.accepted !== 4) f.push(`with the new pool's answer, white1: ${JSON.stringify(n1)}`);
  if (!n2 || n2.name !== 'translator-proxy' || n2.accepted !== 5) f.push(`with the new pool's answer, the translator: ${JSON.stringify(n2)}`);
  return f;
});
failures += run('an engine started after the restart, and a rescan, refuse no poll made after they read the log', [
  // the engine starts a minute after the restart: the whole log at once, no poll yet
  { now: '2026-12-21T15:36:30Z', append: [...OLD, ...RESTART, ...NEW] },
  { now: '2026-12-21T15:36:33Z', answer: newAnswer, from: '2026-12-21T15:36:32Z' },
  // the log read again (rotated in place): its old restart is history
  { now: '2026-12-21T15:36:40Z', rescan: true, answer: newAnswer, from: '2026-12-21T15:36:38Z' },
], (res) => {
  const f = [];
  if (res[1].took !== true) f.push('the first poll after the engine read the log was refused');
  if (res[2].took !== true) f.push('a poll after a rescan was refused');
  for (const i of [1, 2]) {
    const n1 = res[i].rows.find((w) => w.ip === '172.18.0.10'), n2 = res[i].rows.find((w) => w.ip === '172.18.0.11');
    if (!n1 || n1.name !== 'white1' || n1.accepted !== 4) f.push(`step ${i}, white1: ${JSON.stringify(n1)}`);
    if (!n2 || n2.name !== 'translator-proxy' || n2.accepted !== 5) f.push(`step ${i}, the translator: ${JSON.stringify(n2)}`);
  }
  return f;
});
process.exit(failures ? 1 : 0);
