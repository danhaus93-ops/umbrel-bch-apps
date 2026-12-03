#!/usr/bin/env node
'use strict';
/* test_write_auth.js -- GHSA-m3p8-h8vg-ffp2, half 1.
 *
 * Up to 1.4.73, POST /api/address and POST /api/sv2 saved a new payout address
 * with no authentication at all. Umbrel's login only guards BROWSER traffic
 * through app_proxy; every other app on umbrel_main_network could call the
 * dashboard on :3000 directly and redirect block rewards within seconds.
 *
 * This boots the REAL server.js against throwaway data dirs and proves, over
 * HTTP, that every state-changing route refuses a missing or wrong app password
 * and leaves the disk untouched, that the right password still works, that the
 * reads Umbrel and the page depend on stay open, and that an install with no
 * APP_PASSWORD fails closed instead of open.
 *
 * CI only (needs node + the dashboard's express; run.sh installs it).
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const http = require('http');
const crypto = require('crypto');
const { spawn } = require('child_process');

const DASH = process.env.LSC_DASHBOARD_DIR || path.join(__dirname, '..', '..', 'sslabs-solostrike-cash', 'dashboard');
let failed = 0;
const check = (name, cond, detail) => {
  console.log((cond ? '  ok   ' : '  FAIL ') + name + (!cond && detail !== undefined ? '  -> ' + JSON.stringify(detail) : ''));
  if (!cond) failed++;
};

const PASSWORD = crypto.randomBytes(32).toString('hex');   // the shape umbrelOS derives
const ADDR = 'bitcoincash:qpp8hg2n60mhhlsr2apw6l60x5vrdq0vp5pq3j4gyt';

function freePort() {
  return new Promise((res) => { const s = http.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
}
function req(port, method, p, { body, headers } = {}) {
  return new Promise((resolve) => {
    const data = body === undefined ? null : Buffer.from(JSON.stringify(body));
    const r = http.request({ host: '127.0.0.1', port, method, path: p,
      headers: Object.assign(data ? { 'Content-Type': 'application/json', 'Content-Length': data.length } : {}, headers || {}) },
    (res) => { let b = ''; res.on('data', (c) => b += c); res.on('end', () => {
      let json = null; try { json = JSON.parse(b); } catch (_) {}
      resolve({ status: res.statusCode, headers: res.headers, body: b, json }); }); });
    r.on('error', (e) => resolve({ status: 0, error: e.message }));
    if (data) r.write(data);
    r.end();
  });
}
async function boot(env) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'lsc-auth-'));
  fs.mkdirSync(path.join(root, 'pool', 'logs'), { recursive: true });
  fs.mkdirSync(path.join(root, 'sv2'), { recursive: true });
  const port = await freePort(), dead = await freePort();   // nothing listens on `dead`
  const child = spawn(process.execPath, [path.join(DASH, 'server.js')], {
    cwd: DASH,
    env: Object.assign({}, process.env, {
      PORT: String(port), POOL_LOGDIR: path.join(root, 'pool', 'logs'), SV2_DIR: path.join(root, 'sv2'),
      RPC_HOST: '127.0.0.1', RPC_PORT: String(dead), SV2_MON_URL: 'http://127.0.0.1:' + dead,
      APP_PASSWORD: '',
    }, env),
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let log = '';
  child.stdout.on('data', (d) => log += d); child.stderr.on('data', (d) => log += d);
  for (let i = 0; i < 100; i++) {
    const r = await req(port, 'GET', '/health');
    if (r.status === 200) return { port, root, child, log: () => log };
    await new Promise((r2) => setTimeout(r2, 100));
  }
  child.kill();
  throw new Error('server did not start:\n' + log);
}

// Every state-changing route, with a body that WOULD succeed if authorised, and
// the file it would write. A missing file afterwards proves nothing was saved.
const WRITES = (root) => [
  ['/api/address',     { address: ADDR },                path.join(root, 'pool', 'config', 'bch_address')],
  ['/api/sv2',         { address: ADDR, sharesPerMinute: 10 }, path.join(root, 'sv2', 'payout_address')],
  ['/api/diff',        { min: 1, start: 64, max: 0 },    path.join(root, 'pool', 'config', 'diff')],
  ['/api/reset',       { scope: 'all' },                 path.join(root, 'pool', 'config', 'reset_request')],
  ['/api/worker/hide', { name: 'rig1' },                 path.join(root, 'pool', 'config', 'hidden.json')],
  ['/api/logshares',   { on: true },                     path.join(root, 'pool', 'config', 'logshares')],
  ['/api/electricity', { rate: 0.12, watts: 3500 },      path.join(root, 'pool', 'config', 'electricity.json')],
];

(async () => {
  // ---------------------------------------------------------------- umbrelOS
  console.log('with APP_PASSWORD from umbrelOS:');
  const s = await boot({ APP_PASSWORD: PASSWORD });
  try {
    for (const p of ['/health', '/api/status', '/api/widget/stats', '/api/sv2', '/api/electricity', '/api/logshares', '/']) {
      const r = await req(s.port, 'GET', p);
      check(`GET ${p} stays open (page + Umbrel widget need it)`, r.status === 200, r.status);
    }
    const a = await req(s.port, 'GET', '/api/auth');
    check('GET /api/auth says the password comes from umbrelOS', a.json && a.json.source === 'umbrel', a.json);
    check('GET /api/auth does not leak the password', !a.body.includes(PASSWORD));
    const st = await req(s.port, 'GET', '/api/status');
    check('status never carries the password', !st.body.includes(PASSWORD));

    for (const [route, body, file] of WRITES(s.root)) {
      const none  = await req(s.port, 'POST', route, { body });
      const wrong = await req(s.port, 'POST', route, { body, headers: { 'X-Api-Key': crypto.randomBytes(32).toString('hex') } });
      const short = await req(s.port, 'POST', route, { body, headers: { 'X-Api-Key': PASSWORD.slice(0, 63) } });
      const query = await req(s.port, 'POST', route + '?key=' + PASSWORD, { body });
      check(`POST ${route} with no password -> 401`, none.status === 401, none.status);
      check(`POST ${route} with a wrong password -> 401`, wrong.status === 401, wrong.status);
      check(`POST ${route} with a truncated password -> 401`, short.status === 401, short.status);
      check(`POST ${route} ignores a password in the query string`, query.status === 401, query.status);
      check(`POST ${route} refused -> nothing written to disk`, !fs.existsSync(file), file);
    }
    for (const m of ['PUT', 'PATCH', 'DELETE']) {
      const r = await req(s.port, m, '/api/address', { body: { address: ADDR } });
      check(`${m} /api/address with no password -> 401`, r.status === 401, r.status);
    }
    const chk0 = await req(s.port, 'POST', '/api/auth/check');
    check('POST /api/auth/check with no password -> 401', chk0.status === 401, chk0.status);
    const chk1 = await req(s.port, 'POST', '/api/auth/check', { headers: { 'X-Api-Key': PASSWORD } });
    check('POST /api/auth/check with the app password -> 200', chk1.status === 200 && chk1.json && chk1.json.ok === true, chk1.status);
    const pad = await req(s.port, 'POST', '/api/auth/check', { headers: { 'X-Api-Key': '  ' + PASSWORD + '  ' } });
    check('a pasted password with stray spaces still works', pad.status === 200, pad.status);

    for (const [route, body, file] of WRITES(s.root)) {
      const r = await req(s.port, 'POST', route, { body, headers: { 'X-Api-Key': PASSWORD } });
      check(`POST ${route} with the app password -> 200`, r.status === 200 && r.json && r.json.ok === true, [r.status, r.json]);
      check(`POST ${route} authorised -> written`, fs.existsSync(file), file);
    }
    check('the authorised address is what the pool will read',
      fs.readFileSync(path.join(s.root, 'pool', 'config', 'bch_address'), 'utf8') === ADDR);
    check('the authorised SV2 address is what the SV2 pool will read',
      fs.readFileSync(path.join(s.root, 'sv2', 'payout_address'), 'utf8') === ADDR);
    const bad = await req(s.port, 'POST', '/api/address', { body: { address: 'not-an-address' }, headers: { 'X-Api-Key': PASSWORD } });
    check('address validation still runs behind the gate', bad.status === 400, bad.status);
    check('refusals are logged for the owner', /\[auth\] refused POST \/api\/address/.test(s.log()), s.log().slice(-400));
    check('the password is never logged', !s.log().includes(PASSWORD));

    // ---- CSP: pinned to the page's own inline script ------------------------
    const page = await req(s.port, 'GET', '/');
    const csp = page.headers['content-security-policy'] || '';
    const html = fs.readFileSync(path.join(DASH, 'public', 'index.html'), 'utf8');
    const hashes = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)]
      .map((m) => "'sha256-" + crypto.createHash('sha256').update(m[1].replace(/\r\n?/g, '\n'), 'utf8').digest('base64') + "'");
    check('the page has an inline script to pin', hashes.length >= 1, hashes.length);
    check('CSP pins every inline script by hash', hashes.length && hashes.every((x) => csp.includes(x)), csp);
    check('CSP forbids inline handlers (no unsafe-inline for scripts)', /script-src [^;]*/.test(csp) && !/script-src [^;]*unsafe-inline/.test(csp), csp);
    check('CSP keeps fetches same-origin', /connect-src 'self'/.test(csp), csp);
    check('CSP blocks plugins and base hijacks', /object-src 'none'/.test(csp) && /base-uri 'none'/.test(csp), csp);
    check('nosniff on API responses', (await req(s.port, 'GET', '/api/status')).headers['x-content-type-options'] === 'nosniff');
  } finally { s.child.kill(); }

  // ------------------------------------------------ no APP_PASSWORD: fail closed
  console.log('without APP_PASSWORD (outside Umbrel / compose not passing it):');
  const f = await boot({ APP_PASSWORD: '' });
  let key = '';
  try {
    const kf = path.join(f.root, 'pool', 'config', 'app_password');
    check('a password is generated into the data volume', fs.existsSync(kf));
    key = fs.existsSync(kf) ? fs.readFileSync(kf, 'utf8').trim() : '';
    check('generated password is 256-bit hex', /^[0-9a-f]{64}$/.test(key), key.length);
    check('generated password file is owner-only (0600)', fs.existsSync(kf) && (fs.statSync(kf).mode & 0o777) === 0o600,
      fs.existsSync(kf) ? (fs.statSync(kf).mode & 0o777).toString(8) : null);
    const a = await req(f.port, 'GET', '/api/auth');
    check('GET /api/auth points the prompt at the generated file', a.json && a.json.source === 'file', a.json);
    const no = await req(f.port, 'POST', '/api/address', { body: { address: ADDR } });
    check('still CLOSED: no password -> 401', no.status === 401, no.status);
    check('still CLOSED: nothing written', !fs.existsSync(path.join(f.root, 'pool', 'config', 'bch_address')));
    const yes = await req(f.port, 'POST', '/api/address', { body: { address: ADDR }, headers: { 'X-Api-Key': key } });
    check('the generated password unlocks it', yes.status === 200, yes.status);
  } finally { f.child.kill(); }

  // a too-short APP_PASSWORD is not trusted either
  const w = await boot({ APP_PASSWORD: 'hunter2' });
  try {
    const r = await req(w.port, 'POST', '/api/address', { body: { address: ADDR }, headers: { 'X-Api-Key': 'hunter2' } });
    check('a too-short APP_PASSWORD is ignored, not accepted', r.status === 401, r.status);
    check('...and the install falls back to a generated password', fs.existsSync(path.join(w.root, 'pool', 'config', 'app_password')));
  } finally { w.child.kill(); }

  if (failed) { console.log(`\n${failed} write-auth check(s) FAILED`); process.exit(1); }
  console.log('\nALL WRITE-AUTH CHECKS PASSED');
})().catch((e) => { console.error(e); process.exit(1); });
