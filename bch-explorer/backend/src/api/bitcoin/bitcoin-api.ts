import { AddressMempoolSummary, AddressPageMetadata, AddressCountPage } from './address-pagination';
import { AbstractBitcoinApi, BlockTransactionFetchOptions } from './bitcoin-api-abstract-factory';
import { IBitcoinApi, SubmitPackageResult, TestMempoolAcceptResult } from './bitcoin-api.interface';
import { IPublicApi } from './public-api.interface';
import blocks from '../blocks';
import mempool from '../mempool';
import { VerboseTransactionExtended } from '../../mempool.interfaces';
import transactionUtils from '../transaction-utils';
import { Common } from '../common';

import { PrevoutCache, PrevoutResolver } from './prevout-cache';
import type { Client } from '../../rpc-api';
import shutdown from '../../utils/shutdown';

// In regtest, eight cut outspends latency while limiting the impact on other RPCs under saturation.
const OUTSPENDS_BATCH_SIZE = 8;

class BitcoinApi implements AbstractBitcoinApi {
  private rawMempoolCache: IBitcoinApi.RawMempool | null = null;
  protected bitcoindClient: any;

  constructor(bitcoinClient: any) {
    this.bitcoindClient = bitcoinClient;
  }

  static convertBlock(block: IBitcoinApi.Block): IPublicApi.Block {
    const returnBlock = {
      id: block.hash,
      height: block.height,
      version: block.version,
      timestamp: block.time,
      bits: parseInt(block.bits, 16),
      nonce: block.nonce,
      difficulty: block.difficulty,
      merkle_root: block.merkleroot,
      tx_count: block.nTx,
      size: block.size,
      previousblockhash: block.previousblockhash,
      mediantime: block.mediantime,
      stale: block.confirmations === -1,
    };
    // ABLA state is optional
    const ablaState = block.ablastate;
    if (ablaState) {
      returnBlock['abla_state'] = {
        block_size: ablaState.blocksize,
        block_size_limit: ablaState.blocksizelimit,
        next_block_size_limit: ablaState.nextblocksizelimit,
      };
    }

    return returnBlock;
  }

  $getRawTransaction(
    txId: string,
    skipConversion = false,
    addPrevout = false,
    lazyPrevouts = false
  ): Promise<IPublicApi.VerboseTransaction | IBitcoinApi.VerboseTransaction> {
    // If the transaction is in the mempool we already converted and fetched the fee. Only prevouts are missing
    const txInMempool = mempool.getMempool()[txId];
    if (txInMempool && addPrevout) {
      return this.$addPrevouts(txInMempool);
    }

    // This is using the convertTransaction with requires verbosity 2 + patterns, ignore blockhash argument (use an empty string)
    return this.bitcoindClient
      .getRawTransaction(txId, 2, '', true)
      .then((transaction: IBitcoinApi.VerboseTransaction) => {
        if (skipConversion) {
          transaction.vout.forEach((vout) => {
            vout.value = Math.round(vout.value * 100000000);
          });
          return transaction;
        }
        return this.$convertTransaction(transaction, addPrevout, lazyPrevouts);
      })
      .catch((e: unknown) => {
        const message = (e as { message?: unknown } | null)?.message;
        if (typeof message === 'string' && message.startsWith('The genesis block coinbase')) {
          return this.$returnCoinbaseTransaction();
        }
        throw e;
      });
  }

  async $getRawTransactions(txids: string[]): Promise<IPublicApi.VerboseTransaction[]> {
    const txs: IPublicApi.VerboseTransaction[] = [];
    for (const txid of txids) {
      try {
        const tx = (await this.$getRawTransaction(txid, false, true)) as IPublicApi.VerboseTransaction;
        txs.push(tx);
      } catch (err) {
        // skip failures
      }
    }
    return txs;
  }

  $getMempoolTransactions(txids: string[]): Promise<IPublicApi.Transaction[]> {
    throw new Error('Method getMempoolTransactions not supported by the Bitcoin RPC API.');
  }

  $getAllMempoolTransactions(lastTxid?: string, max_txs?: number): Promise<IPublicApi.Transaction[]> {
    throw new Error('Method getAllMempoolTransactions not supported by the Bitcoin RPC API.');
  }

  async $getTransactionHex(txId: string): Promise<string> {
    const txInMempool = mempool.getMempool()[txId];
    if (txInMempool && txInMempool.hex) {
      return txInMempool.hex;
    }

    return this.bitcoindClient.getRawTransaction(txId, true).then((transaction: IBitcoinApi.VerboseTransaction) => {
      return transaction.hex;
    });
  }

  $getTransactionMerkleProof(txId: string): Promise<IPublicApi.MerkleProof> {
    throw new Error('Method getTransactionMerkleProof not supported by the Bitcoin RPC API.');
  }

  $getBlockHeightTip(): Promise<number> {
    return this.bitcoindClient.getBlockCount();
  }

  $getBlockHashTip(): Promise<string> {
    return this.bitcoindClient.getBestBlockHash();
  }

  $getTxIdsForBlock(hash: string): Promise<string[]> {
    return this.bitcoindClient.getBlock(hash, 1).then((rpcBlock: IBitcoinApi.Block) => rpcBlock.tx);
  }

  async $getTxsForBlock(
    hash: string,
    _fallbackToCore = false,
    options: BlockTransactionFetchOptions = {}
  ): Promise<IPublicApi.VerboseTransaction[]> {
    // This is using the convertTransaction with requires verbosity 2 + patterns
    const verboseBlock: IBitcoinApi.VerboseBlock = await this.bitcoindClient.getBlock(hash, 2, true);
    const cache =
      options.reusePrevouts === true && verboseBlock.confirmations !== -1
        ? new PrevoutCache(
            verboseBlock,
            async (id) => this.$getRawTransaction(id, false, false) as Promise<IPublicApi.VerboseTransaction>
          )
        : undefined;
    const resolver = cache?.eligible ? cache.resolve : undefined;
    const transactions: IPublicApi.VerboseTransaction[] = [];
    try {
      for (const tx of verboseBlock.tx) {
        const converted = await this.$convertTransaction(tx, true, false, verboseBlock.confirmations === -1, resolver);
        converted.status = {
          confirmed: true,
          block_height: verboseBlock.height,
          block_hash: hash,
          block_time: verboseBlock.time,
        };
        transactions.push(converted);
      }
      return transactions;
    } finally {
      cache?.clear();
    }
  }

  $getRawBlock(hash: string): Promise<Buffer> {
    return this.bitcoindClient.getBlock(hash, 0).then((raw: string) => Buffer.from(raw, 'hex'));
  }

  $getBlockHash(height: number): Promise<string> {
    return this.bitcoindClient.getBlockHash(height);
  }

  $getBlockHeader(hash: string): Promise<string> {
    return this.bitcoindClient.getBlockHeader(hash, false);
  }

  async $getBlock(hash: string): Promise<IPublicApi.Block> {
    const foundBlock = blocks.getBlocks().find((block) => block.id === hash);
    if (foundBlock) {
      return foundBlock;
    }

    return this.bitcoindClient.getBlock(hash).then((block: IBitcoinApi.Block) => BitcoinApi.convertBlock(block));
  }

  async $getAddressMempoolSummary(_target: string, _scriptHash = false): Promise<AddressMempoolSummary> {
    throw Object.assign(new Error('Address mempool summary requires Electrum'), { status: 405 });
  }

  async $getAddressSummary(
    _target: string,
    _scriptHash = false
  ): Promise<{ address: string; confirmedBalance: number; pendingBalance: number; electrum: true }> {
    throw Object.assign(new Error('Address pagination requires Electrum'), { status: 405 });
  }

  async $getAddressPage(
    _target: string,
    _scriptHash = false,
    _cursor?: string,
    _signal?: AbortSignal
  ): Promise<AddressPageMetadata & { transactions: IPublicApi.VerboseTransaction[] }> {
    throw Object.assign(new Error('Address pagination requires Electrum'), { status: 405 });
  }

  async $getAddressCount(
    _target: string,
    _scriptHash = false,
    _cursor?: string,
    _signal?: AbortSignal
  ): Promise<AddressCountPage> {
    throw Object.assign(new Error('Address pagination requires Electrum'), { status: 405 });
  }

  $getAddress(address: string): Promise<IPublicApi.Address> {
    throw new Error('Method getAddress not supported by the Bitcoin RPC API.');
  }

  $getAddressTransactions(address: string, lastSeenTxId: string): Promise<IPublicApi.VerboseTransaction[]> {
    throw new Error('Method getAddressTransactions not supported by the Bitcoin RPC API.');
  }

  $getAddressMempoolTransactions(address: string): Promise<IPublicApi.VerboseTransaction[]> {
    throw new Error('Method getAddressMempoolTransactions not supported by the Bitcoin RPC API.');
  }

  $getAddressUtxos(address: string): Promise<IPublicApi.UTXO[]> {
    throw new Error('Method getAddressUtxos not supported by the Bitcoin RPC API.');
  }

  $getScriptHash(scripthash: string): Promise<IPublicApi.ScriptHash> {
    throw new Error('Method getScriptHash not supported by the Bitcoin RPC API.');
  }

  $getScriptHashTransactions(scripthash: string, lastSeenTxId: string): Promise<IPublicApi.VerboseTransaction[]> {
    throw new Error('Method getScriptHashTransactions not supported by the Bitcoin RPC API.');
  }

  $getScriptHashUtxos(scripthash: string): Promise<IPublicApi.UTXO[]> {
    throw new Error('Method getScriptHashUtxos not supported by the Bitcoin RPC API.');
  }

  $getScriptHashMempoolTransactions(scripthash: string): Promise<IPublicApi.VerboseTransaction[]> {
    throw new Error('Method getScriptHashMempoolTransactions not supported by the Bitcoin RPC API.');
  }

  $getOutspend(txId: string, vout: number): Promise<IPublicApi.DetailedOutspend> {
    throw new Error('Method getScriptHashMempoolTransactions not supported by the Bitcoin RPC API.');
  }

  $getRawMempool(): Promise<IPublicApi.Transaction['txid'][]> {
    return this.bitcoindClient.getRawMemPool();
  }

  $getAddressPrefix(prefix: string): string[] {
    const found: { [address: string]: string } = {};
    const mp = mempool.getMempool();
    for (const tx in mp) {
      for (const vout of mp[tx].vout) {
        if (vout.scriptpubkey_address?.indexOf(prefix) === 0) {
          found[vout.scriptpubkey_address] = '';
          if (Object.keys(found).length >= 10) {
            return Object.keys(found);
          }
        }
      }
      for (const vin of mp[tx].vin) {
        if (vin.prevout?.scriptpubkey_address?.indexOf(prefix) === 0) {
          found[vin.prevout?.scriptpubkey_address] = '';
          if (Object.keys(found).length >= 10) {
            return Object.keys(found);
          }
        }
      }
    }
    return Object.keys(found);
  }

  $sendRawTransaction(rawTransaction: string): Promise<string> {
    return this.bitcoindClient.sendRawTransaction(rawTransaction);
  }

  async $testMempoolAccept(rawTransactions: string[], allowhighfees = false): Promise<TestMempoolAcceptResult[]> {
    if (rawTransactions.length) {
      return this.bitcoindClient.testMempoolAccept(rawTransactions, allowhighfees);
    } else {
      return [];
    }
  }

  // BCHN doesn't have this
  $submitPackage(rawTransactions: string[], allowhighfees = false): Promise<SubmitPackageResult> {
    return this.bitcoindClient.submitPackage(rawTransactions, allowhighfees);
  }

  /**
   * Return the spent status of each output in transaction order.
   * @param maxOutputs - Remaining request budget, checked before any output lookup.
   * @throws If the transaction exceeds the budget or any required RPC fails.
   */
  async $getOutspends(txId: string, maxOutputs = Infinity): Promise<IPublicApi.Outspend[]> {
    const tx = (await this.$getRawTransaction(txId, false, false)) as IPublicApi.Transaction;
    const outputCount = tx.vout.length;
    if (outputCount > maxOutputs) {
      throw new Error('Too many outputs requested');
    }
    if (tx.status?.block_height === 0) {
      return Array.from({ length: outputCount }, () => ({ spent: false }));
    }

    const client: Pick<Client, 'getTxOut' | 'batch'> = this.bitcoindClient;
    const outSpends: IPublicApi.Outspend[] = [];
    for (let start = 0; start < outputCount; start += OUTSPENDS_BATCH_SIZE) {
      const length = Math.min(OUTSPENDS_BATCH_SIZE, outputCount - start);
      if (length === 1) {
        const txOut = await client.getTxOut(txId, start);
        outSpends.push({ spent: txOut === null });
        continue;
      }

      const calls = Array.from({ length }, (_, i) => ({ method: 'gettxout', params: [txId, start + i] }));
      // BCHN runs the output lookups serially within the batch.
      const outcomes = await client.batch(calls, { timeoutPerCall: true, signal: shutdown.signal });
      for (const outcome of outcomes) {
        if (!outcome.ok) {
          throw outcome.error;
        }
        outSpends.push({ spent: outcome.result === null });
      }
    }
    return outSpends;
  }

  async $getBatchedOutspends(txId: string[], maxOutputs = Infinity): Promise<IPublicApi.Outspend[][]> {
    const outspends: IPublicApi.Outspend[][] = [];
    let remainingOutputs = maxOutputs;
    for (const tx of txId) {
      const outspend = await this.$getOutspends(tx, remainingOutputs);
      remainingOutputs -= outspend.length;
      outspends.push(outspend);
    }
    return outspends;
  }

  async $getBatchedOutspendsInternal(txId: string[]): Promise<IPublicApi.Outspend[][]> {
    return this.$getBatchedOutspends(txId);
  }

  async $getOutSpendsByOutpoint(outpoints: { txid: string; vout: number }[]): Promise<IPublicApi.Outspend[]> {
    const outspends: IPublicApi.Outspend[] = [];
    for (const outpoint of outpoints) {
      const outspend = await this.$getOutspend(outpoint.txid, outpoint.vout);
      outspends.push(outspend);
    }
    return outspends;
  }

  async $getCoinbaseTx(blockhash: string): Promise<IPublicApi.VerboseTransaction> {
    const txids = await this.$getTxIdsForBlock(blockhash);
    return this.$getRawTransaction(txids[0]) as Promise<IPublicApi.VerboseTransaction>;
  }

  async $getAddressTransactionSummary(address: string): Promise<IPublicApi.AddressTxSummary[]> {
    throw new Error('Method getAddressTransactionSummary not supported by the Bitcoin RPC API.');
  }

  $getEstimatedHashrate(blockHeight: number): Promise<number> {
    // 120 is the default block span in Core
    return this.bitcoindClient.getNetworkHashPs(120, blockHeight);
  }

  protected async $convertTransaction(
    transaction: IBitcoinApi.VerboseTransaction,
    addPrevout: boolean,
    lazyPrevouts = false,
    allowMissingPrevouts = false,
    prevoutResolver?: PrevoutResolver
  ): Promise<IPublicApi.VerboseTransaction> {
    let publicTransaction: IPublicApi.VerboseTransaction = {
      txid: transaction.txid,
      version: transaction.version,
      locktime: transaction.locktime,
      size: transaction.size,
      fee: 0,
      vin: [],
      vout: [],
      status: { confirmed: false },
    };

    publicTransaction.vin = transaction.vin.map((vin): IPublicApi.VerboseVin => ({
      txid: vin.txid || '',
      vout: vin.vout || 0,
      value: vin.value ? Math.round(vin.value * 100000000) : null,
      is_coinbase: !!vin.coinbase,
      prevout: null,
      scriptsig: (vin.scriptSig && vin.scriptSig.hex) || vin.coinbase || '',
      scriptsig_asm: vin.scriptSig
        ? transactionUtils.convertScriptSigAsm(vin.scriptSig.hex)
        : vin.coinbase
          ? transactionUtils.convertScriptSigAsm(vin.coinbase)
          : '',
      inner_redeemscript_asm: vin.scriptSig?.redeemScript ? vin.scriptSig.redeemScript.asm : '',
      scriptsig_byte_code_pattern: vin.scriptSig?.byteCodePattern?.pattern || '',
      scriptsig_byte_code: vin.scriptSig?.byteCodePattern?.data || [],
      scriptpubkey: (vin.scriptPubKey && vin.scriptPubKey.hex) || '',
      scriptpubkey_address: vin.scriptPubKey && vin.scriptPubKey.address ? vin.scriptPubKey.address : '',
      scriptpubkey_asm:
        vin.scriptPubKey?.asm && typeof vin.scriptPubKey.hex === 'string'
          ? transactionUtils.convertScriptSigAsm(vin.scriptPubKey.hex)
          : '', // Decode hex to preserve the API opcode names and explicit push-data markers.
      scriptpubkey_type: vin.scriptPubKey ? this.translateScriptPubKeyType(vin.scriptPubKey.type) : '',
      scriptpubkey_byte_code_pattern: vin.scriptPubKey?.byteCodePattern?.pattern || '',
      scriptpubkey_byte_code: vin.scriptPubKey?.byteCodePattern?.data || [],
      sequence: vin.sequence,
      ...(vin.tokenData?.category !== undefined && { token_category: vin.tokenData.category }),
      ...(vin.tokenData?.amount !== undefined && { token_amount: vin.tokenData.amount }),
      ...(vin.tokenData?.nft?.capability !== undefined && { token_nft_capability: vin.tokenData.nft.capability }),
      ...(vin.tokenData?.nft?.commitment !== undefined && { token_nft_commitment: vin.tokenData.nft.commitment }),
    }));

    publicTransaction.vout = transaction.vout.map((vout) => this.convertOutput(vout));

    if (transaction.confirmations) {
      publicTransaction.status = {
        confirmed: true,
        block_height: blocks.getCurrentBlockHeight() - transaction.confirmations + 1,
        block_hash: transaction.blockhash,
        block_time: transaction.blocktime,
      };
    }

    if (addPrevout) {
      try {
        publicTransaction = await this.$calculateFeeFromInputs(
          publicTransaction,
          transaction.vin,
          lazyPrevouts,
          prevoutResolver
        );
      } catch (e) {
        if (!allowMissingPrevouts) {
          throw e;
        }
      }
    } else if (!transaction.confirmations) {
      publicTransaction = await this.$appendMempoolFeeData(publicTransaction);
    }

    return publicTransaction;
  }

  private convertOutput(
    output: Pick<IBitcoinApi.VerboseVout, 'value' | 'scriptPubKey' | 'tokenData'>
  ): IPublicApi.VerboseVout {
    return {
      value: Math.round(output.value * 100000000),
      scriptpubkey: output.scriptPubKey.hex,
      scriptpubkey_address:
        output.scriptPubKey && output.scriptPubKey.addresses ? output.scriptPubKey.addresses[0] : '',
      scriptpubkey_asm: output.scriptPubKey.asm ? transactionUtils.convertScriptSigAsm(output.scriptPubKey.hex) : '', // Decode hex to preserve the API opcode names and explicit push-data markers.
      scriptpubkey_type: this.translateScriptPubKeyType(output.scriptPubKey.type),
      scriptpubkey_byte_code_pattern: output.scriptPubKey?.byteCodePattern?.pattern || '',
      scriptpubkey_byte_code: [...(output.scriptPubKey?.byteCodePattern?.data || [])],
      ...(output.tokenData?.category !== undefined && { token_category: output.tokenData.category }),
      ...(output.tokenData?.amount !== undefined && { token_amount: output.tokenData.amount }),
      ...(output.tokenData?.nft?.capability !== undefined && { token_nft_capability: output.tokenData.nft.capability }),
      ...(output.tokenData?.nft?.commitment !== undefined && { token_nft_commitment: output.tokenData.nft.commitment }),
    };
  }

  private getInlinePrevout(vin: IBitcoinApi.VerboseVin): IPublicApi.VerboseVout | null {
    const script = vin.scriptPubKey;
    const pattern = script?.byteCodePattern;
    // Check raw metadata before conversion defaults can conceal missing fields.
    if (
      vin.coinbase ||
      typeof vin.value !== 'number' ||
      !Number.isFinite(vin.value) ||
      vin.value < 0 ||
      !script ||
      typeof script.hex !== 'string' ||
      typeof script.asm !== 'string' ||
      typeof script.type !== 'string' ||
      !pattern ||
      typeof pattern.pattern !== 'string' ||
      !Array.isArray(pattern.data) ||
      !pattern.data.every((data) => typeof data === 'string')
    ) {
      return null;
    }
    // Bare multisig vout addresses cannot be recovered from vin's singular address.
    const addressTypes = ['pubkey', 'pubkeyhash', 'scripthash', 'script'];
    const addresslessTypes = ['nonstandard', 'nulldata', 'anchor'];
    if (
      (!addressTypes.includes(script.type) && !addresslessTypes.includes(script.type)) ||
      (addressTypes.includes(script.type) && (typeof script.address !== 'string' || script.address.length === 0)) ||
      (script.address !== undefined && typeof script.address !== 'string')
    ) {
      return null;
    }
    const token = vin.tokenData;
    if (
      token !== undefined &&
      (!token ||
        typeof token.category !== 'string' ||
        typeof token.amount !== 'string' ||
        (token.nft !== undefined &&
          (!token.nft || typeof token.nft.capability !== 'string' || typeof token.nft.commitment !== 'string')))
    ) {
      return null;
    }
    return this.convertOutput({
      value: vin.value,
      scriptPubKey: { ...script, addresses: script.address ? [script.address] : undefined },
      tokenData: token,
    });
  }

  private translateScriptPubKeyType(outputType: string): string {
    const map = {
      pubkey: 'p2pk',
      pubkeyhash: 'p2pkh',
      scripthash: 'p2sh',
      script: 'p2s', // pay-to-script (new since May 2026 upgrade)
      nonstandard: 'nonstandard',
      multisig: 'multisig',
      anchor: 'anchor',
      nulldata: 'op_return',
    };

    if (map[outputType]) {
      return map[outputType];
    } else {
      return 'unknown';
    }
  }

  private async $appendMempoolFeeData(
    transaction: IPublicApi.VerboseTransaction
  ): Promise<IPublicApi.VerboseTransaction> {
    if (transaction.fee) {
      return transaction;
    }
    let mempoolEntry: IBitcoinApi.MempoolEntry;
    if (!mempool.isInSync() && !this.rawMempoolCache) {
      this.rawMempoolCache = await this.$getRawMempoolVerbose();
    }
    if (this.rawMempoolCache && this.rawMempoolCache[transaction.txid]) {
      mempoolEntry = this.rawMempoolCache[transaction.txid];
    } else {
      mempoolEntry = await this.$getMempoolEntry(transaction.txid);
    }
    transaction.fee = Math.round(mempoolEntry.fees.base * 100000000);
    return transaction;
  }

  protected async $addPrevouts(transaction: VerboseTransactionExtended): Promise<VerboseTransactionExtended> {
    let addedPrevouts = false;
    for (const vin of transaction.vin) {
      if (vin.prevout) {
        continue;
      }
      const innerTx = (await this.$getRawTransaction(vin.txid, false, false)) as IPublicApi.VerboseTransaction;
      vin.prevout = innerTx.vout[vin.vout];
      transactionUtils.addInnerScriptsToVin(vin);
      addedPrevouts = true;
    }
    if (addedPrevouts) {
      // re-calculate transaction flags now that we have full prevout data
      transaction.flags = undefined; // clear existing flags to force full classification
      transaction.flags = Common.getTransactionFlags(
        transaction,
        transaction.status?.block_height ?? blocks.getCurrentBlockHeight()
      );
    }
    return transaction;
  }

  protected $returnCoinbaseTransaction(): Promise<IPublicApi.VerboseTransaction> {
    return this.bitcoindClient.getBlockHash(0).then((hash: string) =>
      // This is using the convertTransaction with requires verbosity 2 + patterns
      this.bitcoindClient.getBlock(hash, 2, true).then((block: IBitcoinApi.VerboseBlock) => {
        return this.$convertTransaction(
          Object.assign(block.tx[0], {
            confirmations: blocks.getCurrentBlockHeight() + 1,
            blocktime: block.time,
          }),
          false
        );
      })
    );
  }

  private $getMempoolEntry(txid: string): Promise<IBitcoinApi.MempoolEntry> {
    return this.bitcoindClient.getMempoolEntry(txid);
  }

  private $getRawMempoolVerbose(): Promise<IBitcoinApi.RawMempool> {
    return this.bitcoindClient.getRawMemPool(true);
  }

  private async $calculateFeeFromInputs(
    transaction: IPublicApi.VerboseTransaction,
    rawInputs: IBitcoinApi.VerboseVin[],
    lazyPrevouts: boolean,
    prevoutResolver?: PrevoutResolver
  ): Promise<IPublicApi.VerboseTransaction> {
    if (transaction.vin.length === 0) {
      throw new Error('Transaction ' + transaction.txid + ' has no inputs');
    }
    if (transaction.vin[0].is_coinbase) {
      transaction.fee = 0;
      return transaction;
    }
    let totalIn = 0;

    for (let i = 0; i < transaction.vin.length; i++) {
      if (lazyPrevouts && i > 12) {
        transaction.vin[i].lazy = true;
        continue;
      }
      const vin = transaction.vin[i];
      const prevout =
        this.getInlinePrevout(rawInputs[i]) ??
        (prevoutResolver
          ? await prevoutResolver(vin.txid, vin.vout)
          : ((await this.$getRawTransaction(vin.txid, false, false)) as IPublicApi.VerboseTransaction).vout[vin.vout]);
      vin.prevout = prevout;
      transactionUtils.addInnerScriptsToVin(vin);
      totalIn += prevout.value;
    }
    if (lazyPrevouts && transaction.vin.length > 12) {
      transaction.fee = -1;
    } else {
      const totalOut = transaction.vout.reduce((p, output) => p + output.value, 0);
      transaction.fee = parseFloat((totalIn - totalOut).toFixed(8));
    }
    return transaction;
  }

  public startHealthChecks(): void {}

  public getHealthStatus() {
    return [];
  }
}

export default BitcoinApi;
