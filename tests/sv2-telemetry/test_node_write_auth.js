#!/usr/bin/env node
'use strict';
/* test_node_write_auth.js -- the Bitcoin Cash Node dashboard's settings routes.
 *
 * Up to 29.1.37 every state-changing route on the node dashboard took no
 * credentials at all, and Umbrel's login only guards BROWSER traffic through
 * app_proxy. Any other app on umbrel_main_network could call :3000 directly and
 *   - ban peers for ten years       POST /api/peers/disconnect
 *   - dial an onion of its choosing  POST /api/onion {connect}
 *   - rewrite the Tor mode and stop the node   POST /api/tor
 * 29.1.42 adds one more, guarded the same way from the start:
 *   - switch the storage mode (deletes data) and stop the node   POST /api/node-mode
 * and read the node's RPC password out of GET /api/status.
 *
 * This boots the REAL server.js against a fake bitcoind and a throwaway node
 * dir, and proves over HTTP that every change refuses a missing or wrong app
 * password with nothing reaching the node or the disk, that the right password
 * still works, that the RPC password is no longer readable without it, that the
 * page's reads stay open, and that an install with no APP_PASSWORD fails closed.
 *
 * CI only (needs node + the dashboard's express; run.sh installs it).
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const crypto = require('crypto');
const { spawn } = require('child_process');
const fakeRpc = require('./fake_bchn_rpc');

const DASH = process.env.BCHN_DASHBOARD_DIR || path.join(__dirname, '..', '..', 'dashboard');
let failed = 0;
const check = (name, cond, detail) => {
  console.log((cond ? '  ok   ' : '  FAIL ') + name + (!cond && detail !== undefined ? '  -> ' + JSON.stringify(detail).slice(0, 300) : ''));
  if (!cond) failed++;
};

const PASSWORD = crypto.randomBytes(32).toString('hex');   // the shape umbrelOS derives
const RPC_USER = 'lonestrike', RPC_PASS = 'rpc-' + crypto.randomBytes(16).toString('hex');
const ONION = 'b'.repeat(56) + '.onion';
const MUTATING = new Set(['setban', 'disconnectnode', 'addnode', 'stop']);

function freePort() {
  return new Promise((res) => { const s = http.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
}
function req(port, method, p, { body, raw, headers } = {}) {
  return new Promise((resolve) => {
    const data = raw !== undefined ? Buffer.from(raw) : (body === undefined ? null : Buffer.from(JSON.stringify(body)));
    const r = http.request({ host: '127.0.0.1', port, method, path: p,
      headers: Object.assign(data ? { 'Content-Type': 'application/json', 'Content-Length': data.length } : {}, headers || {}) },
    (res) => { let b = ''; res.on('data', (c) => { b += c; }); res.on('end', () => {
      let json = null; try { json = JSON.parse(b); } catch (_) {}
      resolve({ status: res.statusCode, headers: res.headers, body: b, json }); }); });
    r.on('error', (e) => resolve({ status: 0, error: e.message }));
    if (data) r.write(data);
    r.end();
  });
}
async function boot(rpcPort, env, nodeDir) {
  nodeDir = nodeDir || fs.mkdtempSync(path.join(os.tmpdir(), 'bchn-auth-'));
  const port = await freePort();
  const child = spawn(process.execPath, [path.join(DASH, 'server.js')], {
    cwd: DASH,
    env: Object.assign({}, process.env, {
      PORT: String(port), RPC_HOST: '127.0.0.1', RPC_PORT: String(rpcPort), RPC_USER, RPC_PASS,
      NODE_CONF_PATH: path.join(nodeDir, 'bitcoin.conf'), TOR_IP: '127.0.0.1', PUBLIC_HOST: 'umbrel.local',
      APP_PASSWORD: '', APP_VERSION: 'test',
    }, env || {}),
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let log = '';
  child.stdout.on('data', (d) => { log += d; });
  child.stderr.on('data', (d) => { log += d; });
  for (let i = 0; i < 100; i++) {
    const r = await req(port, 'GET', '/healthz');
    if (r.status === 200) break;
    await new Promise((s) => setTimeout(s, 100));
  }
  return { port, child, nodeDir, log: () => log, stop: () => new Promise((r) => { child.once('exit', r); child.kill(); }) };
}
// everything a refused request must leave alone
function snapshot(dir) {
  const out = {};
  for (const f of fs.readdirSync(dir).sort()) {
    if (f === 'dashboard_app_password') continue;
    out[f] = fs.readFileSync(path.join(dir, f), 'utf8');
  }
  return JSON.stringify(out);
}

(async () => {
  const rpcSrv = await fakeRpc.start({ user: RPC_USER, pass: RPC_PASS });
  const mutations = () => rpcSrv.calls.filter((c) => MUTATING.has(c.method));
  // FULL_NODE_APPS: "localhost" stands in for an installed Fulcrum (any name that resolves)
  const s = await boot(rpcSrv.port, { APP_PASSWORD: PASSWORD, STORAGE_MODE_SWITCH: 'on', FULL_NODE_APPS: 'Fulcrum=localhost' });
  try {
    // ---- reads stay open; the page and umbrelOS depend on them --------------
    check('GET /healthz is open', (await req(s.port, 'GET', '/healthz')).status === 200);
    const st = await req(s.port, 'GET', '/api/status');
    check('GET /api/status is open', st.status === 200 && st.json && st.json.ready === true, st.status);
    check('GET /api/onion is open', (await req(s.port, 'GET', '/api/onion')).status === 200);
    const a = await req(s.port, 'GET', '/api/auth');
    check('GET /api/auth says the password comes from umbrelOS', a.json && a.json.source === 'umbrel', a.json);
    check('GET /api/auth does not leak the password', !a.body.includes(PASSWORD));

    // ---- the RPC password is no longer handed to anyone who asks ------------
    check('/api/status no longer contains the RPC password', !st.body.includes(RPC_PASS));
    check('/api/status has no rpc_pass field', st.json && st.json.connect && !('rpc_pass' in st.json.connect), st.json && st.json.connect);
    check('/api/status still says which RPC user to use', st.json && st.json.connect && st.json.connect.rpc_user === RPC_USER);

    // ---- coinbase text arrives as data; the page must render it as text ------
    const tags = ((st.json && st.json.recent_blocks) || []).map((b) => b.tag);
    check('the fake chain really serves hostile miner tags', tags.some((t) => /<img|<svg|<iframe/.test(t)), tags);

    // ---- every change refuses a missing or wrong password --------------------
    const writes = [
      ['/api/peers/disconnect', { addr: '203.0.113.5:8333' }],
      ['/api/peers/allow', { addr: '203.0.113.5' }],
      ['/api/onion', { pin: true }],
      ['/api/onion', { connect: ONION, port: 8333 }],
      ['/api/tor', { mode: 'off' }],
      ['/api/node-mode', { mode: 'pruned', mib: 5500, confirm: true }],
      ['/api/node-mode', { mode: 'full', confirm: true }],
      ['/api/connect/rpc', {}],
      ['/api/auth/check', {}],
    ];
    const bad = [
      ['no password', {}],
      ['empty password', { 'X-Api-Key': '' }],
      ['wrong password', { 'X-Api-Key': crypto.randomBytes(32).toString('hex') }],
      ['truncated password', { 'X-Api-Key': PASSWORD.slice(0, -1) }],
      ['password with a byte appended', { 'X-Api-Key': PASSWORD + '0' }],
      ['upper-cased password', { 'X-Api-Key': PASSWORD.toUpperCase() }],
      ['password as a bearer token', { Authorization: 'Bearer ' + PASSWORD }],
    ];
    const before = snapshot(s.nodeDir);
    const m0 = mutations().length;
    for (const [route, body] of writes) {
      for (const [label, headers] of bad) {
        const r = await req(s.port, 'POST', route, { body, headers });
        check(`POST ${route} ${JSON.stringify(body).slice(0, 40)} with ${label} -> 401`, r.status === 401 && r.json && r.json.auth === true, [r.status, r.body]);
        if (route === '/api/connect/rpc') check(`  ...and no RPC password in the refusal (${label})`, !r.body.includes(RPC_PASS));
      }
      const q = await req(s.port, 'POST', route + '?key=' + PASSWORD + '&x-api-key=' + PASSWORD, { body });
      check(`POST ${route}: the password in the query string is not accepted`, q.status === 401, q.status);
    }
    for (const m of ['PUT', 'PATCH', 'DELETE']) {
      const r = await req(s.port, m, '/api/tor', { body: { mode: 'off' } });
      check(`${m} /api/tor without a password -> 401`, r.status === 401, r.status);
    }
    const mal = await req(s.port, 'POST', '/api/tor', { raw: '{"mode":' });
    check('malformed JSON without a password is refused before it is parsed', mal.status === 401, [mal.status, mal.body]);
    check('NOTHING reached the node: no setban / disconnectnode / addnode / stop', mutations().length === m0, mutations().slice(m0));
    check('NOTHING changed on disk: bitcoin.conf, drop list, onion pin and node-mode untouched', snapshot(s.nodeDir) === before);

    // ---- the right password still works, end to end --------------------------
    const H = { 'X-Api-Key': PASSWORD };
    const ok = await req(s.port, 'POST', '/api/auth/check', { headers: H });
    check('POST /api/auth/check with the app password -> 200', ok.status === 200 && ok.json && ok.json.ok === true, ok.status);
    const pad = await req(s.port, 'POST', '/api/auth/check', { headers: { 'X-Api-Key': '  ' + PASSWORD + ' ' } });
    check('surrounding whitespace (a sloppy paste) is forgiven', pad.status === 200, pad.status);
    const cr = await req(s.port, 'POST', '/api/connect/rpc', { headers: H });
    check('POST /api/connect/rpc with the app password returns the RPC login',
      cr.status === 200 && cr.json && cr.json.user === RPC_USER && cr.json.pass === RPC_PASS, cr.status);

    let n = rpcSrv.calls.length;
    const dc = await req(s.port, 'POST', '/api/peers/disconnect', { body: { addr: '203.0.113.5:8333' }, headers: H });
    check('disconnect with the app password -> 200', dc.status === 200, [dc.status, dc.body]);
    check('  ...and the peer really was dropped and banned',
      rpcSrv.calls.slice(n).some((c) => c.method === 'disconnectnode') && rpcSrv.calls.slice(n).some((c) => c.method === 'setban' && c.params[1] === 'add'),
      rpcSrv.calls.slice(n).map((c) => c.method));
    n = rpcSrv.calls.length;
    const al = await req(s.port, 'POST', '/api/peers/allow', { body: { addr: '203.0.113.5' }, headers: H });
    check('allow with the app password -> 200, ban lifted', al.status === 200 &&
      rpcSrv.calls.slice(n).some((c) => c.method === 'setban' && c.params[1] === 'remove'), [al.status, al.body]);
    const pin = await req(s.port, 'POST', '/api/onion', { body: { pin: true }, headers: H });
    check('onion pin with the app password -> 200', pin.status === 200 && pin.json && pin.json.pin === true, [pin.status, pin.body]);
    n = rpcSrv.calls.length;
    const con = await req(s.port, 'POST', '/api/onion', { body: { connect: ONION, port: 8333 }, headers: H });
    check('onion connect with the app password -> 200, one-shot dial', con.status === 200 &&
      rpcSrv.calls.slice(n).some((c) => c.method === 'addnode' && c.params[1] === 'onetry'), [con.status, con.body]);
    n = rpcSrv.calls.length;
    const tor = await req(s.port, 'POST', '/api/tor', { body: { mode: 'off' }, headers: H });
    const conf = fs.readFileSync(path.join(s.nodeDir, 'bitcoin.conf'), 'utf8');
    check('Tor mode change with the app password -> 200', tor.status === 200, [tor.status, tor.body]);
    check('  ...conf rewritten and the node asked to restart', /tor disabled/.test(conf) &&
      rpcSrv.calls.slice(n).some((c) => c.method === 'stop'), conf);

    // ---- storage mode (29.1.42): node-mode beside bitcoin.conf, then a restart.
    // The node's start script (its entrypoint in the app's compose) reads the
    // file at the node's next start; the fake node always says it runs full.
    const modeFile = path.join(s.nodeDir, 'node-mode');
    const stopsSince = (k) => rpcSrv.calls.slice(k).filter((c) => c.method === 'stop').length;
    const settle = () => new Promise((r) => setTimeout(r, 600));   // the restart is sent after the reply
    check('storage: full until told otherwise (no node-mode file)', st.json && st.json.storage && st.json.storage.configured
      && st.json.storage.switchable === true && st.json.storage.configured.mode === 'full' && st.json.storage.applied === true
      && Array.isArray(st.json.storage.apps_needing_full), st.json && st.json.storage);
    for (const [label, body] of [
      ['without confirm', { mode: 'pruned', mib: 5500 }],
      ['with confirm as text', { mode: 'pruned', mib: 5500, confirm: 'true' }],
      ['to full without confirm', { mode: 'full' }],
      ['an unknown mode', { mode: 'archive', confirm: true }],
      ['under 550 MiB', { mode: 'pruned', mib: 549, confirm: true }],
      ['over 4 TiB', { mode: 'pruned', mib: 4 * 1024 * 1024 + 1, confirm: true }],
      ['a fractional size', { mode: 'pruned', mib: 5500.5, confirm: true }],
      ['a size as text', { mode: 'pruned', mib: '5500', confirm: true }],
      ['no size', { mode: 'pruned', confirm: true }],
    ]) {
      n = rpcSrv.calls.length;
      const r = await req(s.port, 'POST', '/api/node-mode', { body, headers: H });
      await settle();
      check(`storage: ${label} -> 400, nothing saved, node left running`,
        r.status === 400 && r.json && r.json.ok === false && !fs.existsSync(modeFile) && stopsSince(n) === 0, [r.status, r.body]);
    }
    n = rpcSrv.calls.length;
    const pr = await req(s.port, 'POST', '/api/node-mode', { body: { mode: 'pruned', mib: 5500, confirm: true }, headers: H });
    await settle();
    const modeText = () => (fs.existsSync(modeFile) ? fs.readFileSync(modeFile, 'utf8') : null);
    check('storage: pruned 5500 MiB with the app password -> 200',
      pr.status === 200 && pr.json && pr.json.ok === true && pr.json.mode === 'pruned' && pr.json.mib === 5500, [pr.status, pr.body]);
    check('  ...node-mode says "pruned 5500", the line the start script reads', modeText() === 'pruned 5500\n', modeText());
    check('  ...saved in one step (no temp file left behind)', !fs.existsSync(modeFile + '.tmp'));
    check('  ...and the node, still full, was asked to restart, once', stopsSince(n) === 1, rpcSrv.calls.slice(n).map((c) => c.method));
    const sp = await req(s.port, 'GET', '/api/status');
    check('  ...status: set to pruned 5500, not applied yet (the node still runs full)', sp.json && sp.json.storage
      && sp.json.storage.configured.mode === 'pruned' && sp.json.storage.configured.mib === 5500
      && sp.json.storage.applied === false && sp.json.mode === 'full', sp.json && sp.json.storage);
    n = rpcSrv.calls.length;
    const fu = await req(s.port, 'POST', '/api/node-mode', { body: { mode: 'full', confirm: true }, headers: H });
    await settle();
    check('storage: back to full with the app password -> 200, node-mode says "full"',
      fu.status === 200 && fu.json && fu.json.mode === 'full' && modeText() === 'full\n', [fu.status, fu.body, modeText()]);
    check('  ...a node already running full is not restarted for nothing', stopsSince(n) === 0, rpcSrv.calls.slice(n).map((c) => c.method));
    const sf = await req(s.port, 'GET', '/api/status');
    check('  ...status: set to full, applied', sf.json && sf.json.storage && sf.json.storage.configured.mode === 'full'
      && sf.json.storage.applied === true, sf.json && sf.json.storage);
    const sa = await req(s.port, 'GET', '/api/status');
    check('storage: an installed app that needs the whole chain is named (FULL_NODE_APPS)',
      sa.json && sa.json.storage && JSON.stringify(sa.json.storage.apps_needing_full) === '["Fulcrum"]', sa.json && sa.json.storage);
    for (const [text, mode, mib] of [['pruned banana\n', 'pruned', 10000], ['pruned 100\n', 'pruned', 550], ['pruned 7000\r\n', 'pruned', 7000], [' pruned 7000\n', 'full', null]]) {
      fs.writeFileSync(modeFile, text);
      const r = await req(s.port, 'GET', '/api/status');
      const c = r.json && r.json.storage && r.json.storage.configured;
      check(`storage: a hand-edited ${JSON.stringify(text)} reads as the start script runs it (${mode}${mib ? ' ' + mib : ''})`,
        c && c.mode === mode && c.mib === mib, c);
    }

    // ---- headers: the page's own scripts only --------------------------------
    const page = await req(s.port, 'GET', '/');
    const csp = page.headers['content-security-policy'] || '';
    const html = fs.readFileSync(path.join(DASH, 'public', 'index.html'), 'utf8');
    const inline = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) =>
      `'sha256-${crypto.createHash('sha256').update(m[1].replace(/\r\n?/g, '\n'), 'utf8').digest('base64')}'`);
    check('the page is served with a Content-Security-Policy', page.status === 200 && csp.length > 0, page.headers);
    check(`the CSP pins all ${inline.length} inline scripts by hash`, inline.length === 3 && inline.every((h) => csp.includes(h)), csp);
    check("the CSP has no 'unsafe-inline' or 'unsafe-eval' for scripts", !/script-src[^;]*'unsafe-(inline|eval)'/.test(csp), csp);
    check('the CSP keeps Google Fonts working', /fonts\.googleapis\.com/.test(csp) && /fonts\.gstatic\.com/.test(csp), csp);
    check('X-Content-Type-Options: nosniff on the page', page.headers['x-content-type-options'] === 'nosniff');
    check('X-Content-Type-Options: nosniff on the API', (await req(s.port, 'GET', '/api/status')).headers['x-content-type-options'] === 'nosniff');
    check('the refusals are logged for the owner', /\[auth\] refused POST \/api\/tor/.test(s.log()), s.log().slice(-400));
  } finally {
    await s.stop();
  }

  // ---- no APP_PASSWORD from umbrelOS: generate one and FAIL CLOSED ------------
  const f = await boot(rpcSrv.port, { APP_PASSWORD: '' });
  let fileKey = '';
  try {
    const kf = path.join(f.nodeDir, 'dashboard_app_password');
    const a = await req(f.port, 'GET', '/api/auth');
    check('without APP_PASSWORD the dashboard says it generated one', a.json && a.json.source === 'file', a.json);
    check('  ...saved beside the node conf', fs.existsSync(kf));
    if (fs.existsSync(kf)) {
      fileKey = fs.readFileSync(kf, 'utf8').trim();
      check('  ...64 hex characters', /^[0-9a-f]{64}$/.test(fileKey), fileKey.length);
      check('  ...readable by its owner only (0600)', (fs.statSync(kf).mode & 0o777) === 0o600, (fs.statSync(kf).mode & 0o777).toString(8));
    }
    check('  ...and a change without it is still refused', (await req(f.port, 'POST', '/api/tor', { body: { mode: 'off' } })).status === 401);
    check('  ...while the generated one works', (await req(f.port, 'POST', '/api/auth/check', { headers: { 'X-Api-Key': fileKey } })).status === 200);
    // no STORAGE_MODE_SWITCH: this node does not start through the storage-mode script
    const nm = await req(f.port, 'POST', '/api/node-mode', { body: { mode: 'pruned', mib: 5500, confirm: true }, headers: { 'X-Api-Key': fileKey } });
    check('storage: without STORAGE_MODE_SWITCH=on the switch is off (409, nothing saved, no restart)',
      nm.status === 409 && !fs.existsSync(path.join(f.nodeDir, 'node-mode')), [nm.status, nm.body]);
    const fst = await req(f.port, 'GET', '/api/status');
    check('  ...and status says so (switchable false, never "switching")', fst.json && fst.json.storage
      && fst.json.storage.switchable === false && fst.json.storage.applied === null, fst.json && fst.json.storage);
  } finally {
    await f.stop();
  }
  const g = await boot(rpcSrv.port, { APP_PASSWORD: '' }, f.nodeDir);
  try {
    check('the generated password survives a restart', (await req(g.port, 'POST', '/api/auth/check', { headers: { 'X-Api-Key': fileKey } })).status === 200);
  } finally {
    await g.stop();
  }
  const sh = await boot(rpcSrv.port, { APP_PASSWORD: 'short' });
  try {
    const a = await req(sh.port, 'GET', '/api/auth');
    check('an APP_PASSWORD under 16 characters is ignored (fails closed to a generated one)', a.json && a.json.source === 'file', a.json);
    check('  ...and does not unlock anything', (await req(sh.port, 'POST', '/api/auth/check', { headers: { 'X-Api-Key': 'short' } })).status === 401);
  } finally {
    await sh.stop();
  }
  await rpcSrv.close();

  console.log();
  if (failed) { console.log('FAILED: ' + failed); process.exit(1); }
  console.log('all node dashboard write-auth checks passed');
})().catch((e) => { console.error(e); process.exit(1); });
