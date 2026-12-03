#!/usr/bin/env node
'use strict';
/* fake_bchn_rpc.js -- a stand-in bitcoind JSON-RPC for the node dashboard tests.
 *
 * Answers every method the dashboard calls with plausible mainnet-shaped data
 * and records every call, so a test can prove what did (and did not) reach the
 * node. The recent blocks carry HOSTILE coinbase tags: anyone who mines a BCH
 * block chooses that text, and the dashboard shows it.
 *
 *   require('./fake_bchn_rpc').start({ user, pass }) -> { port, calls, close }
 *   node fake_bchn_rpc.js [port] [user] [pass]       (prints the port; GET /__calls dumps the log)
 */
const http = require('http');

// What a hostile miner can put between the slashes of a coinbase (2-40 bytes,
// no '/'), exactly the window the dashboard's minerTag() extracts.
const HOSTILE_TAGS = [
  '<img src=x onerror=__pwned=1>',
  '<svg onload=__pwned=2>',
  '"><iframe src=javascript:__pwned=3>',
  'LoneStrike Cash',
];
const TIP = 905000;

function coinbaseHex(tag) {
  return Buffer.concat([Buffer.from([0x03, 0x48, 0xcf, 0x0d]), Buffer.from('/' + tag + '/', 'latin1'), Buffer.from([0, 0, 0, 0])]).toString('hex');
}
const hashOf = (h) => h.toString(16).padStart(64, '0');

function handler(method, params) {
  const now = Math.floor(Date.now() / 1000);
  switch (method) {
    case 'getblockchaininfo': return { chain: 'main', blocks: TIP, headers: TIP, bestblockhash: hashOf(TIP),
      difficulty: 512345678901.2, mediantime: now - 1800, verificationprogress: 0.99999981, initialblockdownload: false,
      size_on_disk: 228e9, pruned: false, warnings: '' };
    case 'getnetworkinfo': return { version: 29000000, subversion: '/Bitcoin Cash Node:29.0.0(EB32.0)/', protocolversion: 70016,
      connections: 3, connections_in: 1, connections_out: 2, networkactive: true, relayfee: 0.00001, localaddresses: [], warnings: '' };
    case 'getmempoolinfo': return { size: 412, bytes: 180000, usage: 650000, maxmempool: 300000000 };
    case 'getnettotals': return { totalbytesrecv: 9.1e9, totalbytessent: 2.2e9 };
    case 'getpeerinfo': return [
      { addr: '203.0.113.5:8333', inbound: false, pingtime: 0.041, conntime: now - 3600, subver: '/Bitcoin Cash Node:29.0.0(EB32.0)/' },
      { addr: '198.51.100.9:8333', inbound: true, pingtime: 0.12, conntime: now - 7200, subver: '/<b>peer</b>/' },
      { addr: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.onion:8333', inbound: false, pingtime: 0.6, conntime: now - 600, subver: '/x/' },
    ];
    case 'uptime': return 86400;
    case 'getnetworkhashps': return 4.1e18;
    case 'getchaintxstats': return { txcount: 4.2e8, txrate: 0.21, window_block_count: 4320 };
    case 'getzmqnotifications': return [{ type: 'pubhashblock', address: 'tcp://0.0.0.0:28332' }];
    case 'listbanned': return [];
    case 'getblockhash': return hashOf(params[0]);
    case 'getblock': { const h = parseInt(params[0], 16);
      return { hash: params[0], height: h, time: now - (TIP - h) * 600 - 60, size: 120000 + (h % 7) * 1000,
        tx: ['c0' + params[0].slice(2), 'aa'.repeat(32), 'bb'.repeat(32)] }; }
    case 'getrawtransaction': { const h = parseInt(params[2], 16);
      return { txid: params[0], vin: [{ coinbase: coinbaseHex(HOSTILE_TAGS[(TIP - h) % HOSTILE_TAGS.length]) }] }; }
    case 'getnodeaddresses': return [
      { time: now - 300, services: 1, address: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb.onion', port: 8333, network: 'onion' },
      { time: now - 900, services: 1, address: 'cccccccccccccccccccccccccccccccccccccccccccccccccccccccc.onion', port: 8333, network: 'onion' },
    ];
    case 'getaddednodeinfo': return [];
    case 'setban': case 'disconnectnode': case 'addnode': case 'stop': return null;
    default: return undefined;
  }
}

function start({ port = 0, user = 'lonestrike', pass = 'rpc-test-pass' } = {}) {
  const calls = [];
  const want = 'Basic ' + Buffer.from(user + ':' + pass).toString('base64');
  const srv = http.createServer((req, res) => {
    if (req.method === 'GET' && req.url === '/__calls') {
      res.setHeader('Content-Type', 'application/json');
      return res.end(JSON.stringify(calls));
    }
    if (req.headers.authorization !== want) { res.statusCode = 401; return res.end(); }
    let b = '';
    req.on('data', (c) => { b += c; });
    req.on('end', () => {
      let r = {};
      try { r = JSON.parse(b); } catch (_) {}
      calls.push({ method: r.method, params: r.params || [] });
      const result = handler(r.method, r.params || []);
      res.setHeader('Content-Type', 'application/json');
      if (result === undefined) {
        res.statusCode = 404;
        return res.end(JSON.stringify({ result: null, error: { code: -32601, message: 'Method not found' }, id: r.id }));
      }
      res.end(JSON.stringify({ result, error: null, id: r.id }));
    });
  });
  return new Promise((resolve) => srv.listen(port, '127.0.0.1', () =>
    resolve({ port: srv.address().port, calls, close: () => new Promise((r) => srv.close(r)) })));
}

module.exports = { start, HOSTILE_TAGS };

if (require.main === module) {
  start({ port: Number(process.argv[2] || 0), user: process.argv[3], pass: process.argv[4] })
    .then((s) => console.log(s.port));
}
