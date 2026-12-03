#!/usr/bin/env node
'use strict';
/* test_safe_rendering.js -- GHSA-m3p8-h8vg-ffp2, half 2.
 *
 * Up to 1.4.73 the Cash dashboard built every worker row with a template string
 * assigned to innerHTML, worker name included -- as text and inside title="..."
 * and data-w="...". Worker names come straight from miners: anyone who can
 * reach a stratum port (3335/3383 or 33333) picks their own. A name carrying
 * HTML ran script in the owner's browser the moment the dashboard opened, and
 * that script could call the settings API as the owner. Block rows had the same
 * hole through `solvedby`.
 *
 * Runs the page's REAL inline script in a vm with a recording fake DOM, feeds
 * render() hostile names, hashes, addresses and numbers, and proves:
 *   - nothing is ever parsed as HTML (any innerHTML/outerHTML write fails);
 *   - every hostile string still SHOWS, verbatim, as text or an attribute;
 *   - only the expected element types are ever created;
 *   - the block-explorer link is only built from a 64-hex hash;
 *   - every settings change goes through the authenticated post() helper.
 *
 * CI only (node).
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const HTML = fs.readFileSync(path.join(process.env.LSC_DASHBOARD_DIR ||
  path.join(__dirname, '..', '..', 'sslabs-solostrike-cash', 'dashboard'), 'public', 'index.html'), 'utf8');
let failed = 0;
const check = (name, cond, detail) => {
  console.log((cond ? '  ok   ' : '  FAIL ') + name + (!cond && detail !== undefined ? '  -> ' + JSON.stringify(detail).slice(0, 300) : ''));
  if (!cond) failed++;
};

// ---- static: no HTML sinks, no POST around the gate ---------------------------
const scripts = [...HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
check('page has its inline script', scripts.length === 1, scripts.length);
const JS = scripts.join('\n');
const sinks = JS.split('\n').filter((l) => /\.(?:innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write\(/.test(l));
check('no innerHTML/outerHTML/insertAdjacentHTML/document.write anywhere in the page script', sinks.length === 0, sinks);
check('no inline on*= handlers in the markup (CSP would block them anyway)', !/<[a-z][^>]*\son[a-z]+\s*=/i.test(HTML.replace(/<script>[\s\S]*?<\/script>/g, '')));
const directPosts = [...JS.matchAll(/fetch\('([^']*)',\{method:'POST'/g)].map((m) => m[1]).filter((u) => u !== '/api/auth/check');
check('every settings change goes through post() (sends the app password)', directPosts.length === 0, directPosts);
for (const route of ['/api/address', '/api/sv2', '/api/diff', '/api/reset', '/api/worker/hide', '/api/logshares', '/api/electricity']) {
  check(`UI posts ${route} via post()`, JS.includes(`post('${route}'`));
}
check('post() sends the password header', /'X-Api-Key':k/.test(JS));
check('a 401 opens the unlock prompt and retries once', /if\(r\.status!==401\)return r;setKey\(''\);/.test(JS) && /await unlock\(\)/.test(JS));

// ---- a recording fake DOM ----------------------------------------------------
const created = [];        // every element created: {ns, tag}
const htmlWrites = [];     // every innerHTML/outerHTML write (must stay empty)
class FakeNode {
  constructor() { this.childNodes = []; this.parentNode = null; }
  appendChild(c) { if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.childNodes.push(c); return c; }
  append(...cs) { for (const c of cs) this.appendChild(c instanceof FakeNode ? c : new FakeText(String(c))); }
  removeChild(c) { const i = this.childNodes.indexOf(c); if (i >= 0) this.childNodes.splice(i, 1); c.parentNode = null; return c; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  get firstChild() { return this.childNodes[0] || null; }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(''); }
  set textContent(v) { this.childNodes.forEach((c) => { c.parentNode = null; }); this.childNodes = []; if (v !== '' && v != null) this.appendChild(new FakeText(String(v))); }
}
class FakeText extends FakeNode {
  constructor(d) { super(); this.nodeType = 3; this.data = d; }
  get textContent() { return this.data; }
  set textContent(v) { this.data = String(v); }
}
class FakeEl extends FakeNode {
  constructor(tag, ns) {
    super(); this.nodeType = 1; this.tagName = String(tag).toUpperCase(); this.ns = ns || null;
    this.attrs = new Map(); this.style = {}; this.listeners = {}; this.value = ''; this.checked = false; this.disabled = false;
    const self = this;
    this.dataset = new Proxy({}, {
      get: (_, k) => self.attrs.get('data-' + String(k).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase())),
      set: (_, k, v) => { self.attrs.set('data-' + String(k).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase()), String(v)); return true; },
    });
    this.classList = { _s: new Set(), add(...c) { c.forEach((x) => this._s.add(x)); }, remove(...c) { c.forEach((x) => this._s.delete(x)); }, contains(c) { return this._s.has(c); } };
  }
  set innerHTML(v) { htmlWrites.push(String(v)); }
  get innerHTML() { return ''; }
  set outerHTML(v) { htmlWrites.push(String(v)); }
  get className() { return this.attrs.get('class') || ''; }
  set className(v) { this.attrs.set('class', String(v)); }
  setAttribute(k, v) { this.attrs.set(String(k), String(v)); }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  addEventListener(t, fn) { (this.listeners[t] || (this.listeners[t] = [])).push(fn); }
  getContext() { return null; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 0, height: 0 }; }
  focus() {}
  *walk() { for (const c of this.childNodes) { if (c instanceof FakeEl) { yield c; yield* c.walk(); } } }
  querySelectorAll(sel) {
    const m = /^\.([\w-]+)$/.exec(sel), out = [];
    for (const e of this.walk()) if ((m && e.className.split(/\s+/).includes(m[1])) || (!m && e.tagName === sel.toUpperCase())) out.push(e);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const byId = {};
const document = {
  // page elements start with a text child, like `<div id="hashrate">—<small>` (render writes firstChild)
  getElementById: (id) => byId[id] || (byId[id] = Object.assign(new FakeEl('div'), { id }), byId[id].appendChild(new FakeText('')), byId[id]),
  createElement: (t) => { created.push({ ns: null, tag: String(t).toLowerCase() }); return new FakeEl(t); },
  createElementNS: (ns, t) => { created.push({ ns, tag: String(t).toLowerCase() }); return new FakeEl(t, ns); },
  createTextNode: (d) => new FakeText(d),
  addEventListener() {}, querySelector: () => null, activeElement: null,
  body: new FakeEl('body'),
};
const store = new Map();
const never = () => new Promise(() => {});                 // no network in this test
const ctx = {
  document, Node: FakeNode, console,
  localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
  fetch: never, setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
  requestAnimationFrame: () => 0, cancelAnimationFrame() {}, addEventListener() {},
  innerWidth: 400, innerHeight: 800, devicePixelRatio: 1, navigator: {}, isSecureContext: false,
  Response: class { constructor(b, o) { this.body = b; this.status = (o || {}).status || 200; this.ok = this.status < 300; } json() { return Promise.resolve(JSON.parse(this.body)); } },
};
ctx.window = ctx;
vm.createContext(ctx);
try { vm.runInContext(JS, ctx, { filename: 'index.html<script>' }); check('page script boots against the fake DOM', true); }
catch (e) { check('page script boots against the fake DOM', false, String(e && e.stack || e)); process.exit(1); }

// ---- hostile payloads ----------------------------------------------------------
const now = Math.floor(Date.now() / 1000);
const EVIL = {
  sv1: '<img src=x onerror="window.pwned=1">',
  sv2: '"><svg/onload=alert(document.domain)>',
  quote: "x' onmouseover='alert(1)",
  rate: '<b>9.9</b> TH/s',
  rej: '<i>7</i>',
  solver: '<script>alert("solvedby")</script>',
  addr: '"><img src=x onerror=alert(1)>',
};
const HEX = '000000000000000000a7b1c2d3e4f5061728394a5b6c7d8e9f0011223344556677'.slice(0, 64);
const payload = {
  poolUp: true, nodeUp: true, address: EVIL.addr, bestShare: 4.1e6, netDiff: 5.75e11,
  hashrate: { val: '92.4', unit: 'TH/s' }, workers: 3, users: 1, blocks: 2, accepted: 18420, rejected: 12,
  stratum: 'stratum+tcp://umbrel.local:3335', height: 954112, version: 'v1.4.74',
  diff: { min: 1, start: 42, max: 0 }, roundShares: 1.6e9, poolHs: 8.66e12,
  workerList: [
    { name: EVIL.sv1, proto: 'SV1', hashrate: EVIL.rate, best: 4.1e6, last: now - 4, uptime: 9240, trend: [1, 2, '<x>', 4, 5], accepted: 5, rejected: EVIL.rej, idle: true, conns: 2 },
    { name: EVIL.sv2, proto: 'SV2', declared: 0, hashrate: '1.20 TH/s', best: '88200', last: now - 11, uptime: 300, trend: [3, 3, 3, 3, 3], accepted: 12, rejected: 1, conns: 1 },
    { name: EVIL.quote, proto: 'SV1', hashrate: '1.1 TH/s', best: null, last: now - 2, uptime: 62, trend: null, accepted: null, rejected: null },
  ],
  blockList: [
    { height: 960413, hash: HEX, worker: EVIL.solver, time: now - 60, best: 1.2e12, effort: 42.5 },
    { height: 960412, hash: 'javascript:alert(1)//', worker: 'rig', time: now - 600, best: 9e11, effort: 180 },
    { height: 960411, hash: HEX, worker: EVIL.sv1, time: now - 900, best: 0, effort: null, external: true },
  ],
};
let threw = null;
try { ctx.render(payload); } catch (e) { threw = e; }
check('render() handles hostile values without throwing', !threw, threw && String(threw.stack || threw));

// ---- what came out -------------------------------------------------------------
check('NOTHING was written through innerHTML/outerHTML', htmlWrites.length === 0, htmlWrites);
const allowed = new Set(['div', 'span', 'button', 'a', 'b', 'br', 'svg', 'polyline']);
const odd = created.filter((c) => !allowed.has(c.tag));
check('only expected element types were created (no img/script/svg from data)', odd.length === 0, odd);
const svgs = created.filter((c) => c.tag === 'svg' || c.tag === 'polyline');
check('svg only ever comes from the sparkline, in the SVG namespace', svgs.every((c) => c.ns === 'http://www.w3.org/2000/svg'), svgs);

function texts(root) { const out = []; (function rec(n) { for (const c of n.childNodes) { if (c instanceof FakeText) out.push(c.data); else rec(c); } })(root); return out; }
function els(root) { return [...root.walk()]; }
const wt = byId.workersTable, bt = byId.blocksTable, uh = byId.userHint;
const rows = wt.querySelectorAll('.wr');
check('one row per worker', rows.length === 3, rows.length);
const wText = texts(wt).join('\u0001');
for (const [k, v] of Object.entries({ sv1: EVIL.sv1, sv2: EVIL.sv2, quote: EVIL.quote })) {
  check(`worker name (${k}) shows verbatim as TEXT`, texts(wt).includes(v), v);
  const named = els(wt).filter((e) => e.getAttribute('title') === v);
  check(`worker name (${k}) is an intact title attribute value`, named.length === 1, named.length);
  check(`reset button carries the exact name (${k})`, els(wt).some((e) => e.tagName === 'BUTTON' && e.dataset.w === v));
  check(`remove button carries the exact name (${k})`, els(wt).some((e) => e.tagName === 'BUTTON' && e.dataset.h === v));
}
check('hashrate string from the server is text, not markup', wText.includes(EVIL.rate));
check('a non-number reject count shows a dash, never its markup', !wText.includes(EVIL.rej) && !els(wt).some((e) => e.tagName === 'I'));
const pts = els(wt).filter((e) => e.tagName === 'POLYLINE').map((e) => e.getAttribute('points'));
check('sparklines drawn for workers with a trend', pts.length === 2, pts.length);
check('sparkline points are numbers only, even with junk in the trend', pts.every((p) => /^[0-9.,\s-]+$/.test(p)), pts);
check('SV2 badge and decl:0 marker still render', wText.includes('SV2') && wText.includes('decl:0'));
check('accepted/rejected still render with their a / r labels', /5\u0001a\u0001 \/ \u0001\u2014\u0001r/.test(wText) && /12\u0001a\u0001 \/ \u00011\u0001r/.test(wText), wText.slice(0, 200));

const bRows = bt.querySelectorAll('.wr');
check('one row per block', bRows.length === 3, bRows.length);
const bText = texts(bt);
check('block solvedby shows verbatim as TEXT', bText.includes(EVIL.solver));
const links = els(bt).filter((e) => e.tagName === 'A');
check('test hash really is 64 hex', /^[0-9a-f]{64}$/.test(HEX), HEX.length);
check('explorer links only for 64-hex hashes (2 of 3)', links.length === 2, links.map((a) => a.getAttribute('href')));
check('every explorer link is blockchair + the bare hash',
  links.every((a) => a.getAttribute('href') === 'https://blockchair.com/bitcoin-cash/block/' + HEX), links.map((a) => a.getAttribute('href')));
check('explorer links do not leak the dashboard URL (noreferrer)', links.every((a) => /noreferrer/.test(a.getAttribute('rel'))));
check('a non-hex "hash" is never put in an href', !els(bt).some((e) => String(e.getAttribute('href') || '').includes('javascript')));
check('external block is labelled external, not with its worker', bText.includes('external') && !bText.includes(EVIL.sv1));
check('effort column still renders', bText.includes('42.5%') && bText.includes('180%'));
check('block height still formats', bText.some((t) => /960,?413/.test(t)));

check('payout address hint shows the stored value as TEXT', texts(uh).includes(EVIL.addr));

// a second render (the 5s poll) must replace rows, not pile them up
ctx.render(payload);
check('re-render replaces worker rows', wt.querySelectorAll('.wr').length === 3);
check('re-render replaces block rows', bt.querySelectorAll('.wr').length === 3);
check('still nothing through innerHTML after re-render', htmlWrites.length === 0);

if (failed) { console.log(`\n${failed} safe-rendering check(s) FAILED`); process.exit(1); }
console.log('\nALL SAFE-RENDERING CHECKS PASSED');
