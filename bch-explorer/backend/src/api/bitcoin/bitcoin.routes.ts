import { parseNonnegativeInteger } from '../../utils/api';
import { safeErrorDetails } from '../../utils/error-details';
import { Application, Request, Response } from 'express';
import * as bitcoinjs from 'bitcoinjs-lib';
import config from '../../config';
import websocketHandler from '../websocket-handler';
import mempool from '../mempool';
import feeApi from '../fee-api';
import mempoolBlocks from '../mempool-blocks';
import bitcoinApi from './bitcoin-api-factory';
import { AddressTransactionLookupError } from './address-transaction-lookup-error';
import { Common } from '../common';
import backendInfo from '../backend-info';
import transactionUtils from '../transaction-utils';
import { IPublicApi } from './public-api.interface';
import loadingIndicators from '../loading-indicators';
import { TransactionExtended } from '../../mempool.interfaces';
import logger from '../../logger';
import blocks from '../blocks';
import bitcoinClient from './bitcoin-client';
import difficultyAdjustment from '../difficulty-adjustment';
import { handleError } from '../../utils/api';
import poolsUpdater from '../../tasks/pools-updater';
import chainTips from '../chain-tips';
import FlagValueRepository, { INTERVAL_PRESETS } from '../../repositories/FlagValueRepository';
import BlocksRepository from '../../repositories/BlocksRepository';
import { decodeStaleHistoryCursor } from '../stale-history';

const TXID_REGEX = /^[a-f0-9]{64}$/i;
const BLOCK_HASH_REGEX = /^[a-f0-9]{64}$/i;
const MAX_PSBT_INPUTS = 100;
const ADDRESS_REGEX_MAINNET = /^(?:bitcoincash:)?[a-z0-9]{2,120}$/i;
const ADDRESS_REGEX_TESTNET = /^(?:bchtest:)?[a-z0-9]{2,120}$/i;

function getAddressRegex(): RegExp {
  return config.EXPLORER.NETWORK === 'mainnet' ? ADDRESS_REGEX_MAINNET : ADDRESS_REGEX_TESTNET;
}
const SCRIPT_HASH_REGEX = /^([a-f0-9]{2})+$/i;
const JUST_NUMBERS_REGEX = /^[1-9]\d*$/;
const MAX_TRANSACTION_TIMES = 100;

class BitcoinRoutes {
  public initRoutes(app: Application) {
    app
      .get(config.EXPLORER.API_URL_PREFIX + 'transaction-times', this.getTransactionTimes)
      .get(config.EXPLORER.API_URL_PREFIX + 'difficulty-adjustment', this.getDifficultyChange)
      .get(config.EXPLORER.API_URL_PREFIX + 'fees/recommended', this.getRecommendedFees)
      .get(config.EXPLORER.API_URL_PREFIX + 'fees/precise', this.getPreciseRecommendedFees)
      .get(config.EXPLORER.API_URL_PREFIX + 'fees/mempool-blocks', this.getMempoolBlocks)
      .get(config.EXPLORER.API_URL_PREFIX + 'backend-info', this.getBackendInfo)
      .get(config.EXPLORER.API_URL_PREFIX + 'init-data', this.getInitData)
      .get(config.EXPLORER.API_URL_PREFIX + 'validate-address/:address', this.validateAddress)
      .post(config.EXPLORER.API_URL_PREFIX + 'tx/push', this.$postTransactionForm)
      .get(config.EXPLORER.API_URL_PREFIX + 'blocks', this.getBlocks.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'blocks/:height', this.getBlocks.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash', this.getBlock)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/summary', this.getStrippedBlockTransactions)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/tx/:txid/summary', this.getStrippedBlockTransaction)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/audit-summary', this.getBlockAuditSummary)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/tx/:txid/audit', this.$getBlockTxAuditSummary)
      .get(config.EXPLORER.API_URL_PREFIX + 'blocks/tip/height', this.getBlockTipHeight)
      .post(config.EXPLORER.API_URL_PREFIX + 'psbt/addparents', this.postPsbtCompletion)
      .get(config.EXPLORER.API_URL_PREFIX + 'blocks-bulk/:from', this.getBlocksByBulk.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'blocks-bulk/:from/:to', this.getBlocksByBulk.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'chain-tips', this.getChainTips.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'stale-tips', this.getStaleTips.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'stale-tips/history', this.getStaleHistory.bind(this))
      .post(config.EXPLORER.API_URL_PREFIX + 'prevouts', this.$getPrevouts) // TODO: Prevouts with Verbose (new end-point)
      .post(config.EXPLORER.API_URL_PREFIX + 'txs/package', this.$submitPackage)
      // Internal routes
      .get(config.EXPLORER.API_URL_PREFIX + 'internal/blocks/definition/list', this.getBlockDefinitionHashes)
      .get(config.EXPLORER.API_URL_PREFIX + 'internal/blocks/definition/current', this.getCurrentBlockDefinitionHash)
      .get(config.EXPLORER.API_URL_PREFIX + 'internal/blocks/:definitionHash', this.getBlocksByDefinitionHash)
      .get(config.EXPLORER.API_URL_PREFIX + 'goggles/:interval', this.getTxCountPerFlagValue)
      .get(config.EXPLORER.API_URL_PREFIX + 'goggles/:interval/:bucketSize', this.getTxCountPerFlagValue)
      .get(config.EXPLORER.API_URL_PREFIX + 'goggles/:interval/:bucketSize/:op/:mask', this.getTxCountPerFlagValue)
      .get(config.EXPLORER.API_URL_PREFIX + 'mempool', this.getMempool)
      .get(config.EXPLORER.API_URL_PREFIX + 'mempool/txids', this.getMempoolTxIds)
      .get(config.EXPLORER.API_URL_PREFIX + 'mempool/recent', this.getRecentMempoolTransactions)
      .get(config.EXPLORER.API_URL_PREFIX + 'tx/:txId', this.getTransaction) // TODO: tx with Verbose (new end-point)
      .post(config.EXPLORER.API_URL_PREFIX + 'tx', this.$postTransaction)
      .post(config.EXPLORER.API_URL_PREFIX + 'txs/test', this.$testTransactions)
      .get(config.EXPLORER.API_URL_PREFIX + 'tx/:txId/hex', this.getTransactionHex)
      .get(config.EXPLORER.API_URL_PREFIX + 'tx/:txId/status', this.getTransactionStatus)
      .get(config.EXPLORER.API_URL_PREFIX + 'tx/:txId/outspend/:vout', this.getTransactionOutspend)
      .get(config.EXPLORER.API_URL_PREFIX + 'tx/:txId/outspends', this.getTransactionOutspends)
      .get(config.EXPLORER.API_URL_PREFIX + 'tx/:txId/merkle-proof', this.getTransactionMerkleProof)
      .get(config.EXPLORER.API_URL_PREFIX + 'txs/outspends', this.$getBatchedOutspends)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/header', this.getBlockHeader)
      .get(config.EXPLORER.API_URL_PREFIX + 'blocks/tip/hash', this.getBlockTipHash)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/raw', this.getRawBlock)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/txids', this.getTxIdsForBlock)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/txs', this.getBlockTransactions) // TODO: txs with Verbose (new end-point)
      .get(config.EXPLORER.API_URL_PREFIX + 'block/:hash/txs/:index', this.getBlockTransactions) // TODO: txs with Verbose (new end-point)
      .get(config.EXPLORER.API_URL_PREFIX + 'block-height/:height', this.getBlockHeight)
      .get(
        config.EXPLORER.API_URL_PREFIX + 'address/:address/mempool-summary',
        this.getAddressMempoolSummary.bind(this)
      )
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/summary', this.getAddressSummary.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/transactions', this.getAddressPage.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/transaction-count', this.getAddressCount.bind(this))
      .get(
        config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/mempool-summary',
        this.getAddressMempoolSummary.bind(this)
      )
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/summary', this.getAddressSummary.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/transactions', this.getAddressPage.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/transaction-count', this.getAddressCount.bind(this))
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address', this.getAddress)
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/txs', this.getAddressTransactions)
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/txs/summary', this.getAddressTransactionSummary) // TODO: Requires mempool/electrs backend atm.. I think we can also use fulcrum or bchn here.
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/txs/chain', this.getAddressChainTransactions) // TODO: Requires mempool/electrs backend atm.. I think we can also use fulcrum or bchn here.
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/txs/mempool', this.getAddressMempoolTransactions) // TODO: txs mempool with Verbose (new end-point)
      .get(config.EXPLORER.API_URL_PREFIX + 'address/:address/utxo', this.getAddressUtxo)
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash', this.getScriptHash)
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/txs', this.getScriptHashTransactions)
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/txs/mempool', this.getScriptHashMempoolTransactions) // TODO: txs mempool with Verbose (new end-point)
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/txs/summary', this.getScriptHashTransactionSummary) // TODO: Requires mempool/electrs backend atm.. I think we can also use fulcrum or bchn here.
      .get(config.EXPLORER.API_URL_PREFIX + 'scripthash/:scripthash/utxo', this.getScriptHashUtxo)
      .get(config.EXPLORER.API_URL_PREFIX + 'address-prefix/:prefix', this.getAddressPrefix);
  }

  private async addressProgress(
    req: Request,
    res: Response,
    mode: 'summary' | 'page' | 'count' | 'mempool'
  ): Promise<void> {
    res.setHeader('Cache-Control', 'no-store');
    const scriptHash = req.params.scripthash !== undefined;
    const target = scriptHash ? req.params.scripthash : req.params.address;
    if (config.EXPLORER.BACKEND === 'none') {
      res.status(405).json({ error: 'Address pagination requires Electrum' });
      return;
    }
    if (!(scriptHash ? /^[a-f0-9]{64}$/i.test(target) : getAddressRegex().test(target))) {
      res.status(400).json({ error: scriptHash ? 'Invalid scripthash' : 'Invalid address' });
      return;
    }
    if (
      req.query.cursor !== undefined &&
      (typeof req.query.cursor !== 'string' || !req.query.cursor || req.query.cursor.length > 2048)
    ) {
      res.status(400).json({ error: 'Invalid address cursor', code: 'INVALID_ADDRESS_CURSOR' });
      return;
    }
    const canonical = scriptHash ? target.match(/../g)!.reverse().join('').toLowerCase() : target;
    const controller = new AbortController();
    const close = () => {
      if (!res.writableFinished) controller.abort();
    };
    res.once('close', close);
    try {
      const result =
        mode === 'mempool'
          ? await bitcoinApi.$getAddressMempoolSummary(canonical, scriptHash)
          : mode === 'summary'
            ? await bitcoinApi.$getAddressSummary(canonical, scriptHash)
            : mode === 'page'
              ? await bitcoinApi.$getAddressPage(
                  canonical,
                  scriptHash,
                  req.query.cursor as string | undefined,
                  controller.signal
                )
              : await bitcoinApi.$getAddressCount(
                  canonical,
                  scriptHash,
                  req.query.cursor as string | undefined,
                  controller.signal
                );
      const payload =
        'transactions' in result
          ? { ...result, transactions: transactionUtils.stripVerbosityFromTransactions(result.transactions) }
          : result;
      if (!res.destroyed) res.json(payload);
    } catch (error: any) {
      const status = [400, 405, 409, 422, 503].includes(error?.status)
        ? error.status
        : error?.message === 'Invalid Bitcoin Cash address'
          ? 400
          : 503;
      if (status === 503) res.setHeader('Retry-After', '2');
      if (!res.destroyed)
        res.status(status).json({
          error: status === 503 ? 'Address history temporarily unavailable' : error.message,
          code: error?.code || (status === 503 ? 'ADDRESS_HISTORY_BUSY' : undefined),
          ...(status === 422 && error?.retryable === false ? { retryable: false } : {}),
        });
    } finally {
      res.removeListener('close', close);
    }
  }

  private getAddressMempoolSummary(req: Request, res: Response) {
    return this.addressProgress(req, res, 'mempool');
  }

  private getAddressSummary(req: Request, res: Response) {
    return this.addressProgress(req, res, 'summary');
  }

  private getAddressPage(req: Request, res: Response) {
    return this.addressProgress(req, res, 'page');
  }

  private getAddressCount(req: Request, res: Response) {
    return this.addressProgress(req, res, 'count');
  }

  private getInitData(req: Request, res: Response) {
    try {
      const result = websocketHandler.getSerializedInitData();
      res.set('Content-Type', 'application/json');
      res.send(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get init data');
    }
  }

  private getRecommendedFees(req: Request, res: Response) {
    if (!mempool.isInSync()) {
      res.statusCode = 503;
      res.send('Service Unavailable');
      return;
    }
    const result = feeApi.getRecommendedFee();
    res.json(result);
  }

  private getPreciseRecommendedFees(req: Request, res: Response) {
    if (!mempool.isInSync()) {
      res.statusCode = 503;
      res.send('Service Unavailable');
      return;
    }
    const result = feeApi.getPreciseRecommendedFee();
    res.json(result);
  }

  private getMempoolBlocks(req: Request, res: Response) {
    try {
      const result = mempoolBlocks.getMempoolBlocks();
      res.json(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get mempool blocks');
    }
  }

  private getTransactionTimes(req: Request, res: Response) {
    if (!Array.isArray(req.query.txId)) {
      handleError(req, res, 400, 'Not an array');
      return;
    }
    const requestedTxIds = req.query.txId;
    if (requestedTxIds.length > MAX_TRANSACTION_TIMES) {
      handleError(req, res, 400, 'Too many txids requested');
      return;
    }

    const txIds: string[] = [];
    for (const txid of requestedTxIds) {
      if (typeof txid === 'string' && TXID_REGEX.test(txid)) {
        txIds.push(txid);
      }
    }

    const times = mempool.getFirstSeenForTransactions(txIds);
    res.json(times);
  }

  private async $getBatchedOutspends(req: Request, res: Response): Promise<IPublicApi.Outspend[][] | void> {
    const txids_csv = req.query.txids;
    if (!txids_csv || typeof txids_csv !== 'string') {
      handleError(req, res, 400, 'Invalid txids format');
      return;
    }
    const txids = txids_csv.split(',');
    if (txids.length > 50) {
      handleError(req, res, 400, 'Too many txids requested');
      return;
    }
    if (txids.some((txid) => !TXID_REGEX.test(txid))) {
      handleError(req, res, 400, 'Invalid txids format');
      return;
    }

    try {
      const batchedOutspends = await bitcoinApi.$getBatchedOutspends(
        txids,
        config.EXPLORER.MAX_OUTSPENDS_OUTPUTS || Infinity
      );
      res.json(batchedOutspends);
    } catch (e) {
      if (e instanceof Error && e.message === 'Too many outputs requested') {
        handleError(req, res, 400, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get batched outspends');
    }
  }

  private getBackendInfo(req: Request, res: Response) {
    res.json(backendInfo.getBackendInfo());
  }

  private async getTransaction(req: Request, res: Response) {
    if (!TXID_REGEX.test(req.params.txId)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    try {
      const transaction = await transactionUtils.$getTransactionExtended(req.params.txId, true, false, false, true);
      const nonVerboseTransaction = transactionUtils.stripVerbosityFromTransaction(transaction);
      res.json(nonVerboseTransaction);
    } catch (e) {
      let statusCode = 500;
      if (
        e instanceof Error &&
        e instanceof Error &&
        e.message &&
        e.message.indexOf('No such mempool or blockchain transaction') > -1
      ) {
        statusCode = 404;
        handleError(req, res, statusCode, 'No such mempool or blockchain transaction');
        return;
      }
      handleError(req, res, statusCode, 'Failed to get transaction');
    }
  }

  private async getTransactionHex(req: Request, res: Response) {
    if (!TXID_REGEX.test(req.params.txId)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    try {
      const transaction = await bitcoinApi.$getTransactionHex(req.params.txId);
      res.setHeader('content-type', 'text/plain');
      res.send(transaction);
    } catch (e) {
      let statusCode = 500;
      if (e instanceof Error && e.message && e.message.indexOf('No such mempool or blockchain transaction') > -1) {
        statusCode = 404;
        handleError(req, res, statusCode, 'No such mempool or blockchain transaction');
        return;
      }
      handleError(req, res, statusCode, 'Failed to get raw transaction');
    }
  }

  /**
   * Takes the PSBT as text/plain body, parses it, and adds the full
   * parent transaction to each input that doesn't already have it.
   * This is used for BTCPayServer / Trezor users which need access to
   * the full parent transaction even with segwit inputs.
   * It will respond with a text/plain PSBT in the same format (hex|base64).
   */
  private async postPsbtCompletion(req: Request, res: Response): Promise<void> {
    res.setHeader('content-type', 'text/plain');
    if (typeof req.body !== 'string') {
      handleError(req, res, 400, 'Invalid PSBT format');
      return;
    }
    const raw = req.body.trim();
    const isHex = /^70736274ff/i.test(raw) && raw.length % 2 === 0 && !/[^0-9a-f]/i.test(raw);
    const base64 = raw.replace(/\s/g, '');
    const isBase64 = /^cHNidP[A-Za-z0-9+/]*={0,2}$/.test(base64);
    if (!isHex && !isBase64) {
      handleError(req, res, 400, 'Unable to parse PSBT');
      return;
    }
    let psbt: bitcoinjs.Psbt;
    try {
      psbt = isHex ? bitcoinjs.Psbt.fromHex(raw) : bitcoinjs.Psbt.fromBase64(base64);
    } catch {
      handleError(req, res, 400, 'Unable to parse PSBT');
      return;
    }
    if (psbt.data.inputs.length > MAX_PSBT_INPUTS) {
      handleError(req, res, 400, 'Too many PSBT inputs');
      return;
    }

    const notFoundError = `Couldn't get transaction hex for parent of input`;
    try {
      let isModified = false;
      for (const [index, input] of psbt.data.inputs.entries()) {
        if (!input.nonWitnessUtxo) {
          // Buffer.from ensures it won't be modified in place by reverse()
          const txid = Buffer.from(psbt.txInputs[index].hash).reverse().toString('hex');

          let transactionHex: string;
          // If missing transaction, return 404 status error
          try {
            transactionHex = await bitcoinApi.$getTransactionHex(txid);
            if (!transactionHex) {
              throw new Error('');
            }
          } catch (err) {
            throw new Error(`${notFoundError} #${index} @ ${txid}`);
          }

          psbt.updateInput(index, {
            nonWitnessUtxo: Buffer.from(transactionHex, 'hex'),
          });
          if (!isModified) {
            isModified = true;
          }
        }
      }
      if (isModified) {
        res.send(isHex ? psbt.toHex() : psbt.toBase64());
      } else {
        // Not modified
        // 422 Unprocessable Entity
        // https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/422
        handleError(req, res, 422, `Psbt had no missing nonWitnessUtxos.`);
      }
    } catch (e: any) {
      if (e instanceof Error && new RegExp(notFoundError).test(e.message)) {
        handleError(req, res, 404, notFoundError);
      } else {
        handleError(req, res, 500, 'Failed to process PSBT');
      }
    }
  }

  private async getTransactionStatus(req: Request, res: Response) {
    if (!TXID_REGEX.test(req.params.txId)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    try {
      const transaction = await transactionUtils.$getTransactionExtended(req.params.txId, true);
      const nonVerboseTransaction = transactionUtils.stripVerbosityFromTransaction(transaction);
      res.json(nonVerboseTransaction.status);
    } catch (e) {
      let statusCode = 500;
      if (e instanceof Error && e.message && e.message.indexOf('No such mempool or blockchain transaction') > -1) {
        statusCode = 404;
        handleError(req, res, statusCode, 'No such mempool or blockchain transaction');
        return;
      }
      handleError(req, res, statusCode, 'Failed to get transaction status');
    }
  }

  private async getStrippedBlockTransactions(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    try {
      const transactions = await blocks.$getStrippedBlockTransactions(req.params.hash);
      res.setHeader('Expires', new Date(Date.now() + 1000 * 3600 * 24 * 30).toUTCString());
      res.json(transactions);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get block summary');
    }
  }

  private async getStrippedBlockTransaction(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    if (!TXID_REGEX.test(req.params.txid)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    try {
      const transaction = await blocks.$getSingleTxFromSummary(req.params.hash, req.params.txid);
      if (!transaction) {
        handleError(req, res, 404, `Transaction not found in summary`);
        return;
      }
      res.setHeader('Expires', new Date(Date.now() + 1000 * 3600 * 24 * 30).toUTCString());
      res.json(transaction);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get transaction from summary');
    }
  }

  private async getBlock(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    try {
      const block = await blocks.$getBlock(req.params.hash);

      const blockAge = new Date().getTime() / 1000 - block.timestamp;
      const day = 24 * 3600;
      let cacheDuration;
      if (blockAge > 365 * day) {
        cacheDuration = 30 * day;
      } else if (blockAge > 30 * day) {
        cacheDuration = 10 * day;
      } else {
        cacheDuration = 600;
      }

      res.setHeader('Expires', new Date(Date.now() + 1000 * cacheDuration).toUTCString());
      res.json(block);
    } catch (e: any) {
      handleError(req, res, e?.response?.status === 404 ? 404 : 500, 'Failed to get block');
    }
  }

  private async getBlockHeader(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    try {
      const blockHeader = await bitcoinApi.$getBlockHeader(req.params.hash);
      res.setHeader('content-type', 'text/plain');
      res.send(blockHeader);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get block header');
    }
  }

  private async getBlockAuditSummary(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    try {
      const auditSummary = await blocks.$getBlockAuditSummary(req.params.hash);
      if (auditSummary) {
        res.setHeader('Expires', new Date(Date.now() + 1000 * 3600 * 24 * 30).toUTCString());
        res.json(auditSummary);
      } else {
        handleError(req, res, 404, `Audit not available`);
        return;
      }
    } catch (e) {
      handleError(req, res, 500, 'Failed to get block audit summary');
    }
  }

  private async $getBlockTxAuditSummary(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    if (!TXID_REGEX.test(req.params.txid)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    try {
      const auditSummary = await blocks.$getBlockTxAuditSummary(req.params.hash, req.params.txid);
      if (auditSummary) {
        res.setHeader('Expires', new Date(Date.now() + 1000 * 3600 * 24 * 30).toUTCString());
        res.json(auditSummary);
      } else {
        handleError(req, res, 404, `Transaction audit not available`);
        return;
      }
    } catch (e) {
      handleError(req, res, 500, 'Failed to get transaction audit summary');
    }
  }

  private async getBlocks(req: Request, res: Response) {
    const height = req.params.height === undefined ? undefined : parseInt(req.params.height, 10);
    let phase = 'lookup';
    try {
      if (['mainnet', 'testnet4', 'chipnet', 'scalenet'].includes(config.EXPLORER.NETWORK)) {
        const result = await blocks.$getBlocks(height, 15);
        phase = 'serialization';
        res.setHeader('Expires', new Date(Date.now() + 1000 * 60).toUTCString());
        res.json(result);
      }
    } catch (error) {
      // Log only bounded, sanitised exception fields, never the upstream object.
      logger.err(
        `Failed to get blocks ${JSON.stringify({
          network: config.EXPLORER.NETWORK,
          height: Number.isFinite(height) ? height : null,
          phase,
          error: safeErrorDetails(error),
        })}`
      );
      handleError(req, res, 500, 'Failed to get blocks');
    }
  }

  private async getBlocksByBulk(req: Request, res: Response) {
    try {
      if (config.EXPLORER.MAX_BLOCKS_BULK_QUERY <= 0) {
        handleError(
          req,
          res,
          404,
          `This API is disabled. Set config.MEMPOOL.MAX_BLOCKS_BULK_QUERY to a positive number to enable it.`
        );
        return;
      }
      if (!Common.indexingEnabled()) {
        handleError(req, res, 404, `Indexing is required for this API`);
        return;
      }

      const from = parseNonnegativeInteger(req.params.from);
      if (from === null) {
        handleError(req, res, 400, `Parameter 'from' must be a block height (integer)`);
        return;
      }
      const to =
        req.params.to === undefined ? await bitcoinApi.$getBlockHeightTip() : parseNonnegativeInteger(req.params.to);
      if (to === null) {
        handleError(req, res, 400, `Parameter 'to' must be a block height (integer)`);
        return;
      }
      if (from > to) {
        handleError(req, res, 400, `Parameter 'to' must be a higher block height than 'from'`);
        return;
      }
      if (to - from + 1 > config.EXPLORER.MAX_BLOCKS_BULK_QUERY) {
        handleError(req, res, 400, `You can only query ${config.EXPLORER.MAX_BLOCKS_BULK_QUERY} blocks at once.`);
        return;
      }

      res.setHeader('Expires', new Date(Date.now() + 1000 * 60).toUTCString());
      res.json(await blocks.$getBlocksBetweenHeight(from, to));
    } catch (e) {
      handleError(req, res, 500, 'Failed to get blocks');
    }
  }

  private async getChainTips(req: Request, res: Response) {
    try {
      if (['mainnet', 'testnet4', 'chipnet', 'scalenet'].includes(config.EXPLORER.NETWORK)) {
        // Bitcoin
        res.setHeader('Expires', new Date(Date.now() + 1000 * 60).toUTCString());
        const tips = await chainTips.getChainTips();
        if (tips.length > 0) {
          res.json(tips);
        } else {
          handleError(req, res, 503, `Temporarily unavailable`);
          return;
        }
      }
    } catch (e) {
      handleError(req, res, 500, 'Failed to get chain tips');
    }
  }

  private async getStaleHistory(req: Request, res: Response) {
    // Canonical counterparts may change after a reorg; never cache errors or old pairings.
    res.setHeader('Cache-Control', 'no-store');
    let cursor;
    try {
      cursor = decodeStaleHistoryCursor(req.query.cursor);
    } catch {
      handleError(req, res, 400, 'Invalid stale history cursor');
      return;
    }
    if (!config.DATABASE.ENABLED) {
      handleError(req, res, 503, 'Stale block history is unavailable without a database');
      return;
    }
    try {
      res.json(await BlocksRepository.$getStaleHistory(cursor));
    } catch {
      handleError(req, res, 500, 'Failed to get stale block history');
    }
  }

  private async getStaleTips(req: Request, res: Response) {
    try {
      if (['mainnet', 'testnet4', 'chipnet', 'scalenet'].includes(config.EXPLORER.NETWORK)) {
        const includeOverlap = req.query.overlap === '1';
        if (includeOverlap) {
          res.setHeader('Cache-Control', 'no-store');
          res.setHeader('X-Accel-Expires', '0');
        } else {
          res.setHeader('Expires', new Date(Date.now() + 1000 * 60).toUTCString());
        }
        const tips = includeOverlap ? await chainTips.$getStaleTipsWithOverlap() : chainTips.getStaleTips();
        if (tips.length > 0) {
          res.json(tips);
        } else {
          handleError(req, res, 503, `Temporarily unavailable`);
          return;
        }
      }
    } catch (e) {
      handleError(req, res, 500, 'Failed to get stale tips');
    }
  }

  private async getBlockTransactions(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    try {
      loadingIndicators.setProgress('blocktxs-' + req.params.hash, 0);

      const txIds = await bitcoinApi.$getTxIdsForBlock(req.params.hash);
      const transactions: TransactionExtended[] = [];
      const startingIndex = Math.max(0, parseInt(req.params.index || '0', 10));

      const endIndex = Math.min(startingIndex + 10, txIds.length);
      for (let i = startingIndex; i < endIndex; i++) {
        try {
          const transaction = await transactionUtils.$getTransactionExtended(txIds[i], true, true);
          const nonVerboseTransaction = transactionUtils.stripVerbosityFromTransaction(transaction);
          transactions.push(nonVerboseTransaction);
          loadingIndicators.setProgress(
            'blocktxs-' + req.params.hash,
            ((i - startingIndex + 1) / (endIndex - startingIndex)) * 100
          );
        } catch (e) {
          logger.debug('getBlockTransactions error: ' + (e instanceof Error ? e.message : e));
        }
      }
      res.json(transactions);
    } catch (e) {
      loadingIndicators.setProgress('blocktxs-' + req.params.hash, 100);
      handleError(req, res, 500, 'Failed to get block transactions');
    }
  }

  private async getBlockHeight(req: Request, res: Response) {
    try {
      const blockHash = await bitcoinApi.$getBlockHash(parseInt(req.params.height, 10));
      res.send(blockHash);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get block at height');
    }
  }

  private async getAddress(req: Request, res: Response) {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!getAddressRegex().test(req.params.address)) {
      handleError(req, res, 400, `Invalid address`);
      return;
    }

    try {
      const addressData = await bitcoinApi.$getAddress(req.params.address);
      res.json(addressData);
    } catch (e) {
      if (e instanceof Error && e.message === 'Invalid Bitcoin Cash address') {
        res.status(400).send(e.message);
        return;
      }
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get address');
    }
  }

  /** @deprecated Use GET /address/:address/transactions with cursor pagination. */
  private async getAddressTransactions(req: Request, res: Response): Promise<void> {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!getAddressRegex().test(req.params.address)) {
      handleError(req, res, 400, `Invalid address`);
      return;
    }

    try {
      let lastTxId = '';
      if (req.query.after_txid && typeof req.query.after_txid === 'string') {
        lastTxId = req.query.after_txid;
      }
      const transactions = await bitcoinApi.$getAddressTransactions(req.params.address, lastTxId);
      const nonVerboseTransactions = transactionUtils.stripVerbosityFromTransactions(transactions);
      res.json(nonVerboseTransactions);
    } catch (e) {
      if (e instanceof AddressTransactionLookupError) {
        res.setHeader('Retry-After', '2');
        handleError(req, res, e.status, e.message);
        return;
      }
      if (e instanceof Error && e.message === 'Invalid transaction cursor') {
        handleError(req, res, 400, e.message);
        return;
      }
      if (e instanceof Error && e.message === 'Invalid Bitcoin Cash address') {
        res.status(400).send(e.message);
        return;
      }
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get address transactions');
    }
  }

  private async getAddressUtxo(req: Request, res: Response): Promise<void> {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!getAddressRegex().test(req.params.address)) {
      handleError(req, res, 400, `Invalid address`);
      return;
    }

    try {
      const addressData = await bitcoinApi.$getAddressUtxos(req.params.address);
      res.json(addressData);
    } catch (e) {
      if (e instanceof Error && e.message === 'Invalid Bitcoin Cash address') {
        res.status(400).send(e.message);
        return;
      }
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get address');
    }
  }

  private async getAddressTransactionSummary(req: Request, res: Response): Promise<void> {
    handleError(req, res, 405, 'Address summary lookups require mempool/electrs backend.');
    return;
  }

  private async getAddressChainTransactions(req: Request, res: Response): Promise<void> {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!getAddressRegex().test(req.params.address)) {
      handleError(req, res, 400, `Invalid address`);
      return;
    }
    // TODO: Try to implement this with electrum?
    handleError(req, res, 405, 'Address chain lookups require mempool/electrs backend.');
    return;
  }

  private async getAddressMempoolTransactions(req: Request, res: Response): Promise<void> {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!getAddressRegex().test(req.params.address)) {
      handleError(req, res, 400, `Invalid address`);
      return;
    }

    try {
      const transactions = await bitcoinApi.$getAddressMempoolTransactions(req.params.address);
      const nonVerboseTransactions = transactionUtils.stripVerbosityFromTransactions(transactions);
      res.json(nonVerboseTransactions);
    } catch (e) {
      if (e instanceof AddressTransactionLookupError) {
        res.setHeader('Retry-After', '2');
        handleError(req, res, e.status, e.message);
        return;
      }
      if (e instanceof Error && e.message === 'Invalid Bitcoin Cash address') {
        res.status(400).send(e.message);
        return;
      }
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get address mempool transactions');
    }
  }

  private async getScriptHash(req: Request, res: Response) {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!SCRIPT_HASH_REGEX.test(req.params.scripthash)) {
      handleError(req, res, 400, `Invalid scripthash`);
      return;
    }

    try {
      // electrum expects scripthashes in little-endian
      const electrumScripthash = req.params.scripthash.match(/../g)?.reverse().join('') ?? '';
      const addressData = await bitcoinApi.$getScriptHash(electrumScripthash);
      res.json(addressData);
    } catch (e) {
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get script hash');
    }
  }

  /** @deprecated Use GET /scripthash/:scripthash/transactions with cursor pagination. */
  private async getScriptHashTransactions(req: Request, res: Response): Promise<void> {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!SCRIPT_HASH_REGEX.test(req.params.scripthash)) {
      handleError(req, res, 400, `Invalid scripthash`);
      return;
    }

    try {
      // electrum expects scripthashes in little-endian
      const electrumScripthash = req.params.scripthash.match(/../g)?.reverse().join('') ?? '';
      let lastTxId = '';
      if (req.query.after_txid && typeof req.query.after_txid === 'string') {
        lastTxId = req.query.after_txid;
      }
      const transactions = await bitcoinApi.$getScriptHashTransactions(electrumScripthash, lastTxId);
      const nonVerboseTransactions = transactionUtils.stripVerbosityFromTransactions(transactions);
      res.json(nonVerboseTransactions);
    } catch (e) {
      if (e instanceof AddressTransactionLookupError) {
        res.setHeader('Retry-After', '2');
        handleError(req, res, e.status, e.message);
        return;
      }
      if (e instanceof Error && e.message === 'Invalid transaction cursor') {
        handleError(req, res, 400, e.message);
        return;
      }
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get script hash transactions');
    }
  }

  private async getScriptHashMempoolTransactions(req: Request, res: Response): Promise<void> {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!SCRIPT_HASH_REGEX.test(req.params.scripthash)) {
      handleError(req, res, 400, `Invalid scripthash`);
      return;
    }

    try {
      // electrum expects scripthashes in little-endian
      const electrumScripthash = req.params.scripthash.match(/../g)?.reverse().join('') ?? '';
      const transactions = await bitcoinApi.$getScriptHashMempoolTransactions(electrumScripthash);
      const nonVerboseTransactions = transactionUtils.stripVerbosityFromTransactions(transactions);
      res.json(nonVerboseTransactions);
    } catch (e) {
      if (e instanceof AddressTransactionLookupError) {
        res.setHeader('Retry-After', '2');
        handleError(req, res, e.status, e.message);
        return;
      }
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get script hash mempool transactions');
    }
  }

  private async getScriptHashUtxo(req: Request, res: Response): Promise<void> {
    if (config.EXPLORER.BACKEND === 'none') {
      handleError(req, res, 405, 'Address lookups cannot be used with bitcoind as backend.');
      return;
    }
    if (!SCRIPT_HASH_REGEX.test(req.params.scripthash)) {
      handleError(req, res, 400, `Invalid scripthash`);
      return;
    }

    try {
      // electrum expects scripthashes in little-endian
      const electrumScripthash = req.params.scripthash.match(/../g)?.reverse().join('') ?? '';
      const addressData = await bitcoinApi.$getScriptHashUtxos(electrumScripthash);
      res.json(addressData);
    } catch (e) {
      if (
        e instanceof Error &&
        e.message &&
        (e.message.indexOf('too long') > 0 || e.message.indexOf('confirmed status') > 0)
      ) {
        handleError(req, res, 413, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get script hash utxos');
    }
  }

  private async getScriptHashTransactionSummary(req: Request, res: Response): Promise<void> {
    handleError(req, res, 405, 'Scripthash summary lookups require mempool/electrs backend.');
    return;
  }

  private async getAddressPrefix(req: Request, res: Response) {
    try {
      const addressPrefix = await bitcoinApi.$getAddressPrefix(req.params.prefix);
      res.send(addressPrefix);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get address prefix');
    }
  }

  private async getRecentMempoolTransactions(req: Request, res: Response) {
    const latestTransactions = Object.entries(mempool.getMempool())
      .sort((a, b) => (b[1].firstSeen || 0) - (a[1].firstSeen || 0))
      .slice(0, 10)
      .map((tx) => Common.stripTransaction(tx[1]));

    res.json(latestTransactions);
  }

  private async getMempool(req: Request, res: Response) {
    const info = mempool.getMempoolInfo();
    res.json({
      count: info.size,
      size: info.bytes,
      total_fee: info.total_fee * 1e8, // Currently missing in BCHN at the moment
      fee_histogram: [],
    });
  }

  private async getMempoolTxIds(req: Request, res: Response) {
    try {
      const rawMempool = await bitcoinApi.$getRawMempool();
      res.send(rawMempool);
    } catch (e) {
      handleError(req, res, 500, e instanceof Error ? e.message : e);
    }
  }

  private async getBlockDefinitionHashes(req: Request, res: Response): Promise<void> {
    try {
      const result = await blocks.$getBlockDefinitionHashes();
      if (!result) {
        handleError(req, res, 503, `Service Temporarily Unavailable`);
        return;
      }
      res.setHeader('content-type', 'application/json');
      res.send(result);
    } catch (e) {
      handleError(req, res, 500, e instanceof Error ? e.message : e);
    }
  }

  private async getCurrentBlockDefinitionHash(req: Request, res: Response): Promise<void> {
    try {
      const currentSha = await poolsUpdater.getShaFromDb();
      if (!currentSha) {
        handleError(req, res, 503, `Service Temporarily Unavailable`);
        return;
      }
      res.setHeader('content-type', 'text/plain');
      res.send(currentSha);
    } catch (e) {
      handleError(req, res, 500, e instanceof Error ? e.message : e);
    }
  }

  private async getBlocksByDefinitionHash(req: Request, res: Response): Promise<void> {
    try {
      if (typeof req.params.definitionHash !== 'string') {
        res.status(400).send('Parameter "hash" must be a valid string');
        return;
      }
      const blocksHash = await blocks.$getBlocksByDefinitionHash(req.params.definitionHash as string);
      if (!blocksHash) {
        handleError(req, res, 503, `Service Temporarily Unavailable`);
        return;
      }
      res.setHeader('content-type', 'application/json');
      res.send(blocksHash);
    } catch (e) {
      handleError(req, res, 500, e instanceof Error ? e.message : e);
    }
  }

  private getBlockTipHeight(req: Request, res: Response) {
    try {
      const result = blocks.getCurrentBlockHeight();
      if (!result) {
        handleError(req, res, 503, `Service Temporarily Unavailable`);
        return;
      }
      res.setHeader('content-type', 'text/plain');
      res.send(result.toString());
    } catch (e) {
      handleError(req, res, 500, 'Failed to get height at tip');
    }
  }

  private async getBlockTipHash(req: Request, res: Response) {
    try {
      const result = await bitcoinApi.$getBlockHashTip();
      res.setHeader('content-type', 'text/plain');
      res.send(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get hash at tip');
    }
  }

  private async getRawBlock(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    try {
      const result = await bitcoinApi.$getRawBlock(req.params.hash);
      res.setHeader('content-type', 'application/octet-stream');
      res.send(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get raw block');
    }
  }

  private async getTxIdsForBlock(req: Request, res: Response) {
    if (!BLOCK_HASH_REGEX.test(req.params.hash)) {
      handleError(req, res, 400, `Invalid block hash`);
      return;
    }
    try {
      const result = await bitcoinApi.$getTxIdsForBlock(req.params.hash);
      res.json(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get txids for block');
    }
  }

  private async validateAddress(req: Request, res: Response) {
    if (!getAddressRegex().test(req.params.address)) {
      handleError(req, res, 400, `Invalid address`);
      return;
    }
    try {
      const result = await bitcoinClient.validateAddress(req.params.address);
      res.json(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to validate address');
    }
  }

  private async getTransactionOutspends(req: Request, res: Response) {
    if (!TXID_REGEX.test(req.params.txId)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    try {
      const result = await bitcoinApi.$getOutspends(req.params.txId, config.EXPLORER.MAX_OUTSPENDS_OUTPUTS || Infinity);
      res.json(result);
    } catch (e) {
      if (e instanceof Error && e.message === 'Too many outputs requested') {
        handleError(req, res, 400, e.message);
        return;
      }
      handleError(req, res, 500, 'Failed to get transaction outspends');
    }
  }

  private async getTransactionOutspend(req: Request, res: Response) {
    if (!TXID_REGEX.test(req.params.txId)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    // Check if vout is a valid number
    if (isNaN(parseInt(req.params.vout))) {
      handleError(req, res, 400, `Invalid vout`);
      return;
    }
    try {
      const result = await bitcoinApi.$getOutspend(req.params.txId, parseInt(req.params.vout));
      res.json(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get transaction outspend');
    }
  }

  private async getTransactionMerkleProof(req: Request, res: Response): Promise<void> {
    if (!TXID_REGEX.test(req.params.txId)) {
      handleError(req, res, 400, `Invalid transaction ID`);
      return;
    }
    try {
      const result = await bitcoinApi.$getTransactionMerkleProof(req.params.txId);
      res.json(result);
    } catch (e) {
      handleError(req, res, 500, e instanceof Error ? e.message : 'Failed to get transaction merkle proof');
    }
  }

  private getDifficultyChange(req: Request, res: Response) {
    try {
      const da = difficultyAdjustment.getDifficultyAdjustment();
      if (da) {
        res.json(da);
      } else {
        handleError(req, res, 503, `Service Temporarily Unavailable`);
      }
    } catch (e) {
      handleError(req, res, 500, 'Failed to get difficulty change');
    }
  }

  private async getTxCountPerFlagValue(req: Request, res: Response) {
    try {
      if (!Common.gogglesIndexingEnabled()) {
        handleError(req, res, 404, `Goggles indexing is required for this API`);
        return;
      }

      const presets = INTERVAL_PRESETS;
      const operations = ['and', 'or', 'nor', undefined];
      const intervals = Object.keys(presets);
      const interval = req.params.interval;

      if (!intervals.includes(interval)) {
        handleError(req, res, 400, `Invalid interval, must be one of ${intervals.toString()}`);
        return;
      }

      const validBucketSizes = presets[interval].bucketSizes;
      const rawBucketSize = req.params.bucketSize;
      const bucketSize: number = rawBucketSize === undefined ? validBucketSizes[0] : Number(rawBucketSize);
      if (!Number.isInteger(bucketSize) || !validBucketSizes.includes(bucketSize)) {
        handleError(req, res, 400, `Invalid bucket size, must be ${validBucketSizes.toString()}`);
        return;
      }

      if (!operations.includes(req.params.op)) {
        handleError(req, res, 400, `Invalid operation, must be 'and', 'or', 'nor' or undefined.`);
        return;
      }

      if (req.params.mask && !JUST_NUMBERS_REGEX.test(req.params.mask)) {
        handleError(req, res, 400, `Invalid mask value, must be a positive integer`);
        return;
      }

      const op = req.params.op as 'and' | 'or' | 'nor' | undefined;
      const mask = BigInt(req.params.mask ?? 0n);

      const { tip, tail } = (await FlagValueRepository.$getTipAndTailIndexedByBucketSize(bucketSize)) || {
        tip: undefined,
        tail: undefined,
      };

      if (tip === undefined || tail === undefined) {
        handleError(
          req,
          res,
          503,
          `Historical Goggles data is unavailable: no complete ${bucketSize}-block bucket is indexed`
        );
        return;
      }

      const totalCount = (await FlagValueRepository.$getTotalBlocksIndexedByBucketSize(bucketSize)) ?? tip - tail;

      const startHeight = presets[interval].retentionSpan !== -1 ? tip - presets[interval].retentionSpan : -1;
      const txsCount = await FlagValueRepository.$queryTxCountBasedOnMask(mask, bucketSize, op, startHeight);
      res.header('X-total-count', totalCount.toString());
      // Bucket width does not determine freshness: historical backfills can change
      // long-range results before another bucket completes. Revalidate after one minute.
      res.header('Cache-Control', 'public, max-age=60, must-revalidate');
      res.header('Expires', new Date(Date.now() + 60_000).toUTCString());
      res.send(txsCount);
    } catch (e: any) {
      handleError(req, res, 500, e instanceof Error ? e.message : 'Failed to get flag values');
    }
  }

  private async $postTransaction(req: Request, res: Response) {
    res.setHeader('content-type', 'text/plain');
    try {
      const rawTx = Common.getTransactionFromRequest(req, false);
      const txIdResult = await bitcoinApi.$sendRawTransaction(rawTx);
      res.send(txIdResult);
    } catch (e: any) {
      handleError(
        req,
        res,
        400,
        e.message && e.code
          ? 'sendrawtransaction RPC error: ' + JSON.stringify({ code: e.code })
          : 'Failed to send raw transaction'
      );
    }
  }

  private async $postTransactionForm(req: Request, res: Response) {
    res.setHeader('content-type', 'text/plain');
    try {
      const txHex = Common.getTransactionFromRequest(req, true);
      const txIdResult = await bitcoinClient.sendRawTransaction(txHex);
      res.send(txIdResult);
    } catch (e: any) {
      handleError(
        req,
        res,
        400,
        e.message && e.code
          ? 'sendrawtransaction RPC error: ' + JSON.stringify({ code: e.code })
          : 'Failed to send raw transaction'
      );
    }
  }

  private async $testTransactions(req: Request, res: Response) {
    try {
      const rawTxs = Common.getTransactionsFromRequest(req);
      const allowhighfees = req.query.allowhighfees === '1';
      const result = await bitcoinApi.$testMempoolAccept(rawTxs, allowhighfees);
      res.send(result);
    } catch (e: any) {
      handleError(
        req,
        res,
        400,
        e.message && e.code
          ? 'testmempoolaccept RPC error: ' + JSON.stringify({ code: e.code })
          : 'Failed to test transactions'
      );
    }
  }

  private async $submitPackage(req: Request, res: Response) {
    try {
      const rawTxs = Common.getTransactionsFromRequest(req);
      const allowhighfees = req.query.allowhighfees === '1';
      const result = await bitcoinClient.submitPackage(rawTxs, allowhighfees);
      res.send(result);
    } catch (e: any) {
      handleError(
        req,
        res,
        400,
        e.message && e.code
          ? 'submitpackage RPC error: ' + JSON.stringify({ code: e.code })
          : 'Failed to submit package'
      );
    }
  }

  private async $getPrevouts(req: Request, res: Response) {
    try {
      const outpoints = req.body;
      if (
        !Array.isArray(outpoints) ||
        outpoints.some(
          (item) =>
            item === null ||
            typeof item !== 'object' ||
            Array.isArray(item) ||
            typeof item.txid !== 'string' ||
            !/^[a-fA-F0-9]{64}$/.test(item.txid) ||
            typeof item.vout !== 'number'
        )
      ) {
        handleError(req, res, 400, 'Invalid outpoints format');
        return;
      }

      if (outpoints.length > 250) {
        handleError(req, res, 400, 'Too many outpoints requested');
        return;
      }

      const result = Array(outpoints.length).fill(null);
      const memPool = mempool.getMempool();

      for (let i = 0; i < outpoints.length; i++) {
        const outpoint = outpoints[i];
        let prevout: IPublicApi.Vout | null = null;
        let unconfirmed: boolean | null = null;

        const mempoolTx = memPool[outpoint.txid];
        if (mempoolTx) {
          if (outpoint.vout < mempoolTx.vout.length) {
            prevout = mempoolTx.vout[outpoint.vout];
            unconfirmed = true;
          }
        } else {
          try {
            // TODO: BCH currently doesn't have the patterns argument yet on getTxOut, so we can't use byteCodePattern!
            // But we currently also do not use it (its vout anyways).
            const rawPrevout = await bitcoinClient.getTxOut(outpoint.txid, outpoint.vout, false);
            if (rawPrevout) {
              prevout = {
                value: Math.round(rawPrevout.value * 100000000),
                scriptpubkey: rawPrevout.scriptPubKey.hex,
                scriptpubkey_asm: rawPrevout.scriptPubKey.asm
                  ? transactionUtils.convertScriptSigAsm(rawPrevout.scriptPubKey.hex)
                  : '',
                scriptpubkey_type: transactionUtils.translateScriptPubKeyType(rawPrevout.scriptPubKey.type),
                scriptpubkey_address:
                  rawPrevout.scriptPubKey && rawPrevout.scriptPubKey.addresses
                    ? rawPrevout.scriptPubKey.addresses[0]
                    : '',
                ...(rawPrevout.tokenData?.category !== undefined && { token_category: rawPrevout.tokenData.category }),
                ...(rawPrevout.tokenData?.amount !== undefined && { token_amount: rawPrevout.tokenData.amount }),
                ...(rawPrevout.tokenData?.nft?.capability !== undefined && {
                  token_nft_capability: rawPrevout.tokenData.nft.capability,
                }),
                ...(rawPrevout.tokenData?.nft?.commitment !== undefined && {
                  token_nft_commitment: rawPrevout.tokenData.nft.commitment,
                }),
              };
              unconfirmed = false;
            }
          } catch (e) {
            // Ignore bitcoin client errors, just leave prevout as null
          }
        }

        if (prevout) {
          result[i] = { prevout, unconfirmed };
        }
      }

      res.json(result);
    } catch (e) {
      handleError(req, res, 500, 'Failed to get prevouts');
    }
  }
}

export default new BitcoinRoutes();
