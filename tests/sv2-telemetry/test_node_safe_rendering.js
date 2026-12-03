#!/usr/bin/env node
'use strict';
/* test_node_safe_rendering.js -- network text on the node dashboard is text.
 *
 * Up to 29.1.37 the "Recent blocks" card built its rows with innerHTML and put
 * each block's coinbase miner tag in raw. Anyone who mines a BCH block chooses
 * that text (2-40 bytes between slashes is plenty for <img src=x onerror=...>),
 * so a block mined anywhere on the network ran script inside every owner's
 * dashboard -- where, before the same release, every settings route was open.
 *
 * Static half: no HTML sinks anywhere in the page or globe.js, every settings
 * POST goes through post() (the app password), and the CSP stays enforceable
 * (no inline handlers or javascript: URLs in the markup).
 * Live half: globe.js runs in a recording DOM and renders hostile block tags
 * and peer addresses; they must come out as text and build no elements.
 * (The page itself is exercised in a real browser by the e2e run.)
 *
 * CI only (node).
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const PUB = path.join(__dirname, '..', '..', 'dashboard', 'public');
const HTML = fs.readFileSync(path.join(PUB, 'index.html'), 'utf8');
const GLOBE = fs.readFileSync(path.join(PUB, 'globe.js'), 'utf8');
const SCRIPTS = [...HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
const UI = SCRIPTS.join('\n');
let failed = 0;
const check = (name, cond, detail) => {
  console.log((cond ? '  ok   ' : '  FAIL ') + name + (!cond && detail !== undefined ? '  -> ' + JSON.stringify(detail).slice(0, 300) : ''));
  if (!cond) failed++;
};

// ---- static -----------------------------------------------------------------
const SINK = /\.(innerHTML|outerHTML)\s*[+]?=|insertAdjacentHTML|document\.write\s*\(|\.srcdoc\s*=|\beval\s*\(|new\s+Function\s*\(/;
const sinks = (src) => src.split('\n').map((l, i) => [i + 1, l.trim()]).filter(([, l]) => SINK.test(l));
check('the page scripts write no HTML (no innerHTML/outerHTML/insertAdjacentHTML/write/eval)', sinks(UI).length === 0, sinks(UI));
check('globe.js writes no HTML either', sinks(GLOBE).length === 0, sinks(GLOBE));
check('the page builds DOM through h()/setKids()', /function h\(tag,attrs,\.\.\.kids\)/.test(UI) && /function setKids\(/.test(UI));
check('h() turns strings into text nodes', /document\.createTextNode\(String\(c\)\)/.test(UI));
check('the recent-blocks card puts the miner tag in as text',
  /setKids\(document\.getElementById\('blocksTable'\)/.test(UI) && /String\(b\.tag==null\?'':b\.tag\)/.test(UI));
check('the stale-tip banner builds its text (no markup string)', /setKids\(sb,/.test(UI));
check('the onion list builds its rows', /setKids\(list,/.test(UI));
check('globe.js block rail puts the tag in as text', /String\(b\.tag\)/.test(GLOBE) && /function gFill\(/.test(GLOBE));

const posts = [...UI.matchAll(/fetch\(\s*([^,]+),\s*\{\s*method\s*:\s*'POST'/g)].map((m) => m[1].trim());
const postFn = UI.slice(UI.indexOf('async function post('), UI.indexOf('async function post(') + 400);
check('every settings POST goes through post() (only post() itself and the unlock check fetch directly)',
  posts.length === 2 && posts.includes("'/api/auth/check'") && posts.includes('url') && /fetch\(url,\{method:'POST'/.test(postFn), posts);
for (const route of ['/api/peers/disconnect', '/api/peers/allow', '/api/onion', '/api/tor', '/api/connect/rpc']) {
  check(`${route} is sent with post()`, UI.includes(`post('${route}'`));
}
check('post() sends the app password header', /'X-Api-Key':k/.test(UI));
check('a 401 opens the unlock prompt and retries once', /if\(r\.status!==401\)return r;setKey\(''\);/.test(UI) && /await unlock\(\)/.test(UI));
check('the RPC password is no longer read from /api/status', !/rpc_pass/.test(UI));
check('the markup has no inline event handlers (CSP would block them)', !/<[a-z][^>]*\son[a-z]+\s*=/i.test(HTML.replace(/<script>[\s\S]*?<\/script>/g, '')));
check('the markup has no javascript: URLs', !/href\s*=\s*["']?\s*javascript:/i.test(HTML));
check('the page has exactly the 3 inline scripts the server hashes', SCRIPTS.length === 3, SCRIPTS.length);

// ---- live: globe.js in a recording DOM ----------------------------------------
const created = [];
const ctx2d = new Proxy({}, {
  get: (t, k) => {
    if (k === 'canvas') return { width: 600, height: 600 };
    if (k === 'getImageData') return (x, y, w, h) => ({ data: new Uint8ClampedArray(w * h * 4) });
    if (k === 'createLinearGradient' || k === 'createRadialGradient') return () => ({ addColorStop() {} });
    return () => {};
  },
  set: () => true,
});
class FakeNode {
  constructor(tag) { this.tagName = String(tag).toUpperCase(); this.children = []; this.attrs = {}; this.style = {};
    this.dataset = {}; this.className = ''; this._text = ''; this.width = 600; this.height = 600; }
  get textContent() { return this.children.length ? this.children.map((c) => c.textContent).join('') : this._text; }
  set textContent(v) { this.children = []; this._text = String(v); }
  set innerHTML(v) { throw new Error('innerHTML written: ' + String(v).slice(0, 80)); }
  get innerHTML() { return ''; }
  appendChild(c) { if (c && c.parent) c.parent.children = c.parent.children.filter((x) => x !== c); this.children.push(c); c.parent = this; return c; }
  append(...cs) { cs.forEach((c) => this.appendChild(typeof c === 'object' ? c : new FakeText(c))); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener() {}
  remove() {}
  querySelector() { return new FakeNode('div'); }
  querySelectorAll() { return []; }
  getContext(k) { return (k === 'webgl' || k === 'experimental-webgl') ? null : ctx2d; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 600 }; }
  get classList() { return { add() {}, remove() {}, toggle() {}, contains: () => false }; }
}
class FakeText { constructor(t) { this.nodeType = 3; this.textContent = String(t); } }
const reg = {};
const sandbox = {
  console: { log() {}, error() {}, warn() {} },
  document: {
    getElementById: (id) => (reg[id] = reg[id] || new FakeNode('div')),
    createElement: (t) => { created.push(String(t).toLowerCase()); return new FakeNode(t); },
    createTextNode: (t) => new FakeText(t),
    querySelector: () => new FakeNode('div'), querySelectorAll: () => [],
    addEventListener() {},
  },
  atob: (b) => Buffer.from(b, 'base64').toString('binary'),
  Uint8Array, Uint8ClampedArray, Uint16Array, Float32Array, Math, Date, Array,
  Object, JSON, Number, String, Boolean, Set, Map, Error, BigInt, Infinity, isNaN,
  matchMedia: () => ({ matches: true }),
  devicePixelRatio: 1,
  ResizeObserver: class { observe() {} },
  requestAnimationFrame: () => 0,
  setTimeout: () => 0, setInterval: () => 0, clearInterval() {},
  performance: { now: () => Date.now() },
};
sandbox.globalThis = sandbox; sandbox.self = sandbox; sandbox.window = sandbox;
vm.createContext(sandbox);
let loadErr = null;
try { new vm.Script(GLOBE, { filename: 'globe.js' }).runInContext(sandbox); } catch (e) { loadErr = e.message; }
check('globe.js loads in the recording DOM', !loadErr, loadErr);

const TAGS = ['<img src=x onerror=__pwned=1>', '<svg onload=__pwned=2>', '"><iframe src=javascript:__pwned=3>'];
const now = Math.floor(Date.now() / 1000);
sandbox.__blocks = TAGS.map((tag, i) => ({ height: 905000 - i, time: now - 600 * i, size: 123456, txs: 3, tag }));
created.length = 0;
let renderErr = null;
try { vm.runInContext('renderBlocks(__blocks)', sandbox); } catch (e) { renderErr = e.message; }
check('renderBlocks renders hostile tags without touching innerHTML', !renderErr, renderErr);
const rail = reg.rail;
const pools = (rail ? rail.children : []).map((blk) => blk.children.find((c) => /\bpool\b/.test(c.className)));
check('each hostile tag is shown literally', pools.length === TAGS.length && pools.every((p, i) => p && p.textContent === TAGS[i]),
  pools.map((p) => p && p.textContent));
check('...as a text node, not an element', pools.every((p) => p && p.children.every((c) => c instanceof FakeText) || (p && !p.children.length)));
check('no element was created from the tags (only div + canvas)', created.every((t) => t === 'div' || t === 'canvas'), [...new Set(created)]);

sandbox.__peers = [
  { addr: '<img src=x onerror=__pwned=4>:8333', inbound: true, tor: false, ping: 50, age: 100, country: null, lat: null, lon: null },
  { addr: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.onion:8333', inbound: false, tor: true, ping: 600, age: 50, country: null, lat: null, lon: null },
];
created.length = 0;
let peerErr = null;
try { vm.runInContext('syncPeers(__peers); paint();', sandbox); } catch (e) { peerErr = e.message; }
check('peers, legend and the Tor note render without innerHTML', !peerErr, peerErr);
check('no element was created from a peer address', created.every((t) => ['div', 'span', 'button', 'b', 'small', 'canvas'].includes(t)), [...new Set(created)]);
created.length = 0;
let syncErr = null;
try { vm.runInContext('setSync(0.5, true)', sandbox); } catch (e) { syncErr = e.message; }
check('the sync ring text renders without innerHTML', !syncErr && reg.syncPct && reg.syncPct.textContent === '50.0%', syncErr || (reg.syncPct && reg.syncPct.textContent));

console.log();
if (failed) { console.log('FAILED: ' + failed); process.exit(1); }
console.log('all node dashboard safe-rendering checks passed');
