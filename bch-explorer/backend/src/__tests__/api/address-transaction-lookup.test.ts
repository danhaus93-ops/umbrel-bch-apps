jest.mock('../../api/memory-cache', () => ({ __esModule: true, default: { get: jest.fn(), set: jest.fn() } }));
jest.mock('../../api/blocks', () => ({ __esModule: true, default: { getCurrentBlockHeight: () => 1 } }));
jest.mock('../../api/mempool', () => ({ __esModule: true, default: { getMempool: () => ({}) } }));
jest.mock('../../api/bitcoin/bitcoin-api-factory', () => ({ __esModule: true, default: {}, bitcoinCoreApi: {} }));

import express from 'express';
import { createRequire } from 'node:module';
import { AddressInfo } from 'node:net';
import { Server } from 'node:http';
import routes from '../../api/bitcoin/bitcoin.routes';
import api from '../../api/bitcoin/bitcoin-api-factory';
import ElectrumApi from '../../api/bitcoin/electrum-api';
import config from '../../config';
import logger from '../../logger';
import memoryCache from '../../api/memory-cache';

const loadRpcModule = createRequire(__filename);
const { Client } = loadRpcModule('../../rpc-api');
const address = 'qzr2x6zh5q44klrgzdgu96fhe3q77f36hq3vfwvatu';
const good = 'b9090cc660cc106e1ccfd754133c4313c0568bc4bacbfa6bcce3133ff07969fa';
const stale = '8629c27e414c6029bfcacdc69f1be54affe4fca749643c30f561ce14b0e8795f';
const script = '76a91486a36857a02b5b7c681351c2e937cc41ef263ab888ac';
const hash = 'a'.repeat(64);
const nodeError = {
  code: -5,
  message:
    'No such mempool transaction. Use -txindex to enable blockchain transaction queries. Use gettransaction for wallet transactions.',
};
const coinbase = {
  version: 2,
  size: 95,
  locktime: 0,
  vin: [{ coinbase: '510101062f41424c412f', sequence: 4294967295 }],
  vout: [{ value: 50, n: 0, scriptPubKey: { hex: script, type: 'pubkeyhash', address: 'bchreg:' + address } }],
  confirmations: 1,
  blockhash: hash,
  blocktime: 1796754168,
};
const explorer = Object.create(ElectrumApi.prototype);
const snapshot = jest.fn();
let rows: { tx_hash: string; height: number }[];
let missing: boolean;
let server: Server;
let url: string;
let scriptHashUrl: string;
let client: InstanceType<typeof Client>;
const previousBackend = config.EXPLORER.BACKEND;

beforeAll(async () => {
  config.EXPLORER.BACKEND = 'electrum';
  const app = express();
  app.post('/', express.json({ type: () => true }), (req, res) => {
    const { id, params } = req.body;
    const txid = params[0];
    if (txid === stale && missing) {
      res.status(500).json({ id, result: null, error: nodeError });
      return;
    }
    res.json({ id, result: { ...coinbase, txid }, error: null });
  });
  Object.assign(api, {
    $getAddressPage: explorer.$getAddressPage.bind(explorer),
    $getScriptHashTransactions: explorer.$getScriptHashTransactions.bind(explorer),
  });
  routes.initRoutes(app);
  server = app.listen(0, '127.0.0.1');
  await new Promise<void>((resolve) => server.once('listening', resolve));
  const port = (server.address() as AddressInfo).port;
  url = 'http://127.0.0.1:' + port + config.EXPLORER.API_URL_PREFIX + 'address/' + address + '/';
  scriptHashUrl = 'http://127.0.0.1:' + port + config.EXPLORER.API_URL_PREFIX + 'scripthash/' + hash + '/';
  client = new Client({ host: '127.0.0.1', port });
  Object.assign(explorer, {
    bitcoindClient: {
      validateAddress: async () => ({ isvalid: true, scriptPubKey: script }),
      getRawTransaction: client.getRawTransaction.bind(client),
    },
    paginationKey: async () => ({ key: script }),
    pagination: {
      page: async () => ({ rows: [...rows], snapshotHeight: 1, snapshotHash: hash, complete: true, nextCursor: null }),
    },
    $getBlockHash: snapshot,
  });
});

afterAll(async () => {
  config.EXPLORER.BACKEND = previousBackend;
  client.destroy();
  await new Promise<void>((resolve) => server.close(() => resolve()));
});

beforeEach(() => {
  jest.clearAllMocks();
  snapshot.mockReset().mockResolvedValue(hash);
  rows = [{ tx_hash: good, height: 2 }];
  missing = true;
});

test('paginated history reports a missing transaction and recovers on retry', async () => {
  const request = () => fetch(url + 'transactions');
  rows.push({ tx_hash: stale, height: 1 });
  const response = await request();
  expect(response.status).toBe(503);
  expect(response.headers.get('retry-after')).toBe('2');
  expect(await response.json()).toEqual({
    error: 'Address history temporarily unavailable',
    code: 'ADDRESS_TRANSACTION_LOOKUP_FAILED',
  });
  expect(logger.warn).toHaveBeenCalledTimes(1);
  expect(logger.warn).toHaveBeenCalledWith(expect.stringContaining(stale));
  expect(logger.warn).toHaveBeenCalledWith(expect.stringContaining(nodeError.message));

  missing = false;
  const retry = await request();
  expect(retry.status).toBe(200);
  expect(await retry.json()).toMatchObject({ transactions: [{ txid: good }, { txid: stale }] });
});

test('legacy script-hash history returns a retryable error', async () => {
  jest.spyOn(memoryCache, 'get').mockReturnValueOnce([{ tx_hash: stale, height: 1 }]);
  const response = await fetch(scriptHashUrl + 'txs');
  expect(response.status).toBe(503);
  expect(response.headers.get('retry-after')).toBe('2');
  expect(await response.json()).toEqual({ error: 'Address history temporarily unavailable' });
  expect(logger.warn).toHaveBeenCalledWith(expect.stringContaining(stale));
});

test.each(['changed hash', 'height out of range'])('resets the cursor on %s', async (reason) => {
  rows.push({ tx_hash: stale, height: 1 });
  if (reason === 'changed hash') {
    snapshot.mockResolvedValue('b'.repeat(64));
  } else {
    snapshot.mockRejectedValue(Object.assign(new Error('Block height out of range'), { code: -8 }));
  }
  const response = await fetch(url + 'transactions');
  expect(response.status).toBe(409);
  expect(await response.json()).toMatchObject({ code: 'ADDRESS_SNAPSHOT_CHANGED' });
});

test('returns a retryable error without a snapshot RPC after a lookup timeout', async () => {
  jest
    .spyOn(explorer.bitcoindClient, 'getRawTransaction')
    .mockRejectedValueOnce(Object.assign(new Error('ETIMEDOUT'), { code: 'ETIMEDOUT' }));
  const response = await fetch(url + 'transactions');
  expect(response.status).toBe(503);
  expect(await response.json()).toMatchObject({ code: 'ADDRESS_TRANSACTION_LOOKUP_FAILED' });
  expect(snapshot).not.toHaveBeenCalled();
});

test('preserves the original error from an adapter that rejects with a string', async () => {
  jest.spyOn(explorer.bitcoindClient, 'getRawTransaction').mockRejectedValueOnce('adapter failure');
  await expect(explorer.$getRawTransaction(good)).rejects.toBe('adapter failure');
});

test('rejects empty inputs during fee calculation', async () => {
  jest.spyOn(explorer.bitcoindClient, 'getRawTransaction').mockResolvedValueOnce({ ...coinbase, txid: good, vin: [] });
  await expect(explorer.$getRawTransaction(good, false, true)).rejects.toThrow(
    'Transaction ' + good + ' has no inputs'
  );
});
