jest.mock('../../api/blocks', () => ({ __esModule: true, default: {} }));
jest.mock('../../api/bitcoin/bitcoin-api-factory', () => ({ __esModule: true, default: {} }));
import express from 'express';
import { createServer, Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';
import BitcoinApi from '../../api/bitcoin/bitcoin-api';
import ElectrumApi from '../../api/bitcoin/electrum-api';
import bitcoinApi from '../../api/bitcoin/bitcoin-api-factory';
import routes from '../../api/bitcoin/bitcoin.routes';
import config from '../../config';
import { Client } from '../../rpc-api';
import type { RpcBatchCall, RpcBatchOutcome } from '../../rpc-api/jsonrpc';

function fixture(outputs: Record<string, number>) {
  const client = {
    getTxOut: jest.fn(async (_txid: string, vout: number) => (vout % 2 ? null : {})),
    batch: jest.fn(async (calls: RpcBatchCall[]): Promise<RpcBatchOutcome[]> =>
      calls.map(({ params: [, vout] }) => ({ ok: true, result: Number(vout) % 2 ? null : {} }))
    ),
  };
  const api = new BitcoinApi(client);
  const raw = jest.spyOn(api, '$getRawTransaction').mockImplementation(
    async (txid) =>
      ({
        vout: Array.from({ length: outputs[txid] }, () => ({})),
        status: { block_height: 1 },
      }) as any
  );
  return { api, raw, client };
}

test('single budget accepts boundary and rejects before output RPCs above it', async () => {
  const { api, client } = fixture({ tx: 3 });
  await expect(api.$getOutspends('tx', 3)).resolves.toHaveLength(3);
  client.batch.mockClear();
  await expect(api.$getOutspends('tx', 2)).rejects.toThrow('Too many outputs requested');
  expect(client.getTxOut).not.toHaveBeenCalled();
  expect(client.batch).not.toHaveBeenCalled();
});

test('batch shares remaining budget and stops before over-budget output RPCs or later transactions', async () => {
  const { api, raw, client } = fixture({ a: 2, b: 2, c: 1 });
  await expect(api.$getBatchedOutspends(['a', 'b'], 4)).resolves.toHaveLength(2);
  client.batch.mockClear();
  raw.mockClear();
  await expect(api.$getBatchedOutspends(['a', 'b', 'c'], 3)).rejects.toThrow('Too many outputs requested');
  expect(client.batch).toHaveBeenCalledTimes(1);
  expect(client.getTxOut).not.toHaveBeenCalled();
  expect(raw.mock.calls.map((call) => call[0])).toEqual(['a', 'b']);
});

test('zero remaining allows empty transactions and internal callers remain unlimited', async () => {
  const { api } = fixture({ a: 2, empty: 0 });
  await expect(api.$getBatchedOutspends(['a', 'empty'], 2)).resolves.toEqual([[{ spent: false }, { spent: true }], []]);
  const original = config.EXPLORER.MAX_OUTSPENDS_OUTPUTS;
  config.EXPLORER.MAX_OUTSPENDS_OUTPUTS = 1;
  try {
    await expect(api.$getBatchedOutspendsInternal(['a', 'a'])).resolves.toHaveLength(2);
  } finally {
    config.EXPLORER.MAX_OUTSPENDS_OUTPUTS = original;
  }
});

test('repeated transaction IDs consume cumulative output budget', async () => {
  const { api, client } = fixture({ a: 2 });
  await expect(api.$getBatchedOutspends(['a', 'a'], 3)).rejects.toThrow('Too many outputs requested');
  expect(client.batch).toHaveBeenCalledTimes(1);
  expect(client.getTxOut).not.toHaveBeenCalled();
});

test('unlimited output checks stay ordered across bounded batches and a single-output tail', async () => {
  const { api, client } = fixture({ a: 17 });
  await expect(api.$getOutspends('a')).resolves.toEqual(Array.from({ length: 17 }, (_, i) => ({ spent: i % 2 === 1 })));
  expect(client.batch.mock.calls.map(([calls]) => calls.map(({ params }) => params))).toEqual([
    Array.from({ length: 8 }, (_, i) => ['a', i]),
    Array.from({ length: 8 }, (_, i) => ['a', i + 8]),
  ]);
  expect(client.getTxOut.mock.calls).toEqual([['a', 16]]);
});

test('height-zero and empty transactions require no output RPCs', async () => {
  const { api, raw, client } = fixture({ empty: 0 });
  await expect(api.$getOutspends('empty')).resolves.toEqual([]);
  raw.mockResolvedValueOnce({ vout: [{}, {}], status: { block_height: 0 } } as any);
  await expect(api.$getOutspends('genesis')).resolves.toEqual([{ spent: false }, { spent: false }]);
  expect(client.batch).not.toHaveBeenCalled();
  expect(client.getTxOut).not.toHaveBeenCalled();
});

test('Electrum inherits base budget enforcement', () => {
  expect(ElectrumApi.prototype.$getOutspends).toBe(BitcoinApi.prototype.$getOutspends);
  expect(ElectrumApi.prototype.$getBatchedOutspends).toBe(BitcoinApi.prototype.$getBatchedOutspends);
});

test.each([0, 100000])('public routes pass budget %i and map excess to 400', async (budget) => {
  const original = config.EXPLORER.MAX_OUTSPENDS_OUTPUTS;
  config.EXPLORER.MAX_OUTSPENDS_OUTPUTS = budget;
  const mock = jest.fn().mockRejectedValue(new Error('Too many outputs requested'));
  Object.assign(bitcoinApi, { $getOutspends: mock, $getBatchedOutspends: mock });
  const txid = '1'.repeat(64);
  try {
    for (const [method, req, firstArg] of [
      ['getTransactionOutspends', { params: { txId: txid } }, txid],
      ['$getBatchedOutspends', { query: { txids: txid } }, [txid]],
    ] as const) {
      const res: any = { status: jest.fn().mockReturnThis(), json: jest.fn(), send: jest.fn() };
      await (routes as any)[method]({ ...req, accepts: () => true }, res);
      expect(mock).toHaveBeenLastCalledWith(firstArg, budget || Infinity);
      expect(res.status).toHaveBeenCalledWith(400);
    }
  } finally {
    config.EXPLORER.MAX_OUTSPENDS_OUTPUTS = original;
  }
});

test('both public routes preserve output order and return 500 for a failed item without returning partial results', async () => {
  const txid = '1'.repeat(64);
  const { api, client } = fixture({ [txid]: 2 });
  Object.assign(bitcoinApi, {
    $getOutspends: api.$getOutspends.bind(api),
    $getBatchedOutspends: api.$getBatchedOutspends.bind(api),
  });
  const expected = [{ spent: false }, { spent: true }];
  for (const [method, req, response] of [
    ['getTransactionOutspends', { params: { txId: txid } }, expected],
    ['$getBatchedOutspends', { query: { txids: txid } }, [expected]],
  ] as const) {
    const res = {
      status: jest.fn().mockReturnThis(),
      json: jest.fn(),
      send: jest.fn(),
      removeHeader: jest.fn(),
      setHeader: jest.fn(),
    };
    const request = { ...req, accepts: () => true };
    await (routes as any)[method](request, res);
    expect(res.json).toHaveBeenCalledWith(response);
    res.json.mockClear();
    client.batch.mockResolvedValueOnce([
      { ok: true, result: null },
      { ok: false, error: Object.assign(new Error('bad parameter'), { code: -8 }) },
    ]);
    await (routes as any)[method](request, res);
    expect(res.status).toHaveBeenCalledWith(500);
    expect(res.json.mock.calls).toEqual([[{ error: expect.stringMatching(/^Failed to get /) }]]);
  }
});

test('both public outspends routes allow eight serial BCHN replies to exceed the single-call timeout', async () => {
  const txid = '1'.repeat(64);
  const calls = Array.from({ length: 8 }, (_, vout) => ({ method: 'gettxout', params: [txid, vout] }));
  const rpcServer = createServer(async (req, res) => {
    let body = '';
    for await (const chunk of req) {
      body += chunk;
    }
    const request = JSON.parse(body);
    const batch = Array.isArray(request) ? request : [request];
    await delay(batch.length * 50);
    const replies = batch.map(({ id, params: [, vout] }) => ({ id, result: vout % 2 ? null : { confirmations: 1 } }));
    res.end(JSON.stringify(Array.isArray(request) ? replies : replies[0]));
  });
  const app = express();
  routes.initRoutes(app);
  const apiServer = createServer(app);
  const servers = [rpcServer, apiServer];
  await Promise.all(servers.map((server) => new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))));
  const port = (server: Server) => (server.address() as AddressInfo).port;
  const rpc = new Client({ host: '127.0.0.1', port: port(rpcServer), timeout: 200 });
  try {
    const actual = new BitcoinApi(rpc);
    jest.spyOn(actual, '$getRawTransaction').mockResolvedValue({
      vout: Array.from({ length: calls.length }, () => ({})),
      status: { block_height: 1 },
    } as any);
    Object.assign(bitcoinApi, {
      $getOutspends: actual.$getOutspends.bind(actual),
      $getBatchedOutspends: actual.$getBatchedOutspends.bind(actual),
    });

    await expect(rpc.batch(calls)).rejects.toMatchObject({ code: 'ETIMEDOUT' });
    const base = `http://127.0.0.1:${port(apiServer)}${config.EXPLORER.API_URL_PREFIX}`;
    const expected = calls.map(({ params: [, vout] }) => ({ spent: Number(vout) % 2 === 1 }));
    const responses = await Promise.all([
      fetch(`${base}tx/${txid}/outspends`),
      fetch(`${base}txs/outspends?txids=${txid}`),
    ]);
    expect(responses.map(({ status }) => status)).toEqual([200, 200]);
    await expect(Promise.all(responses.map((response) => response.json()))).resolves.toEqual([expected, [expected]]);
  } finally {
    rpc.destroy();
    await Promise.all(
      servers.map(
        (server) =>
          new Promise<void>((resolve) => {
            server.close(() => resolve());
            server.closeAllConnections();
          })
      )
    );
  }
});

test('Electrum instances enforce output budget before output RPCs', async () => {
  const { client } = fixture({});
  const api = new ElectrumApi(client);
  jest.spyOn(api, '$getRawTransaction').mockResolvedValue({ vout: [{}, {}] } as any);
  await expect(api.$getOutspends('a')).resolves.toEqual([{ spent: false }, { spent: true }]);
  client.batch.mockClear();
  await expect(api.$getBatchedOutspends(['a'], 1)).rejects.toThrow('Too many outputs requested');
  expect(client.batch).not.toHaveBeenCalled();
  expect(client.getTxOut).not.toHaveBeenCalled();
});
