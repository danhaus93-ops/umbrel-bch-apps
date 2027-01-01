#!/usr/bin/env node
'use strict';
/* test_cash_pruned_scan.js -- LoneStrike Cash's found-block scanner on a
 * pruned Bitcoin Cash Node (29.1.42+), and on a node still downloading the chain.
 *
 * The scanner walks the chain 50 blocks a minute, reading each block's
 * coinbase. A pruned node has deleted every block below its pruneheight, and
 * asking for one fails; before 1.4.78 that failure aborted the whole pass, so
 * a scanner left behind the prune horizon (easy while the node syncs) retried
 * the same block forever and never found anything again, not even the blocks
 * the pool's own solve files report. And a first run during the node's
 * initial download started the scan at that download's tip: years back.
 *
 * This boots the REAL server.js against a fake node and proves that
 *   - a scanner far behind a pruned node jumps to the oldest block it has,
 *     never asks for a pruned one, and finds a block paying the address there
 *   - a block pruned between the check and the read is skipped, not retried
 *   - a first run while the node is still syncing waits instead of scanning
 *   - a node that stops in the middle of an answer ends that pass, and the next
 *     one goes on (1.5.54: it waited for the rest of the answer for good)
 *
 * CI only (needs node + the dashboard's express; run.sh installs it).
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const { spawn } = require('child_process');

const DASH = path.join(__dirname, '..', '..', 'sslabs-solostrike-cash', 'dashboard');
const ADDR = 'bitcoincash:qr6m7j9njldwwzlg9v7v53unlr4jkmx6eylep8ekg2';
const OTHER = 'bitcoincash:qpm2qsznhks23z7629mms6s4cwef74vcwvy22gdx6a';
let failed = 0;
const check = (name, cond, detail) => {
  console.log((cond ? '  ok   ' : '  FAIL ') + name + (!cond && detail !== undefined ? '  -> ' + JSON.stringify(detail).slice(0, 400) : ''));
  if (!cond) failed++;
};
const hashOf = (h) => h.toString(16).padStart(64, '0');
const heightOf = (hash) => parseInt(hash, 16);

// A node at TIP that reports pruneheight PRUNE_HEIGHT, but whose blocks below
// UNREADABLE_BELOW are gone (UNREADABLE_BELOW > PRUNE_HEIGHT: pruned since).
function fakeNode({ tip, pruneHeight, unreadableBelow, ibd, payAt, hangUpAt }) {
  const calls = [];
  let hungUp = false;
  const srv = http.createServer((req, res) => {
    let b = '';
    req.on('data', (c) => { b += c; });
    req.on('end', () => {
      let r = {};
      try { r = JSON.parse(b); } catch (_) {}
      const p = r.params || [];
      calls.push({ method: r.method, params: p });
      let result, error = null;
      switch (r.method) {
        case 'getblockcount': result = tip; break;
        case 'getblockchaininfo': result = { chain: 'main', blocks: tip, headers: tip, initialblockdownload: !!ibd,
          pruned: pruneHeight != null, ...(pruneHeight != null ? { pruneheight: pruneHeight } : {}) }; break;
        case 'getblockhash': result = hashOf(p[0]); break;
        case 'getblock': {
          const h = heightOf(p[0]);
          if (unreadableBelow != null && h < unreadableBelow) error = { code: -1, message: 'Block not available (pruned data)' };
          else result = { hash: p[0], height: h, time: 1700000000 + h * 600, difficulty: 1, tx: ['c0ffee' + h] };
          break;
        }
        case 'getrawtransaction': {
          const h = heightOf(p[2]);
          result = { txid: p[0], vout: [{ n: 0, value: 3.125, scriptPubKey: { addresses: [h === payAt ? ADDR : OTHER] } }] };
          break;
        }
        case 'validateaddress': result = { isvalid: true, address: p[0] }; break;
        default: error = { code: -32601, message: 'Method not found' };
      }
      res.setHeader('Content-Type', 'application/json');
      const text = JSON.stringify({ result: error ? null : result, error, id: r.id });
      if (hangUpAt && !hungUp && r.method === 'getblock' && heightOf(p[0]) === hangUpAt) {
        hungUp = true; res.setHeader('Content-Length', text.length); res.write(text.slice(0, 20));
        return setTimeout(() => res.socket.end(), 50);
      }
      res.end(text);
    });
  });
  return new Promise((resolve) => srv.listen(0, '127.0.0.1', () =>
    resolve({ port: srv.address().port, calls, close: () => new Promise((r) => srv.close(r)) })));
}
function freePort() {
  return new Promise((res) => { const s = http.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
}
async function boot(rpcPort, blocksJson) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'lsc-prune-'));
  fs.mkdirSync(path.join(root, 'pool', 'logs'), { recursive: true });
  fs.mkdirSync(path.join(root, 'pool', 'config'), { recursive: true });
  fs.mkdirSync(path.join(root, 'sv2'), { recursive: true });
  fs.writeFileSync(path.join(root, 'pool', 'config', 'bch_address'), ADDR);
  if (blocksJson) fs.writeFileSync(path.join(root, 'pool', 'config', 'blocks.json'), JSON.stringify(blocksJson));
  const port = await freePort(), dead = await freePort();
  const child = spawn(process.execPath, [path.join(DASH, 'server.js')], {
    cwd: DASH,
    env: Object.assign({}, process.env, {
      PORT: String(port), POOL_LOGDIR: path.join(root, 'pool', 'logs'), SV2_DIR: path.join(root, 'sv2'),
      RPC_HOST: '127.0.0.1', RPC_PORT: String(rpcPort), SV2_MON_URL: 'http://127.0.0.1:' + dead,
      APP_PASSWORD: 'p'.repeat(64),
    }),
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let log = '';
  child.stdout.on('data', (d) => { log += d; });
  child.stderr.on('data', (d) => { log += d; });
  const blocksFile = path.join(root, 'pool', 'config', 'blocks.json');
  return { root, log: () => log, blocks: () => { try { return JSON.parse(fs.readFileSync(blocksFile, 'utf8')); } catch (_) { return null; } },
    stop: () => new Promise((r) => { child.once('exit', r); child.kill(); }) };
}
// The first pass runs 8s after start; give it time to finish.
const firstPass = () => new Promise((r) => setTimeout(r, 11000));
// (a found block is read once more afterwards, to fill in its difficulty: count heights, not calls)
const scannedHeights = (calls) => [...new Set(calls.filter((c) => c.method === 'getblock').map((c) => heightOf(c.params[0])))];

(async () => {
  // ---- 1: a scanner far behind a pruned node --------------------------------
  {
    const node = await fakeNode({ tip: 1000, pruneHeight: 900, unreadableBelow: 900, payAt: 920 });
    const s = await boot(node.port, { lastScanned: 100, blocks: [] });
    try {
      await firstPass();
      const got = scannedHeights(node.calls);
      const st = s.blocks();
      check('pruned node: the scan jumps to the oldest block the node has (900)', got.length > 0 && Math.min(...got) === 900, got.slice(0, 5));
      check('  ...and never asks for a pruned block', got.every((h) => h >= 900), got.filter((h) => h < 900).slice(0, 5));
      check('  ...one pass reads its 50 blocks (900-949)', got.length === 50 && st && st.lastScanned === 949, [got.length, st && st.lastScanned]);
      check('  ...and finds the block at 920 that pays the address', st && st.blocks.some((b) => b.height === 920), st && st.blocks);
    } finally { await s.stop(); await node.close(); }
  }
  // ---- 2: blocks pruned after the node reported its pruneheight -------------
  {
    const node = await fakeNode({ tip: 1000, pruneHeight: 900, unreadableBelow: 905, payAt: 920 });
    const s = await boot(node.port, { lastScanned: 100, blocks: [] });
    try {
      await firstPass();
      const st = s.blocks();
      const got = scannedHeights(node.calls);
      check('pruned under the scan: 900-904 are skipped, not retried, and the pass goes on',
        got.filter((h) => h < 905).length === 5 && st && st.lastScanned === 949, [got.filter((h) => h < 905), st && st.lastScanned]);
      check('  ...and still finds the block at 920', st && st.blocks.some((b) => b.height === 920), st && st.blocks);
    } finally { await s.stop(); await node.close(); }
  }
  // ---- 3: first run while the node is still downloading the chain ----------
  {
    const node = await fakeNode({ tip: 300000, pruneHeight: null, ibd: true, payAt: -1 });
    const s = await boot(node.port, null);
    try {
      await firstPass();
      const st = s.blocks();
      check('node syncing, first run: no block is read (its tip is years back)', scannedHeights(node.calls).length === 0
        && !node.calls.some((c) => c.method === 'getblockhash'), scannedHeights(node.calls).slice(0, 5));
      check('  ...and no starting point is fixed until it has caught up', !st || !st.lastScanned, st);
    } finally { await s.stop(); await node.close(); }
  }
  // ---- 4: a full, synced node: the first-run backfill is unchanged ---------
  {
    const node = await fakeNode({ tip: 1000, pruneHeight: null, payAt: 850 });
    const s = await boot(node.port, null);
    try {
      await firstPass();
      const got = scannedHeights(node.calls);
      check('full node, first run: backfill starts 200 blocks back (801), as before', got.length === 50 && Math.min(...got) === 801, [got.length, Math.min(...got)]);
      check('  ...and finds the block at 850', (s.blocks() || { blocks: [] }).blocks.some((b) => b.height === 850), s.blocks());
    } finally { await s.stop(); await node.close(); }
  }

  // ---- 5: the node stops in the middle of an answer --------------------------
  {
    const node = await fakeNode({ tip: 1000, pruneHeight: null, payAt: 830, hangUpAt: 820 });
    const s = await boot(node.port, null);
    try {
      await firstPass();
      const before = scannedHeights(node.calls);
      check('the node hangs up at 820: that pass ends there', Math.max(...before) === 820, Math.max(...before));
      for (let i = 0; i < 60 && !(s.blocks() || { blocks: [] }).blocks.some((b) => b.height === 830); i++) await new Promise((r) => setTimeout(r, 1000));
      check('  ...and the next one, a minute later, goes on from there and finds the block at 830', (s.blocks() || { blocks: [] }).blocks.some((b) => b.height === 830), [s.blocks(), Math.max(...scannedHeights(node.calls))]);
    } finally { await s.stop(); await node.close(); }
  }

  console.log();
  if (failed) { console.log('FAILED: ' + failed); process.exit(1); }
  console.log('all pruned-node scanner checks passed');
})().catch((e) => { console.error(e); process.exit(1); });
