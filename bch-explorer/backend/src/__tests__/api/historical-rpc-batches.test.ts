import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';
import bitcoinClient from '../../api/bitcoin/bitcoin-client';
import blocks from '../../api/blocks';
import mining from '../../api/mining/mining';
import config from '../../config';
import repository from '../../repositories/BlocksRepository';
import { Client } from '../../rpc-api';
import type { RpcBatchOutcome } from '../../rpc-api/jsonrpc';
import shutdown from '../../utils/shutdown';

const hashAt = (height: number) => height.toString(16).padStart(64, '0');
const heights = Array.from({ length: 10 }, (_, i) => i + 1);
const txids = ['coinbase', 'transaction'];

async function serveSerialRpc(resultFor: (params: unknown[]) => unknown, onRequest?: () => void) {
  const server = createServer(async (req, res) => {
    let body = '';
    for await (const chunk of req) {
      body += chunk;
    }
    const request = JSON.parse(body);
    onRequest?.();
    const calls = Array.isArray(request) ? request : [request];
    await delay(calls.length * 50);
    if (res.destroyed) return;
    const replies = calls.map(({ id, params }) => ({ id, result: resultFor(params) }));
    res.end(JSON.stringify(Array.isArray(request) ? replies : replies[0]));
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const rpc = new Client({ host: '127.0.0.1', port: (server.address() as AddressInfo).port, timeout: 200 });
  return {
    rpc,
    close: async () => {
      rpc.destroy();
      await new Promise<void>((resolve) => {
        server.close(() => resolve());
        server.closeAllConnections();
      });
    },
  };
}

function blockIndexingFixture(staleHeight?: number) {
  jest.spyOn(repository, '$blockCountBetweenHeight').mockResolvedValue(0);
  jest.spyOn(repository, '$getMissingBlocksBetweenHeights').mockResolvedValue(heights);
  const validate = jest.spyOn(repository, '$validateChain').mockResolvedValue(true);
  const hashes = jest
    .spyOn(bitcoinClient, 'batch')
    .mockImplementation(async (calls) =>
      calls.map(({ params: [height] }) => ({ ok: true, result: hashAt(Number(height)) }))
    );
  const getBlock = jest.spyOn(bitcoinClient, 'getBlock').mockImplementation(async (hash) => {
    const height = parseInt(String(hash), 16);
    return { hash, height, confirmations: height === staleHeight ? -1 : 1, time: 100, tx: txids };
  });
  const activeHash = jest
    .spyOn(bitcoinClient, 'getBlockHash')
    .mockImplementation(async (height) => hashAt(Number(height)));
  const transactions = jest.spyOn(blocks as any, '$getTransactionsExtended').mockResolvedValue([]);
  jest.spyOn(blocks as any, '$getBlockExtended').mockImplementation(async (block) => block);
  const save = jest.spyOn(repository, '$saveBlockInDatabase').mockResolvedValue(undefined);
  return { hashes, getBlock, activeHash, transactions, save, validate };
}

function coinstatsFixture() {
  jest
    .spyOn(repository, '$getBlocksMissingCoinStatsIndex')
    .mockResolvedValue(heights.map((height) => ({ height, hash: hashAt(height) })));
  const stats = jest.spyOn(bitcoinClient, 'batch').mockImplementation(async (calls) =>
    calls.map(({ params: [, height] }) => ({
      ok: true,
      result: {
        height,
        bestblock: hashAt(Number(height) === 2 ? 99 : Number(height)),
        txouts: Number(height) * 2,
        block_info: { prevout_spent: 0.00000003 },
      },
    }))
  );
  const update = jest.spyOn(repository, '$updateCoinStatsIndexData').mockResolvedValue(undefined);
  return { stats, update };
}

const originalIndexingAmount = config.EXPLORER.INDEXING_BLOCKS_AMOUNT;
beforeEach(() => {
  config.EXPLORER.INDEXING_BLOCKS_AMOUNT = 10;
  jest.spyOn(bitcoinClient, 'getBlockchainInfo').mockResolvedValue({ blocks: 10 });
});

afterEach(() => {
  config.EXPLORER.INDEXING_BLOCKS_AMOUNT = originalIndexingAmount;
  shutdown.stopping = false;
  jest.restoreAllMocks();
});

test('block indexing saves in height order and passes verbosity-1 transaction IDs to hydration', async () => {
  const { hashes, getBlock, transactions, save, validate } = blockIndexingFixture();
  await expect(blocks.$generateBlockDatabase()).resolves.toBe(true);
  expect(hashes.mock.calls.map(([batch]) => batch.length)).toEqual([8, 2]);
  expect(hashes.mock.calls.flatMap(([batch]) => batch)).toEqual(
    heights.map((height) => ({ method: 'getblockhash', params: [height] }))
  );
  expect(getBlock.mock.calls).toEqual(heights.map((height) => [hashAt(height), 1]));
  expect(transactions.mock.calls).toEqual(heights.map((height) => [hashAt(height), height, 100, true, txids, true]));
  expect(save.mock.calls.map(([block]) => block.id)).toEqual(heights.map(hashAt));
  expect(validate).toHaveBeenCalledTimes(1);
});

test('block indexing stops at a prefetched hash that left the active chain', async () => {
  const { hashes, getBlock, transactions, save } = blockIndexingFixture(2);
  await expect(blocks.$generateBlockDatabase()).resolves.toBe(false);
  expect(hashes).toHaveBeenCalledTimes(1);
  expect(getBlock.mock.calls).toEqual([
    [hashAt(1), 1],
    [hashAt(2), 1],
  ]);
  expect(transactions).toHaveBeenCalledTimes(1);
  expect(save.mock.calls.map(([block]) => block.id)).toEqual([hashAt(1)]);
});

test('block indexing budgets time for eight serial hash lookups and cancels in-flight work on shutdown', async () => {
  const batchHeights = heights.slice(0, 8);
  const { hashes, save } = blockIndexingFixture();
  jest.mocked(repository.$getMissingBlocksBetweenHeights).mockResolvedValue(batchHeights);
  let onBatch: (() => void) | undefined;
  const { rpc, close } = await serveSerialRpc(
    ([height]) => hashAt(Number(height)),
    () => onBatch?.()
  );
  hashes.mockImplementation(rpc.batch.bind(rpc));
  try {
    for (const height of batchHeights) {
      await expect(rpc.getBlockHash(height)).resolves.toBe(hashAt(height));
    }
    const calls = batchHeights.map((height) => ({ method: 'getblockhash', params: [height] }));
    await expect(rpc.batch(calls)).rejects.toMatchObject({ code: 'ETIMEDOUT' });
    await expect(blocks.$generateBlockDatabase()).resolves.toBe(true);
    expect(save.mock.calls.map(([block]) => block.id)).toEqual(batchHeights.map(hashAt));

    save.mockClear();
    onBatch = () => shutdown.stop();
    await expect(blocks.$generateBlockDatabase()).resolves.toBe(false);
    await expect(hashes.mock.results.at(-1)?.value).rejects.toMatchObject({ name: 'AbortError' });
    expect(save).not.toHaveBeenCalled();
  } finally {
    await close();
  }
});

test('block indexing checks that a prepared block is still canonical before saving it', async () => {
  const { activeHash, transactions, save } = blockIndexingFixture();
  activeHash.mockResolvedValueOnce(hashAt(99));
  await expect(blocks.$generateBlockDatabase()).resolves.toBe(false);
  expect(transactions).toHaveBeenCalledTimes(1);
  expect(save).not.toHaveBeenCalled();
});

test('coinstats backfill writes matching hashes in order across batches and skips a replaced block', async () => {
  const { stats, update } = coinstatsFixture();
  await mining.$indexCoinStatsIndex();
  expect(stats.mock.calls.map(([batch]) => batch.length)).toEqual([8, 2]);
  expect(stats.mock.calls.flatMap(([batch]) => batch)).toEqual(
    heights.map((height) => ({ method: 'gettxoutsetinfo', params: ['none', height] }))
  );
  expect(update.mock.calls).toEqual(
    heights.filter((height) => height !== 2).map((height) => [hashAt(height), height * 2, 3])
  );
});

test('coinstats backfill budgets time for eight serial BCHN replies and cancels in-flight work on shutdown', async () => {
  const rows = heights.slice(0, 8).map((height) => ({ height, hash: hashAt(height) }));
  jest.spyOn(repository, '$getBlocksMissingCoinStatsIndex').mockResolvedValue(rows);
  const update = jest.spyOn(repository, '$updateCoinStatsIndexData').mockResolvedValue(undefined);
  let onBatch: (() => void) | undefined;
  const { rpc, close } = await serveSerialRpc(
    ([, height]) => ({ height, bestblock: hashAt(Number(height)), txouts: height, block_info: { prevout_spent: 0 } }),
    () => onBatch?.()
  );
  const batch = jest.spyOn(bitcoinClient, 'batch').mockImplementation(rpc.batch.bind(rpc));
  try {
    const calls = rows.map(({ height }) => ({ method: 'gettxoutsetinfo', params: ['none', height] }));
    await expect(rpc.batch(calls)).rejects.toMatchObject({ code: 'ETIMEDOUT' });
    await mining.$indexCoinStatsIndex();
    expect(update.mock.calls).toEqual(rows.map(({ hash, height }) => [hash, height, 0]));

    update.mockClear();
    onBatch = () => shutdown.stop();
    await expect(mining.$indexCoinStatsIndex()).resolves.toBeUndefined();
    await expect(batch.mock.results.at(-1)?.value).rejects.toMatchObject({ name: 'AbortError' });
    expect(update).not.toHaveBeenCalled();
  } finally {
    await close();
  }
});

test.each(['shutdown', 'item error'])('coinstats backfill keeps prior writes and stops after %s', async (reason) => {
  const { stats, update } = coinstatsFixture();
  if (reason === 'shutdown') {
    update.mockImplementationOnce(async () => shutdown.stop());
    await mining.$indexCoinStatsIndex();
  } else {
    const getStats = stats.getMockImplementation()!;
    const error = Object.assign(new Error('index unavailable'), { code: -8 });
    stats.mockImplementationOnce(async (calls) => {
      const replies: RpcBatchOutcome[] = await getStats(calls);
      replies[1] = { ok: false, error };
      return replies;
    });
    await expect(mining.$indexCoinStatsIndex()).rejects.toBe(error);
  }
  expect(stats).toHaveBeenCalledTimes(1);
  expect(update.mock.calls).toEqual([[hashAt(1), 2, 3]]);
});
