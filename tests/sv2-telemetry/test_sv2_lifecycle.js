#!/usr/bin/env node
'use strict';
/* test_sv2_lifecycle.js -- LoneStrike Cash's SV2 Crew through restarts,
 * reconnects and resets, on the REAL engine (server.js).
 *
 * Every SV2 bug that reached a user so far happened on the way through a
 * restart or a reconnect, where no test went: the Crew showing a mining miner
 * offline after the app restarted (1.5.10), and after it (1.5.11's scan):
 *   - after "Reset share stats", a miner that reconnected -- or every miner,
 *     after a pool restart -- read 0 accepted for hours (and Strike Velocity's
 *     SV2 bars lay flat): the reset's baseline was kept per worker NAME
 *   - in the first seconds after a pool restart, the pool API's answer from
 *     before it was put on whichever miner came back first on a reused id:
 *     the old miner's name and share count
 *   - a block the node refused was listed in Blocks Found (and celebrated)
 *   - an SV2 block that lost its height stayed "confirmed" forever
 *
 * This boots server.js against a fake SV2 pool -- its log, written line for
 * line in pool_sv2's own formats (sv2-apps v0.9.2), and its monitoring API --
 * and a fake node, then walks each case the way it happens on an Umbrel, and
 * reads /api/status as LoneStrike's dashboard does (every 5 s).
 *
 * CI only (needs node + the dashboard's express; run.sh installs it).
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const { spawn } = require('child_process');

const DASH = path.join(__dirname, '..', '..', 'sslabs-solostrike-cash', 'dashboard');
const SERVER = process.env.CASH_ENGINE || path.join(DASH, 'server.js');
const ADDR = 'bitcoincash:qr6m7j9njldwwzlg9v7v53unlr4jkmx6eylep8ekg2';
const KEY = 'p'.repeat(64);
const results = [];
const check = (scn, name, cond, detail) => {
  results.push({ scn, name, ok: !!cond, detail: cond ? undefined : detail });
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---- the pool's log, in pool_sv2's own words --------------------------------
const iso = (ms) => new Date(ms).toISOString().replace('Z', '000Z');
const D1 = 0xffffn << 208n;
let salt = 1;
const hashFor = (d) => ((D1 / BigInt(Math.max(1, Math.round(d)))) - BigInt(salt++)).toString(16).padStart(64, '0');
const POOL = {
  start: () => '[entrypoint] starting pool_sv2',
  stop: () => '[entrypoint] pool_sv2 stopped; starting it again in 5 s',
  addr: (t, ds, ip) => `${iso(t)}  INFO pool_sv2::channel_manager: LoneStrike: downstream address downstream_id=${ds} ip=${ip}`,
  openReq: (t, ident) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: Received OpenExtendedMiningChannel: OpenExtendedMiningChannel(request_id: 1, user_identity: ${ident}, nominal_hash_rate: 5450000000000.0, max_target: U256(ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff), min_extranonce_size: 4)`,
  openOk: (t, ds, ch) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: Sending OpenExtendedMiningChannel.Success (downstream_id: ${ds}): OpenExtendedMiningChannelSuccess(request_id: 1, channel_id: ${ch}, target: U256(00000000005471473ea9ced93d5b55b5bc90015607b21b4dace0124d0e718e98), extranonce_size: 16, extranonce_prefix: B032(01000000), group_channel_id: 1)`,
  share: (t, ds, ch, seq, diff = 9000) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: valid share | downstream_id: ${ds}, channel_id: ${ch}, sequence_number: ${seq}, share_hash: ${hashFor(diff)}, share_work: 4377.0 ✅`,
  openStdReq: (t, ident) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: Received OpenStandardMiningChannel: OpenStandardMiningChannel(request_id: 10, user_identity: ${ident}, nominal_hash_rate: 8383508, max_target: U256(ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff))`,
  shareStd: (t, ds, ch, seq) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesStandard: valid share | downstream_id: ${ds}, channel_id: ${ch}, sequence_number: ${seq}, share_hash: ${hashFor(9000)}, share_work: 0.0019 ✅`,
  // what came in, which the pool says right before its verdict, and a verdict that is a no (1.5.57)
  got: (t, ch, seq, time) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: Received SubmitSharesExtended: SubmitSharesExtended(channel_id=${ch}, sequence_number=${seq}, job_id=3, nonce=0xdb718a70, ntime=${time}, version=0x20794000, extranonce=B032(00000000000000000000000000000000))`,
  no: (t, ds, ch, seq, code) => `${iso(t)} ERROR pool_sv2::channel_manager::mining_message_handler: SubmitSharesError: downstream_id: ${ds}, channel_id: ${ch}, sequence_number: ${seq}, error_code: ${code} ❌`,
  ack: (t, ch, seq) => `${iso(t)}  INFO pool_sv2::channel_manager::mining_message_handler: SubmitSharesExtended: SubmitSharesSuccess(channel_id: ${ch}, last_sequence_number: ${seq}, new_submits_accepted_count: 10, new_shares_sum: 43770) ✅`,
};
// One miner's connection: its open lines, then shares every `every` ms.
function session({ ds, ch, ident, ip, openAt, from, to, every = 4000, seq0 = 0, best }) {
  const L = [POOL.addr(openAt - 300, ds, ip), POOL.openReq(openAt - 100, ident), POOL.openOk(openAt, ds, ch)];
  let seq = seq0, n = 0;
  for (let t = from; t <= to; t += every, seq++, n++) {
    if (seq % 10 === 9) { L.push(POOL.ack(t, ch, seq)); continue; }   // every 10th: a batch ack, no share line
    L.push(POOL.share(t, ds, ch, seq, best && n === 3 ? best : 9000));
  }
  return { lines: L, shares: seq - seq0, lastSeq: seq - 1 };
}
const sharesOnly = (o) => { const s = session(o); s.lines = s.lines.slice(3); return s; };

// ---- the pool's monitoring API -----------------------------------------------
function fakeMonitor() {
  let clients = null;          // null: the API is down
  const srv = http.createServer((req, res) => {
    if (!clients) { req.socket.destroy(); return; }
    const u = new URL(req.url, 'http://x');
    res.setHeader('Content-Type', 'application/json');
    if (u.pathname === '/api/v1/clients') {
      return res.end(JSON.stringify({ items: Object.keys(clients).map((id) => ({ client_id: Number(id) })), total: Object.keys(clients).length }));
    }
    const m = u.pathname.match(/^\/api\/v1\/clients\/(\d+)\/channels$/);
    if (m && clients[m[1]]) return res.end(JSON.stringify({ extended_channels: clients[m[1]], standard_channels: [] }));
    res.statusCode = 404; res.end('{}');
  });
  const chan = (channel_id, user_identity, accepted, { rejected = 0, best = 0, work, blocks = 0 } = {}) => ({
    channel_id, user_identity, nominal_hashrate: 5.45e12, shares_accepted: accepted, shares_rejected: rejected,
    shares_rejected_by_reason: {}, best_diff: best, blocks_found: blocks, target_hex: '00', expected_shares_per_minute: 18,
    share_work_sum: work != null ? work : accepted * 4377,
  });
  return new Promise((resolve) => srv.listen(0, '127.0.0.1', () => resolve({
    port: srv.address().port, chan,
    set: (c) => { clients = c; },
    close: () => new Promise((r) => { srv.closeAllConnections && srv.closeAllConnections(); srv.close(r); }),
  })));
}

// ---- the node ------------------------------------------------------------------
function fakeNode({ tip = 942200, headers = {} } = {}) {
  const calls = [];
  const srv = http.createServer((req, res) => {
    let b = '';
    req.on('data', (c) => { b += c; });
    req.on('end', () => {
      let r = {}; try { r = JSON.parse(b); } catch (_) {}
      const p = r.params || [];
      calls.push(r.method);
      let result = null, error = null;
      switch (r.method) {
        case 'getblockcount': result = tip; break;
        case 'getblockchaininfo': result = { chain: 'main', blocks: tip, headers: tip, difficulty: 4.2e11, initialblockdownload: false, pruned: false }; break;
        case 'validateaddress': result = { isvalid: true, address: p[0] }; break;
        case 'getblockhash': result = p[0].toString(16).padStart(64, '0'); break;
        case 'getblock': result = { hash: p[0], height: parseInt(p[0], 16), time: 1797700000, difficulty: 4.2e11, tx: ['cb'] }; break;
        case 'getrawtransaction': result = { txid: p[0], vout: [{ n: 0, value: 3.125, scriptPubKey: { addresses: ['bitcoincash:qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6a'] } }] }; break;
        case 'getblockheader': if (headers[p[0]] != null) result = { hash: p[0], confirmations: headers[p[0]] }; else error = { code: -5, message: 'Block not found' }; break;
        default: error = { code: -32601, message: 'Method not found' };
      }
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify({ result: error ? null : result, error, id: r.id }));
    });
  });
  return new Promise((resolve) => srv.listen(0, '127.0.0.1', () => resolve({ port: srv.address().port, calls, close: () => new Promise((r) => srv.close(r)) })));
}

// ---- the engine ----------------------------------------------------------------
function freePort() {
  return new Promise((res) => { const s = http.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
}
function dataDir() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'lsc-life-'));
  fs.mkdirSync(path.join(root, 'pool', 'logs'), { recursive: true });
  fs.mkdirSync(path.join(root, 'pool', 'config'), { recursive: true });
  fs.mkdirSync(path.join(root, 'sv2'), { recursive: true });
  fs.writeFileSync(path.join(root, 'pool', 'config', 'bch_address'), ADDR);
  fs.writeFileSync(path.join(root, 'sv2', 'payout_address'), ADDR);
  fs.writeFileSync(path.join(root, 'sv2', 'pool-config.toml'), 'monitoring_cache_refresh_secs = 15\n');
  fs.writeFileSync(path.join(root, 'sv2', 'pool_sv2.log'), '');
  fs.writeFileSync(path.join(root, 'sv2', 'sv2_blocks.jsonl'), '');
  return root;
}
async function boot(root, monPort, rpcPort) {
  const port = await freePort();
  const child = spawn(process.execPath, [SERVER], {
    cwd: DASH,
    env: Object.assign({}, process.env, {
      PORT: String(port), POOL_LOGDIR: path.join(root, 'pool', 'logs'), SV2_DIR: path.join(root, 'sv2'),
      RPC_HOST: '127.0.0.1', RPC_PORT: String(rpcPort), SV2_MON_URL: 'http://127.0.0.1:' + monPort, APP_PASSWORD: KEY,
    }),
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let out = '';
  child.stdout.on('data', (d) => { out += d; });
  child.stderr.on('data', (d) => { out += d; });
  const req = (method, p, body) => new Promise((resolve) => {
    const data = body ? JSON.stringify(body) : null;
    const r = http.request({ host: '127.0.0.1', port, path: p, method, timeout: 8000,
      headers: Object.assign({ 'content-type': 'application/json' }, method === 'POST' ? { 'x-api-key': KEY } : {}) }, (res) => {
      let d = ''; res.on('data', (c) => { d += c; }); res.on('end', () => { try { resolve(JSON.parse(d)); } catch (_) { resolve(null); } });
    });
    r.on('error', () => resolve(null)); r.on('timeout', () => { r.destroy(); resolve(null); });
    if (data) r.write(data); r.end();
  });
  for (let i = 0; i < 100 && !(await req('GET', '/health')); i++) await sleep(100);
  return {
    log: () => out, req,
    status: () => req('GET', '/api/status'),
    stop: () => new Promise((r) => { if (child.exitCode != null || child.signalCode != null) return r(); child.once('exit', r); child.kill(); }),
  };
}
const append = (root, lines) => fs.appendFileSync(path.join(root, 'sv2', 'pool_sv2.log'), lines.join('\n') + '\n');
const sv2Rows = (st) => ((st && st.workerList) || []).filter((w) => w.proto === 'SV2');
const rowOf = (st, name) => sv2Rows(st).find((w) => w.name === name) || null;
// what LoneStrike's dashboard makes of a row (api/src/cash/engine-bridge.js)
const online = (w) => !!w && w.last > 0 && Date.now() - w.last * 1000 < 120000 && !w.idle;
// the engine polls the pool's API every 10 s: wait for a poll after a change
const apiPoll = () => sleep(12500);
// What the API brings in shows a poll later, unless the engine missed that one answer (it
// gives the pool 1.5 s, and a busy runner took longer once: 1.5.24): then with the next.
// For what has to come, not for what must never show.
async function comes(look, ok, polls = 3) {
  let v;
  for (let i = 0; i < polls; i++) { await apiPoll(); v = await look(); if (ok(v)) break; }
  return v;
}

// =================================================================================
async function scenario(name, fn) {
  const mon = await fakeMonitor(), node = await fakeNode(fn.node || {}), root = dataDir();
  const ctx = { root, mon, node, engines: [] };
  ctx.boot = async () => { const e = await boot(root, mon.port, node.port); ctx.engines.push(e); return e; };
  try { await fn(ctx); }
  catch (e) { check(name, 'ran to the end', false, String(e && e.stack || e).slice(0, 600)); }
  finally {
    for (const e of ctx.engines) await e.stop();
    await mon.close(); await node.close();
    if (results.some((r) => r.scn === name && !r.ok)) {
      const tail = ctx.engines.length ? ctx.engines[ctx.engines.length - 1].log().split('\n').slice(-15).join('\n   ') : '';
      results.push({ scn: name, name: 'engine log (last lines)', ok: true, note: tail });
    }
  }
}

const S = {};

// 1. Gavin's 2026-12-19: the app restarts; the same miner is back on the same id
S['restart, the same miner back on the same id'] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = 'restart, the same miner back on the same id';
  const a = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: now - 900e3, from: now - 899e3, to: now - 60e3, seq0: 61000 });
  append(root, [POOL.start(), ...a.lines]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 3523, { rejected: 7, best: 8e6 })] });
  const e = await boot();
  await apiPoll();
  let st = await e.status();
  check(A, 'before: white1 on the Crew, online, at the pool API\'s count', online(rowOf(st, 'white1')) && rowOf(st, 'white1').accepted === 3523, rowOf(st, 'white1'));
  // the pool restarts: its API down for a moment, then up with nobody yet
  mon.set(null);
  append(root, [POOL.stop(), POOL.start()]);
  await sleep(6000);
  mon.set({});
  await apiPoll();
  const t = Date.now();
  const b = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: t - 20e3, from: t - 19e3, to: t - 1e3, every: 3000 });
  append(root, b.lines);
  st = await e.status();
  let w = rowOf(st, 'white1');
  check(A, 'right after: white1 is online, counting the new channel\'s shares only', online(w) && w.accepted === b.shares - Math.floor(b.shares / 10), w);
  mon.set({ 1: [mon.chan(2, 'qq.white1', b.shares, { best: 2e6 })] });
  await apiPoll();
  st = await e.status();
  w = rowOf(st, 'white1');
  check(A, 'once the API lists it: still one white1 row, at the new channel\'s count', sv2Rows(st).filter((r) => r.name === 'white1').length === 1 && w && w.accepted === b.shares, sv2Rows(st));
  check(A, 'with its IP', w && w.ip === '192.168.50.43', w && w.ip);
};

// 2. A different miner is first back on the reused id
S['restart, a different miner first back on the reused id'] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = 'restart, a different miner first back on the reused id';
  const a = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: now - 900e3, from: now - 899e3, to: now - 60e3, seq0: 61000 });
  append(root, [POOL.start(), ...a.lines]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 3523, { best: 8e6 })] });
  const e = await boot();
  await apiPoll();
  mon.set({});                                  // restarted: nobody yet
  append(root, [POOL.stop(), POOL.start()]);
  await apiPoll();
  const t = Date.now();
  const bk = session({ ds: 1, ch: 2, ident: 'qq.black2', ip: '192.168.50.44', openAt: t - 25e3, from: t - 24e3, to: t - 1e3, every: 3000 });
  const wh = session({ ds: 2, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: t - 22e3, from: t - 21e3, to: t - 2e3, every: 3000 });
  append(root, [...bk.lines, ...wh.lines].sort());
  let st = await e.status();
  const b = sv2Rows(st).find((r) => r.ip === '192.168.50.44');
  check(A, 'before the API lists them: the miner on the reused id is black2, with its own count', b && b.name === 'black2' && b.accepted < 50, b);
  mon.set({ 1: [mon.chan(2, 'qq.black2', bk.shares)], 2: [mon.chan(2, 'qq.white1', wh.shares)] });
  await apiPoll();
  st = await e.status();
  const w = rowOf(st, 'white1'), k = rowOf(st, 'black2');
  check(A, 'after: black2 at .44 and white1 at .43, both online, each at its own count',
    online(w) && online(k) && w.ip === '192.168.50.43' && k.ip === '192.168.50.44' && w.accepted === wh.shares && k.accepted === bk.shares, sv2Rows(st));
};

// 3. "Reset share stats", then a reconnect, then a pool restart
S['reset share counts, then a reconnect and a pool restart'] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = 'reset share counts, then a reconnect and a pool restart';
  const a = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: now - 900e3, from: now - 899e3, to: now - 90e3, seq0: 100 });
  append(root, [POOL.start(), ...a.lines]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 3523)] });
  const e = await boot();
  await apiPoll();
  await e.status();
  const r = await e.req('POST', '/api/reset', { scope: 'all', kind: 'counts' });
  let st = await e.status();
  check(A, 'the reset: white1 reads 0', r && r.ok && rowOf(st, 'white1') && rowOf(st, 'white1').accepted === 0, [r, rowOf(st, 'white1')]);
  // the miner drops and reconnects: a new connection, the same pool
  let t = Date.now();
  const c = session({ ds: 3, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: t - 30e3, from: t - 29e3, to: t - 1e3, every: 2000 });
  append(root, c.lines);
  mon.set({ 3: [mon.chan(2, 'qq.white1', c.shares)] });
  await apiPoll();
  st = await e.status();
  let w = rowOf(st, 'white1');
  check(A, 'after a reconnect: the new connection\'s shares count (not held at 0 by the reset)', w && w.accepted === c.shares, w);
  // the pool restarts (an app update)
  mon.set({});
  append(root, [POOL.stop(), POOL.start()]);
  await apiPoll();
  t = Date.now();
  const d = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: t - 30e3, from: t - 29e3, to: t - 1e3, every: 2000 });
  append(root, d.lines);
  mon.set({ 1: [mon.chan(2, 'qq.white1', d.shares)] });
  await apiPoll();
  st = await e.status();
  w = rowOf(st, 'white1');
  check(A, 'after a pool restart: counting again from the restart', w && w.accepted === d.shares && online(w), w);
};

// 4. The engine alone restarts (an engine-only update): the reset still holds
S['the engine restarts on its own: a count reset still holds'] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = 'the engine restarts on its own: a count reset still holds';
  const a = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: now - 900e3, from: now - 899e3, to: now - 60e3, seq0: 100 });
  append(root, [POOL.start(), ...a.lines]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 3523)] });
  let e = await boot();
  await apiPoll();
  await e.status();
  await e.req('POST', '/api/reset', { scope: 'all', kind: 'counts' });
  const t = Date.now();
  const more = sharesOnly({ ds: 1, ch: 2, ident: '', ip: '', openAt: 0, from: t - 50e3, to: t - 1e3, every: 2000, seq0: 2000 });
  append(root, more.lines);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 3523 + more.shares)] });
  await apiPoll();
  let st = await e.status();
  const before = rowOf(st, 'white1');
  await e.stop();
  e = await boot();
  await apiPoll();
  st = await e.status();
  const w = rowOf(st, 'white1');
  check(A, 'the same channel, after the engine restarts: the count since the reset, not since the channel opened',
    before && w && w.accepted === more.shares && before.accepted === more.shares, { before, after: w });
};

// 5. "Reset best", then a pool restart: the new channel's bests are new
S['reset best, then a pool restart'] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = 'reset best, then a pool restart';
  const a = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: now - 900e3, from: now - 899e3, to: now - 60e3, seq0: 100 });
  append(root, [POOL.start(), ...a.lines]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 3523, { best: 9e9 })] });
  const e = await boot();
  await apiPoll();
  await e.status();
  await e.req('POST', '/api/reset', { scope: 'all', kind: 'best' });
  let st = await e.status();
  check(A, 'the reset: white1\'s best is cleared', rowOf(st, 'white1') && !(rowOf(st, 'white1').best > 9001), rowOf(st, 'white1'));
  mon.set({});
  append(root, [POOL.stop(), POOL.start()]);
  await apiPoll();
  const t = Date.now();
  const b = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: t - 30e3, from: t - 29e3, to: t - 1e3, every: 2000 });
  append(root, b.lines);
  // its best share was one the log has no line for (the batch-acknowledged tenth): only the API knows it
  mon.set({ 1: [mon.chan(2, 'qq.white1', b.shares, { best: 4.4e7 })] });
  const w = await comes(async () => rowOf(await e.status(), 'white1'), (r) => r && Math.round(r.best) === 4.4e7);
  check(A, 'the new channel\'s best, from the API, counts (it is below the old record, and after the reset)', w && Math.round(w.best) === 4.4e7, w);
};

// 6. A miner whose shares the log does not show (regtest: every share a block)
S['a miner the pool API sees mining, with no share lines'] = async ({ root, mon, boot }) => {
  const A = 'a miner the pool API sees mining, with no share lines';
  const t = Date.now();
  append(root, [POOL.start(), POOL.addr(t - 5000, 1, '192.168.50.45'), POOL.openReq(t - 4000, 'qq.bitaxe3'), POOL.openOk(t - 3900, 1, 1)]);
  mon.set({ 1: [mon.chan(1, 'qq.bitaxe3', 4)] });
  const e = await boot();
  await apiPoll();
  mon.set({ 1: [mon.chan(1, 'qq.bitaxe3', 9)] });
  await apiPoll();
  const st = await e.status();
  const w = rowOf(st, 'bitaxe3');
  check(A, 'it is on the Crew, online, at the API\'s count', online(w) && w.accepted === 9 && w.ip === '192.168.50.45', sv2Rows(st));
};

// 7. STANDARD channels: their opening is never logged, so only the pool's API
// names them. A pool restart with the miners back on each other's ids, then
// the engine restarting (it reads the whole log back): each miner once, under
// its own name and IP, and no closed connection left as "sv2-1.2" (the real
// SV2 miners of tests/cash-app/test_cash_lifecycle.py found that one).
function stdSession({ ds, ch, ident, ip, from, to, every = 3000 }) {
  const L = [POOL.addr(from - 400, ds, ip), POOL.openStdReq(from - 300, ident)];
  let seq = 1;
  for (let t = from; t <= to; t += every) L.push(POOL.shareStd(t, ds, ch, seq++));
  return { lines: L, shares: seq - 1 };
}
S['standard channels: a pool restart with ids swapped, then the engine restarts'] = async ({ root, mon, boot }) => {
  const A = 'standard channels: a pool restart with ids swapped, then the engine restarts';
  const now = Date.now();
  const w1 = stdSession({ ds: 1, ch: 2, ident: 'e2e.white1', ip: '172.18.0.10', from: now - 600e3, to: now - 200e3 });
  const b1 = stdSession({ ds: 2, ch: 2, ident: 'e2e.black2', ip: '172.18.0.11', from: now - 590e3, to: now - 200e3 });
  append(root, [POOL.start(), ...[...w1.lines, ...b1.lines].sort()]);
  mon.set({ 1: [mon.chan(2, 'e2e.white1', w1.shares)], 2: [mon.chan(2, 'e2e.black2', b1.shares)] });
  let e = await boot();
  await apiPoll();
  // the pool restarts: black2 first back, on white1's old ids
  const t = Date.now();
  const b2 = stdSession({ ds: 1, ch: 2, ident: 'e2e.black2', ip: '172.18.0.12', from: t - 160e3, to: t - 1e3 });
  const w2 = stdSession({ ds: 2, ch: 2, ident: 'e2e.white1', ip: '172.18.0.13', from: t - 150e3, to: t - 1e3 });
  append(root, [POOL.stop(), POOL.start(), ...[...b2.lines, ...w2.lines].sort()]);
  mon.set({ 1: [mon.chan(2, 'e2e.black2', b2.shares)], 2: [mon.chan(2, 'e2e.white1', w2.shares)] });
  await apiPoll();
  let st = await e.status();
  const okRows = (x) => rowOf(x, 'white1') && rowOf(x, 'black2') && rowOf(x, 'white1').ip === '172.18.0.13'
    && rowOf(x, 'black2').ip === '172.18.0.12' && online(rowOf(x, 'white1')) && online(rowOf(x, 'black2'))
    && rowOf(x, 'white1').accepted === w2.shares && rowOf(x, 'black2').accepted === b2.shares;
  check(A, 'after the restart: each miner once, its own name, IP and count', okRows(st), sv2Rows(st));
  check(A, '...and no closed connection under a stand-in name', !sv2Rows(st).some((w) => /^sv2-/.test(w.name)), sv2Rows(st).map((w) => w.name));
  await e.stop();
  mon.set(null);                 // the API not read yet after the start
  e = await boot();
  st = await e.status();
  check(A, 'the moment the engine is back, before it reads the pool\'s API: the names it had (not sv2-N.N)',
    rowOf(st, 'white1') && rowOf(st, 'black2') && !sv2Rows(st).some((w) => /^sv2-/.test(w.name)), sv2Rows(st).map((w) => [w.name, w.ip]));
  mon.set({ 1: [mon.chan(2, 'e2e.black2', b2.shares)], 2: [mon.chan(2, 'e2e.white1', w2.shares)] });
  await apiPoll();
  st = await e.status();
  check(A, 'after the engine restarts too: the same', okRows(st), sv2Rows(st));
  check(A, '...still no stand-in names (it read the old sessions back)', !sv2Rows(st).some((w) => /^sv2-/.test(w.name)), sv2Rows(st).map((w) => [w.name, w.ip, w.last]));
};

// 8. The real-miner test's own sequence (tests/cash-app/test_cash_lifecycle.py),
// a standard channel (white1) and an extended one (the translator's), through
// a reconnect, two pool restarts with a share-count reset between, then the
// engine restarting while they mine
S['the real-miner sequence, then an engine restart'] = async ({ root, mon, boot }) => {
  const A = 'the real-miner sequence, then an engine restart';
  const ext = (o) => session(Object.assign({ ident: 'e2e-ext.translator-proxy', every: 1500 }, o));
  const now = Date.now(); const T = (s) => now - s * 1000;
  const s1w = stdSession({ ds: 1, ch: 2, ident: 'e2e.white1', ip: '172.18.0.10', from: T(900), to: T(800) });
  const s1x = ext({ ds: 2, ch: 2, ip: '172.18.0.11', openAt: T(895), from: T(894), to: T(600) });
  const s1r = stdSession({ ds: 3, ch: 2, ident: 'e2e.white1', ip: '172.18.0.10', from: T(790), to: T(600) });
  append(root, [POOL.start(), ...[...s1w.lines, ...s1x.lines, ...s1r.lines].sort()]);
  const s2x = ext({ ds: 1, ch: 2, ip: '172.18.0.10', openAt: T(580), from: T(579), to: T(400) });
  const s2w = stdSession({ ds: 2, ch: 2, ident: 'e2e.white1', ip: '172.18.0.11', from: T(570), to: T(400) });
  append(root, [POOL.stop(), POOL.start(), ...[...s2x.lines, ...s2w.lines].sort()]);
  const t = Date.now();
  const s3w = stdSession({ ds: 1, ch: 2, ident: 'e2e.white1', ip: '172.18.0.10', from: T(380), to: t - 1000 });
  const s3x = ext({ ds: 2, ch: 2, ip: '172.18.0.11', openAt: T(375), from: T(374), to: t - 1000 });
  append(root, [POOL.stop(), POOL.start(), ...[...s3w.lines, ...s3x.lines].sort()]);
  mon.set({ 1: [mon.chan(2, 'e2e.white1', s3w.shares)], 2: [mon.chan(2, 'e2e-ext.translator-proxy', s3x.shares)] });
  let e = await boot();
  await apiPoll();
  let st = await e.status();
  const good = (x) => online(rowOf(x, 'white1')) && online(rowOf(x, 'translator-proxy'))
    && rowOf(x, 'white1').ip === '172.18.0.10' && rowOf(x, 'translator-proxy').ip === '172.18.0.11'
    && !sv2Rows(x).some((w) => /^sv2-/.test(w.name)) && sv2Rows(x).length === 2;
  check(A, 'the engine reading it all: the two live miners, named, with their IPs, nothing else', good(st), sv2Rows(st).map((w) => [w.name, w.ip, w.accepted, w.last]));
  await e.stop();
  e = await boot();
  await apiPoll();
  st = await e.status();
  check(A, 'after the engine restarts: the same', good(st), sv2Rows(st).map((w) => [w.name, w.ip, w.accepted, w.last]));
  await sleep(6000);
  st = await e.status();
  check(A, '...and a poll later', good(st), sv2Rows(st).map((w) => [w.name, w.ip, w.accepted, w.last]));
};

// 9. Blocks: a refused submission is not a found block; a lost one is orphaned
const H = (n) => n.toString(16).padStart(64, '0');
const orphanHeaders = { [H(0xa1)]: -1, [H(0xa2)]: 12, [H(0xa3)]: 2 };
const blocksScenario = async ({ root, mon, boot }) => {
  const A = 'blocks: refused, lost, kept';
  fs.writeFileSync(path.join(root, 'pool', 'config', 'blocks.json'), JSON.stringify({ lastScanned: 942199, blocks: [
    { height: 942100, hash: H(0xa1), time: 1797600000, worker: 'SV2', state: 'confirmed', source: 'sv2-bridge', best: 1, solveDiff: 1 },
    { height: 942101, hash: H(0xa2), time: 1797600600, worker: 'SV2', state: 'inconclusive', source: 'sv2-bridge', best: 1, solveDiff: 1 },
    { height: 942198, hash: H(0xa3), time: 1797660000, worker: 'SV2', state: 'confirmed', source: 'sv2-bridge', best: 1, solveDiff: 1 },
    { height: 942050, hash: H(0xb1), time: 1797500000, worker: 'SV2', state: 'high-hash', source: 'sv2-bridge', best: 1, solveDiff: 1 },
  ] }));
  fs.writeFileSync(path.join(root, 'sv2', 'sv2_blocks.jsonl'), [
    { height: 942150, hash: H(0xc1), time: 1797630000, result: 'bad-prevblk' },
    { height: 942160, hash: H(0xc2), time: 1797636000, result: 'accepted' },
  ].map((r) => JSON.stringify(r)).join('\n') + '\n');
  mon.set({});
  const e = await boot();
  await sleep(11000);                      // the first block scan runs 8 s after start
  const st = await e.status();
  const by = (h) => (st && st.blockList || []).find((b) => b.height === h);
  check(A, 'a submission the node refused (bad-prevblk) is not listed', !by(942150), by(942150));
  check(A, 'one an earlier version listed (high-hash) is taken off', !by(942050), by(942050));
  check(A, 'the accepted one is', by(942160) && by(942160).state === 'confirmed', by(942160));
  check(A, 'a block off the main chain, six deep, is orphaned', by(942100) && by(942100).state === 'orphaned', by(942100));
  check(A, 'an inconclusive one the chain kept is confirmed', by(942101) && by(942101).state === 'confirmed', by(942101));
  check(A, 'one only two deep is not judged yet', by(942198) && by(942198).state === 'confirmed', by(942198));
};
blocksScenario.node = { tip: 942200, headers: orphanHeaders };
S['blocks: refused, lost, kept'] = blocksScenario;

// 10. 1.5.19: a hashrate rental, for the dashboard's "Crack the Vault" card: what
// it has done since the engine started, through connections that come and go,
// a block it finds, and the engine restarting; and never a home miner's
S['a rental: its shares, its work and its blocks'] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = 'a rental: its shares, its work and its blocks';
  const home = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: now - 600e3, from: now - 599e3, to: now - 2e3 });
  const r1 = session({ ds: 5, ch: 2, ident: 'qq.braiins', ip: '10.0.0.9', openAt: now - 60e3, from: now - 59e3, to: now - 2e3, every: 1500, best: 41.2e9 });
  const r2 = session({ ds: 6, ch: 2, ident: 'qq.braiins', ip: '10.0.0.9', openAt: now - 59e3, from: now - 58e3, to: now - 2e3, every: 1500 });
  append(root, [POOL.start(), ...home.lines, ...r1.lines, ...r2.lines]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 150, { work: 1e6 })], 5: [mon.chan(2, 'qq.braiins', 40, { work: 4e6 })], 6: [mon.chan(2, 'qq.braiins', 40, { work: 3e6 })] });
  let e = await boot();
  await apiPoll();
  let st = await e.status(), t0 = rowOf(st, 'braiins') && rowOf(st, 'braiins').rental;
  check(A, 'the rental has its tally; the home miner has none', t0 && rowOf(st, 'white1') && rowOf(st, 'white1').rental === undefined, sv2Rows(st).map((w) => [w.name, w.rental]));
  const lines = (o) => o.lines.filter((l) => l.includes('valid share')).length;
  check(A, 'every share the log names, with its difficulty', t0 && t0.tries.length === lines(r1) + lines(r2) && t0.tries.some((x) => Math.abs(x[2] / 41.2e9 - 1) < 0.01), t0 && [t0.tries.length, lines(r1) + lines(r2), Math.max(...t0.tries.map((x) => x[2]))]);
  check(A, 'numbered in order, timed', t0 && t0.tries.every((x, i) => x[0] === i + 1 && x[1] > now - 61e3 && x[1] <= now), t0 && t0.tries.slice(0, 3));
  // it works on: both connections credited more
  mon.set({ 1: [mon.chan(2, 'qq.white1', 160, { work: 1.1e6 })], 5: [mon.chan(2, 'qq.braiins', 50, { work: 5e6 })], 6: [mon.chan(2, 'qq.braiins', 45, { work: 3.5e6, rejected: 2 })] });
  await apiPoll();
  st = await e.status(); let t1 = rowOf(st, 'braiins').rental;
  check(A, 'its work and shares grow by what the pool credited both connections', Math.round(t1.w - t0.w) === 1.5e6 && t1.a - t0.a === 15 && t1.r - t0.r === 2, [t0.w, t1.w, t0.a, t1.a, t1.r]);
  // one connection drops, another opens: nothing is lost, nothing counted twice
  mon.set({ 1: [mon.chan(2, 'qq.white1', 170, { work: 1.2e6 })], 5: [mon.chan(2, 'qq.braiins', 55, { work: 5.4e6 })], 7: [mon.chan(2, 'qq.braiins', 3, { work: 2e5 })] });
  await apiPoll();
  st = await e.status(); let t2 = rowOf(st, 'braiins').rental;
  check(A, 'a connection that drops and one that opens: the total goes on', Math.round(t2.w - t1.w) === 6e5 && t2.a - t1.a === 8, [t1.w, t2.w, t1.a, t2.a]);
  // a block: the bridge hands it to the node, the rental's channel counts it
  const at = Math.floor(Date.now() / 1000);
  fs.appendFileSync(path.join(root, 'sv2', 'sv2_blocks.jsonl'), JSON.stringify({ height: 942201, hash: H(0xd1), time: at, result: 'accepted' }) + '\n');
  mon.set({ 1: [mon.chan(2, 'qq.white1', 170, { work: 1.2e6 })], 5: [mon.chan(2, 'qq.braiins', 56, { work: 5.5e6, blocks: 1 })], 7: [mon.chan(2, 'qq.braiins', 4, { work: 3e5 })] });
  st = await e.status();
  check(A, 'the block is listed at once', (st.blockList || []).some((b) => b.height === 942201), st.blockList);
  await apiPoll();
  st = await e.status();
  const b1 = (st.blockList || []).find((b) => b.height === 942201);
  check(A, 'and says which miner found it: the rental', b1 && b1.finder === 'braiins' && rowOf(st, 'braiins').rental.b === 1, b1);
  // the next one is the home miner's
  fs.appendFileSync(path.join(root, 'sv2', 'sv2_blocks.jsonl'), JSON.stringify({ height: 942203, hash: H(0xd2), time: Math.floor(Date.now() / 1000), result: 'accepted' }) + '\n');
  mon.set({ 1: [mon.chan(2, 'qq.white1', 171, { work: 1.21e6, blocks: 1 })], 5: [mon.chan(2, 'qq.braiins', 57, { work: 5.6e6, blocks: 1 })], 7: [mon.chan(2, 'qq.braiins', 4, { work: 3e5 })] });
  await e.status();
  await apiPoll();
  st = await e.status();
  const f = (h) => ((st.blockList || []).find((b) => b.height === h) || {}).finder;
  check(A, 'a block the home miner finds is the home miner\'s', f(942203) === 'white1' && f(942201) === 'braiins', [f(942201), f(942203)]);
  // the engine restarts while the rental mines on
  const last = rowOf(st, 'braiins').rental, boot0 = st.boot;
  await e.req('GET', '/api/status');
  await e.stop();
  mon.set({ 1: [mon.chan(2, 'qq.white1', 180, { work: 1.3e6, blocks: 1 })], 5: [mon.chan(2, 'qq.braiins', 60, { work: 6e6, blocks: 1 })], 7: [mon.chan(2, 'qq.braiins', 6, { work: 5e5 })] });
  e = await boot();
  await apiPoll();
  st = await e.status(); const t3 = rowOf(st, 'braiins') && rowOf(st, 'braiins').rental;
  check(A, 'after the engine restarts: a new start it says so about, with the work done meanwhile', st.boot !== boot0 && t3 && Math.round(t3.w) === 6e5 && t3.a === 5, [boot0, st.boot, last.w, t3 && [t3.w, t3.a]]);
  check(A, 'the blocks keep their finders', f(942203) === 'white1' && f(942201) === 'braiins', [f(942201), f(942203)]);
};

// 11. 1.5.20: Gavin's rental of 2026-12-22. A best share the log has no line for (the
// pool wrote none for one in ten) is among the rental's tries, once; and Closest
// Strike's best stays when the miner that made it leaves
S['a best share the log never had, and one whose miner has left'] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = 'a best share the log never had, and one whose miner has left';
  const old = session({ ds: 3, ch: 2, ident: 'qq.nicehash', ip: '10.0.0.8', openAt: now - 10800e3, from: now - 10799e3, to: now - 10700e3, best: 6.27e9 });
  const home = session({ ds: 1, ch: 2, ident: 'qq.white1', ip: '192.168.50.43', openAt: now - 600e3, from: now - 599e3, to: now - 2e3 });
  append(root, [POOL.start(), ...old.lines, ...home.lines]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 150, { best: 1.14e8 })] });
  const e = await boot();
  await apiPoll();
  let st = await e.status();
  check(A, 'a rental that ended three hours ago is off the Crew, its best share is still the best', !rowOf(st, 'nicehash') && st.sv2 && Math.abs(st.sv2.best / 6.27e9 - 1) < 0.001, [sv2Rows(st).map((w) => w.name), st.sv2]);
  check(A, '...with whose it was and when', st.sv2.bestBy && st.sv2.bestBy.name === 'nicehash' && Math.abs(st.sv2.bestBy.ts - (now - 10787e3) / 1000) < 5, st.sv2.bestBy);
  // a new one, whose best share only the pool's own count tells of
  const t = Date.now();
  const r = session({ ds: 5, ch: 2, ident: 'qq.braiins', ip: '10.0.0.9', openAt: t - 5e3, from: t - 4.5e3, to: t - 1e3, every: 500 });
  append(root, r.lines);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 153, { best: 1.14e8 })], 5: [mon.chan(2, 'qq.braiins', r.shares, { work: 4e6, best: 7.5e9 })] });
  await apiPoll();
  st = await e.status();
  let y = rowOf(st, 'braiins') && rowOf(st, 'braiins').rental;
  const logged = r.lines.filter((l) => l.includes('valid share')).length;
  const best = (z) => z.tries.map((x) => x[2]).sort((a, b) => b - a).slice(0, 3).map((d) => Math.round(d / 1e6));
  check(A, 'the rental has it among its tries, and the logged ones', y && y.tries.length === logged + 1 && best(y)[0] === 7500 && y.tries.every((x, i) => x[0] === i + 1 && x[1] >= y.t0), y && [y.tries.length, logged, y.tries]);
  check(A, 'and it is the best there is', st.sv2.best === 7.5e9 && rowOf(st, 'braiins').best === 7.5e9 && st.sv2.bestBy.name === 'braiins', st.sv2);
  // the next one is in the log: it is there once, and so is the first
  const a = Date.now();
  append(root, [POOL.share(a - 400, 5, 2, r.lastSeq + 1, 8.8e9)]);
  mon.set({ 1: [mon.chan(2, 'qq.white1', 156, { best: 1.14e8 })], 5: [mon.chan(2, 'qq.braiins', r.shares + 1, { work: 4.4e6, best: 8.8e9 })] });
  await apiPoll();
  st = await e.status(); y = rowOf(st, 'braiins').rental;
  check(A, 'one the log tells of is not taken twice', y.tries.length === logged + 2 && best(y)[0] === 8800 && best(y)[1] === 7500, [y.tries.length, logged, best(y)]);
  // a block: the pool's best is now the share that solved it, which is no try at the next one
  mon.set({ 1: [mon.chan(2, 'qq.white1', 159, { best: 1.14e8 })], 5: [mon.chan(2, 'qq.braiins', r.shares + 2, { work: 4.8e6, best: 6.1e11, blocks: 1 })] });
  await apiPoll();
  st = await e.status(); y = rowOf(st, 'braiins').rental;
  check(A, 'the share that solves a block is not one of them', y.b === 1 && y.tries.length === logged + 2, [y.b, y.tries.length, best(y)]);
};

// 1.5.54: names that JavaScript has a use for itself. The lists kept by name had an entry for them before anybody made one:
// the reading of the log broke off at the first share of such a miner, and EVERY SV2 miner looked offline, at 0 H/s
for (const odd of ['constructor', 'toString', 'hasOwnProperty']) S[`a miner called ${odd}`] = async ({ root, mon, boot }) => {
  const now = Date.now(), A = `a miner called ${odd}`;
  const a = session({ ds: 1, ch: 2, ident: 'qq.nano', ip: '192.168.50.43', openAt: now - 900e3, from: now - 899e3, to: now - 5e3, best: 5e6 });
  const b = session({ ds: 2, ch: 3, ident: 'qq.' + odd, ip: '192.168.50.44', openAt: now - 800e3, from: now - 799e3, to: now - 4e3, best: 7e6 });
  append(root, [POOL.start(), ...[...a.lines, ...b.lines].sort()]);
  mon.set({ 1: [mon.chan(2, 'qq.nano', a.shares, { best: 5e6 })], 2: [mon.chan(3, 'qq.' + odd, b.shares, { best: 7e6 })] });
  let e = await boot();
  const both = (st) => online(rowOf(st, 'nano')) && online(rowOf(st, odd));
  let st = await comes(e.status, both);
  const figures = () => sv2Rows(st).map((w) => [w.name, online(w), w.accepted, w.best, w.hashrate]);
  check(A, 'both are on, with their shares, their bests and a hashrate', both(st) && rowOf(st, 'nano').accepted === a.shares && rowOf(st, odd).accepted === b.shares
    && rowOf(st, odd).best === 7e6 && !/^0 /.test(rowOf(st, 'nano').hashrate) && !/^0 /.test(rowOf(st, odd).hashrate) && st.sv2.bestBy && st.sv2.bestBy.name === odd, figures());
  await e.req('POST', '/api/reset', { scope: odd, kind: 'best' });
  st = await comes(e.status, (x) => rowOf(x, odd) && rowOf(x, odd).best === 0);
  check(A, 'its best can be reset, and only its own', rowOf(st, odd).best === 0 && rowOf(st, 'nano').best === 5e6, figures());
  await e.stop(); e = await boot();
  st = await comes(e.status, both);
  check(A, 'and after a restart both are there as before', both(st) && rowOf(st, odd).best === 0 && rowOf(st, 'nano').best === 5e6, figures());
};

// 1.5.57: an Antminer with TNA-OS sends a few shares with no time in them while it connects. Gavin, with his S19 XP on
// this pool: "Having too many rejects on the app!" They were never work, so they don't count as refused, here or in
// what the pool's API says of them. One whose time is wrong, and one that is too easy, still do
S['shares without a time in them are no refused shares'] = async ({ root, mon, boot }) => {
  const A = 'shares without a time in them are no refused shares', now = Date.now(), t0 = now - 300e3, sec = Math.floor(t0 / 1000);
  const s = session({ ds: 3, ch: 2, ident: 'qq.S19XP', ip: '192.168.50.8', openAt: t0, from: t0 + 5000, to: now - 2000, seq0: 20 });
  const first = [], no = (i, time, code) => { const t = t0 + 100 + (i >> 1) * 50; first.push(POOL.got(t, 2, i, time), POOL.no(t, 3, 2, i, code)); };      // two at a time, in the same millisecond
  for (let i = 0; i < 7; i++) no(i, 0, 'invalid-share');
  no(7, sec - 9000, 'invalid-share'); no(8, sec - 9000, 'invalid-share'); no(9, sec, 'difficulty-too-low');
  append(root, [POOL.start(), ...s.lines.slice(0, 3), ...first, ...s.lines.slice(3)]);
  const said = (rejected, reasons) => ({ 3: [{ ...mon.chan(2, 'qq.S19XP', s.shares, { rejected }), shares_rejected_by_reason: reasons }] });
  mon.set(said(10, { 'invalid-share': 9, 'difficulty-too-low': 1 }));
  let e = await boot(); const seen = (st) => { const w = rowOf(st, 'S19XP'); return w && [w.rejected, w.empty, w.rejectReasons]; }, want = [3, 7, { 'difficulty-too-low': 1, 'invalid-share': 2 }];
  const same = (a, b) => { try { require('assert').deepStrictEqual(a, b); return true; } catch { return false; } };
  check(A, 'from the log alone: 3 refused, 7 empty', same((seen(await e.status()) || []).slice(0, 2), [3, 7]), seen(await e.status()));
  let st = await comes(e.status, (x) => same(seen(x), want));
  check(A, 'with what the pool\'s API says: the same, and its reasons without them', same(seen(st), want), seen(st));
  check(A, 'and in all', st.sv2 && st.sv2.rejected === 3, st.sv2);
  // the engine starts again, and the log no longer reaches back to when the miner connected
  await e.stop(); fs.writeFileSync(path.join(root, 'sv2', 'pool_sv2.log'), s.lines.slice(-20).join('\n') + '\n');
  e = await boot(); st = await comes(e.status, (x) => same(seen(x), want));
  check(A, 'after a restart of the engine, too', same(seen(st), want), seen(st));
  // the pool starts again: another connection under the same number, and its refused shares are its own
  mon.set({}); append(root, [POOL.stop(), POOL.start()]); await apiPoll();
  const t = Date.now(), b = session({ ds: 3, ch: 2, ident: 'qq.S19XP', ip: '192.168.50.8', openAt: t - 9000, from: t - 8000, to: t, every: 1000 });
  append(root, b.lines); mon.set({ 3: [{ ...mon.chan(2, 'qq.S19XP', b.shares, { rejected: 8 }), shares_rejected_by_reason: { 'invalid-share': 8 } }] });
  st = await comes(e.status, (x) => same(seen(x), [8, 0, { 'invalid-share': 8 }]));
  check(A, 'a new connection doesn\'t inherit them', same(seen(st), [8, 0, { 'invalid-share': 8 }]), seen(st));
};

(async () => {
  const only = process.argv[2];
  const names = Object.keys(S).filter((n) => !only || n.includes(only));
  await Promise.all(names.map((n) => scenario(n, S[n])));
  let failed = 0;
  for (const n of names) {
    console.log(n);
    for (const r of results.filter((x) => x.scn === n)) {
      if (r.note !== undefined) { console.log('   ' + r.note); continue; }
      console.log((r.ok ? '  ok   ' : '  FAIL ') + r.name + (r.ok ? '' : '  -> ' + JSON.stringify(r.detail).slice(0, 500)));
      if (!r.ok) failed++;
    }
  }
  console.log(failed ? `\n${failed} FAILED` : '\nall SV2 lifecycle checks passed');
  process.exit(failed ? 1 : 0);
})();
