#!/usr/bin/env node
'use strict';
/* test_onion_pin_restart.js -- "Keep onion peers connected" must survive restarts.
 *
 * Bitcoin Cash has a handful of onion nodes, so the node only holds onion
 * peers when the dashboard pins them (`addnode <onion> add`). Up to 29.1.42 the
 * dashboard counted a pin as made the moment it SENT the addnode, and kept that
 * in memory. Two everyday events broke it, each for ~80 minutes (20 to retire
 * the "pin", 60 of cooldown):
 *   - an app update or restart: the dashboard is up in seconds, bitcoind is
 *     still loading its block index, the addnode fails, and the pin is
 *     recorded anyway
 *   - bitcoind restarting on its own (a Tor or storage switch): bitcoind
 *     forgets every addnode, the dashboard still believes they are in place
 *
 * This boots the REAL server.js against a fake node that can be "starting"
 * (every call answers -28, as bitcoind does while loading) and that keeps a
 * real added-node list, and proves:
 *   - pins made while the node starts land as soon as it answers
 *   - a node that restarted and forgot them gets them back
 *   - a dashboard that restarted adopts the node's pins (no duplicates, never
 *     more than 4)
 *   - with the switch off, nothing is pinned
 *
 * CI only (needs node + the dashboard's express; run.sh installs it).
 * WARM_MS / SETTLE_MS stretch the timing (a negative control against an old
 * server.js needs its fixed 15s first round).
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const { spawn } = require('child_process');

const DASH = process.env.BCHN_DASHBOARD_DIR || path.join(__dirname, '..', '..', 'dashboard');
const WARM_MS = Number(process.env.WARM_MS) || 1500;
const SETTLE_MS = Number(process.env.SETTLE_MS) || 2500;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let failed = 0;
const check = (name, cond, detail) => {
  console.log((cond ? '  ok   ' : '  FAIL ') + name + (!cond && detail !== undefined ? '  -> ' + JSON.stringify(detail).slice(0, 400) : ''));
  if (!cond) failed++;
};

function fakeNode() {
  const st = { warm: false, added: new Map(), calls: [] };
  const srv = http.createServer((req, res) => {
    let b = '';
    req.on('data', (c) => { b += c; });
    req.on('end', () => {
      let r = {};
      try { r = JSON.parse(b); } catch (_) {}
      const p = r.params || [];
      st.calls.push({ method: r.method, params: p, warm: st.warm });
      let result = null, error = null;
      if (st.warm) error = { code: -28, message: 'Loading block index...' };
      else switch (r.method) {
        case 'getpeerinfo': result = []; break;
        case 'getnodeaddresses': result = []; break;
        case 'getaddednodeinfo': result = [...st.added.keys()].map((a) => ({ addednode: a, connected: false, addresses: [] })); break;
        case 'addnode':
          if (p[1] === 'add') { if (st.added.has(p[0])) error = { code: -23, message: 'Error: Node already added' }; else st.added.set(p[0], true); }
          else if (p[1] === 'remove') { if (!st.added.delete(p[0])) error = { code: -24, message: 'Error: Node has not been added.' }; }
          break;
        case 'uptime': result = 100; break;
        default: error = { code: -32601, message: 'Method not found' };
      }
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify({ result: error ? null : result, error, id: r.id }));
    });
  });
  return new Promise((resolve) => srv.listen(0, '127.0.0.1', () =>
    resolve(Object.assign(st, { port: srv.address().port, close: () => new Promise((r) => srv.close(r)) }))));
}
function freePort() {
  return new Promise((res) => { const s = http.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
}
async function boot(rpcPort, nodeDir) {
  const port = await freePort();
  const child = spawn(process.execPath, [path.join(DASH, 'server.js')], {
    cwd: DASH,
    env: Object.assign({}, process.env, {
      PORT: String(port), RPC_HOST: '127.0.0.1', RPC_PORT: String(rpcPort), RPC_USER: 'u', RPC_PASS: 'p',
      NODE_CONF_PATH: path.join(nodeDir, 'bitcoin.conf'), TOR_IP: '127.0.0.1', PUBLIC_HOST: 'umbrel.local',
      APP_PASSWORD: 'a'.repeat(64), APP_VERSION: 'test',
      ONION_FIRST_MS: '300', ONION_RETRY_MS: '300', ONION_RECONCILE_MS: '1000',
    }),
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let log = '';
  child.stdout.on('data', (d) => { log += d; });
  child.stderr.on('data', (d) => { log += d; });
  return { log: () => log, stop: () => new Promise((r) => { child.once('exit', r); child.kill(); }) };
}
function nodeDirWith(pin) {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), 'bchn-onion-'));
  fs.writeFileSync(path.join(d, 'bitcoin.conf'), '# test\n');   // present: no first-run Tor write
  fs.writeFileSync(path.join(d, 'onion_pin'), pin ? '1' : '0');
  return d;
}
const onions = (node) => [...node.added.keys()].filter((a) => /\.onion:\d+$/.test(a));
const addsSince = (node, k) => node.calls.slice(k).filter((c) => c.method === 'addnode' && c.params[1] === 'add' && !c.warm).length;

(async () => {
  const node = await fakeNode();
  const dir = nodeDirWith(true);
  // ---- 1: app started (update/restart): the node is still loading ---------
  node.warm = true;
  let dash = await boot(node.port, dir);
  try {
    await sleep(WARM_MS);
    check('node starting: nothing could be pinned yet', onions(node).length === 0, onions(node));
    node.warm = false;
    await sleep(SETTLE_MS);
    check('as soon as the node answers, 4 onion peers are pinned', onions(node).length === 4, onions(node));
    // ---- 2: bitcoind restarted on its own and forgot every addnode ---------
    node.warm = true; node.added.clear();
    await sleep(WARM_MS);
    node.warm = false;
    await sleep(SETTLE_MS);
    check('bitcoind restarted (forgot its pins): they are pinned again', onions(node).length === 4, onions(node));
  } finally { await dash.stop(); }
  // ---- 3: the dashboard restarted, bitcoind kept its pins -----------------
  const k = node.calls.length;
  dash = await boot(node.port, dir);
  try {
    await sleep(SETTLE_MS);
    check('dashboard restarted: it adopts the node\'s 4 pins (still 4, nothing re-added)',
      onions(node).length === 4 && addsSince(node, k) === 0, [onions(node).length, addsSince(node, k)]);
  } finally { await dash.stop(); }
  // ---- 4: switch off: nothing is pinned ------------------------------------
  const node2 = await fakeNode();
  dash = await boot(node2.port, nodeDirWith(false));
  try {
    await sleep(SETTLE_MS);
    check('"Keep onion peers connected" off: nothing is pinned', onions(node2).length === 0 && addsSince(node2, 0) === 0, onions(node2));
  } finally { await dash.stop(); await node2.close(); }
  await node.close();

  console.log();
  if (failed) { console.log('FAILED: ' + failed); process.exit(1); }
  console.log('all onion pin restart checks passed');
})().catch((e) => { console.error(e); process.exit(1); });
