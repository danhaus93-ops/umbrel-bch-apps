import shutdown from '../../utils/shutdown';
import poolStatisticsCache, { PoolStatisticsResult } from './pool-statistics-cache';
import { BlockPrice, PoolInfo, PoolStats, RewardStats } from '../../mempool.interfaces';
import BlocksRepository from '../../repositories/BlocksRepository';
import PoolsRepository from '../../repositories/PoolsRepository';
import HashratesRepository from '../../repositories/HashratesRepository';
import bitcoinClient from '../bitcoin/bitcoin-client';
import logger from '../../logger';
import { Common } from '../common';
import loadingIndicators from '../loading-indicators';
import DifficultyAdjustmentsRepository from '../../repositories/DifficultyAdjustmentsRepository';
import config from '../../config';
import BlocksAuditsRepository from '../../repositories/BlocksAuditsRepository';
import PricesRepository from '../../repositories/PricesRepository';
import bitcoinApi from '../bitcoin/bitcoin-api-factory';
import { IPublicApi } from '../bitcoin/public-api.interface';
import database from '../../database';
import blocks from '../blocks';
import valkeyCache from '../valkey-cache';
import { getAsertAnchorHeight } from '../difficulty-adjustment';
import type { IBitcoinApi } from '../bitcoin/bitcoin-api.interface';

interface DifficultyBlock {
  timestamp: number;
  height: number;
  bits: number;
  difficulty: number;
}

class Mining {
  private blocksPriceIndexingRunning = false;
  public lastHashrateIndexingDate: number | null = null;
  public lastWeeklyHashrateIndexingDate: number | null = null;

  public reindexHashrateRequested = false;
  public reindexDifficultyAdjustmentRequested = false;

  private genesisData: {
    timestamp: number;
    bits: number;
    difficulty: number;
  } | null = null;

  // Simple convertion of interval string to seconds for Valkey cache TTL.
  private getCacheTTL(interval: string | null): number {
    switch (interval) {
      case '6m':
        return 3600; // 1 hour
      case '1y':
        return 7200; // 2 hours
      case '2y':
        return 14400; // 4 hours
      case '3y':
        return 21600; // 6 hours
      case '4y':
        return 28800; // 8 hours
      case 'all':
      case null:
        return 86400; // 24 hours for 'all' and null intervals
      default:
        return 3600; // Default to 1 hour for any other intervals (e.g. '24h', '1w', etc.)
    }
  }

  /**
   * Should we cache the result for this interval in Valkey? We cache only longer intervals that are not expected to change often and that are more expensive to compute.
   * @param interval interval string (e.g. '6m', '1y', 'all', etc.). All is the same as null in the end.
   * @returns true if the result should be cached (and valkey is enabled), false otherwise
   */
  private shouldCache(interval: string | null): boolean {
    const cacheableIntervals = ['6m', '1y', '2y', '3y', '4y', 'all', null];
    return cacheableIntervals.includes(interval) && config.VALKEY.ENABLED;
  }

  /**
   * Get historical blocks health
   */
  public async $getBlocksHealthHistory(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-blocks-health-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical blocks health from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksAuditsRepository.$getBlocksHealthHistory(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical blocks health in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  /**
   * Get historical block total fee
   */
  public async $getHistoricalBlockFees(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-block-fees-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical block fees from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksRepository.$getHistoricalBlockFees(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical block fees in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  /**
   * Get timespan block total fees
   */
  public async $getBlockFeesTimespan(from: number, to: number): Promise<number> {
    return await BlocksRepository.$getHistoricalBlockFees(this.getTimeRangeFromTimespan(from, to), null, { from, to });
  }

  /**
   * Get historical block rewards
   */
  public async $getHistoricalBlockRewards(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-block-rewards-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical block rewards from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksRepository.$getHistoricalBlockRewards(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical block rewards in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  /**
   * Get historical block fee rates percentiles
   */
  public async $getHistoricalBlockFeeRates(interval: string | null = null, precise = false): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-block-fee-rates-${interval || 'all'}${precise ? '-precise' : ''}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical block fee rates from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksRepository.$getHistoricalBlockFeeRates(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval),
      precise
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical block fee rates in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  /**
   * Get historical block sizes
   */
  public async $getHistoricalBlockSizes(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-block-sizes-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical block sizes from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksRepository.$getHistoricalBlockSizes(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical block sizes in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  public async $getHistoricalBlockTimeDiffs(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-block-time-diffs-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical block time diffs from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksRepository.$getHistoricalBlockTimeDiffs(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical block time diffs in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  public async $getHistoricalBlockTxCounts(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-block-tx-counts-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical block tx counts from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksRepository.$getHistoricalBlockTxCounts(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical block tx counts in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  public async $getHistoricalBlockVolume(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-block-volume-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(
          `Failed to retrieve historical block volume from Valkey cache: ${e instanceof Error ? e.message : e}`
        );
      }
    }

    const data = await BlocksRepository.$getHistoricalBlockVolume(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical block volume in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  public async $getHistoricalUtxoSize(interval: string | null = null): Promise<any> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:historical-utxo-size-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(`Failed to retrieve historical UTXO size from Valkey cache: ${e instanceof Error ? e.message : e}`);
      }
    }

    const data = await BlocksRepository.$getHistoricalUtxoSize(
      this.getTimeRange(interval),
      Common.getSqlInterval(interval)
    );

    if (shouldCache) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(data), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache historical UTXO size in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return data;
  }

  /**
   * Generate high level overview of the pool ranks and general stats
   */
  public async $getPoolsStats(interval: string | null): Promise<PoolStatisticsResult> {
    if (interval && ['24h', '3d', '1w', '1m'].includes(interval)) {
      return poolStatisticsCache.getOverview(interval, () => this.computePoolsStats(interval));
    }
    return this.computePoolsStats(interval);
  }

  private async computePoolsStats(interval: string | null): Promise<PoolStatisticsResult> {
    const shouldCache = this.shouldCache(interval);
    const cacheKey = `mining:pools-stats-${interval || 'all'}`;

    if (shouldCache) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return { value: JSON.parse(cachedData), cacheable: true };
        }
      } catch (e) {
        logger.warn(`Failed to retrieve pools stats from Valkey cache: ${e instanceof Error ? e.message : e}`);
      }
    }

    const poolsStatistics = {};

    const poolsInfo: PoolInfo[] = await PoolsRepository.$getPoolsInfo(interval);
    const emptyBlocks: any[] = await BlocksRepository.$countEmptyBlocks(null, interval);

    const poolsStats: PoolStats[] = [];
    let rank = 1;

    poolsInfo.forEach((poolInfo: PoolInfo) => {
      const emptyBlocksCount = emptyBlocks.filter((emptyCount) => emptyCount.poolId === poolInfo.poolId);
      const poolStat: PoolStats = {
        poolId: poolInfo.poolId, // mysql row id
        name: poolInfo.name,
        link: poolInfo.link,
        blockCount: poolInfo.blockCount,
        rank: rank++,
        emptyBlocks: emptyBlocksCount.length > 0 ? emptyBlocksCount[0]['count'] : 0,
        slug: poolInfo.slug,
        avgMatchRate: poolInfo.avgMatchRate !== null ? Math.round(100 * poolInfo.avgMatchRate) / 100 : null,
        avgFeeDelta: poolInfo.avgFeeDelta,
        poolUniqueId: poolInfo.poolUniqueId,
      };
      poolsStats.push(poolStat);
    });

    poolsStatistics['pools'] = poolsStats;

    const blockCount: number = await BlocksRepository.$blockCount(null, interval);
    poolsStatistics['blockCount'] = blockCount;

    const totalBlock24h: number = await BlocksRepository.$blockCount(null, '24h');
    const totalBlock3d: number = await BlocksRepository.$blockCount(null, '3d');
    const totalBlock1w: number = await BlocksRepository.$blockCount(null, '1w');

    let cacheable = true;
    try {
      poolsStatistics['lastEstimatedHashrate'] = await bitcoinClient.getNetworkHashPs(totalBlock24h);
      poolsStatistics['lastEstimatedHashrate3d'] = await bitcoinClient.getNetworkHashPs(totalBlock3d);
      poolsStatistics['lastEstimatedHashrate1w'] = await bitcoinClient.getNetworkHashPs(totalBlock1w);
    } catch (e) {
      cacheable = false;
      poolsStatistics['lastEstimatedHashrate'] = 0;
      logger.debug('Bitcoin Cash Node is not available, using zeroed value for current hashrate', logger.tags.mining);
    }

    if (shouldCache && cacheable) {
      try {
        await valkeyCache.$setCache(cacheKey, JSON.stringify(poolsStatistics), this.getCacheTTL(interval));
      } catch (e) {
        logger.warn(`Failed to cache pools stats in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return { value: poolsStatistics, cacheable };
  }

  /**
   * Get all mining pool stats for a pool
   */
  public async $getPoolStat(slug: string): Promise<PoolStatisticsResult> {
    const pool = await PoolsRepository.$getPool(slug);
    if (!pool) {
      throw new Error('This mining pool does not exist');
    }

    return poolStatisticsCache.get(pool.id, async () => {
      const poolCounts = await BlocksRepository.$poolStatisticsCounts(pool.id);
      const networkCounts = await BlocksRepository.$networkStatisticsCounts();
      const blockCount = Number(poolCounts.allCount);
      const totalBlock = await BlocksRepository.$blockCount(null, null);
      const blockCount24h = Number(poolCounts.dayCount);
      const totalBlock24h = Number(networkCounts.dayCount);
      const blockCount1w = Number(poolCounts.weekCount);
      const totalBlock1w = Number(networkCounts.weekCount);
      const avgHealth = await BlocksRepository.$getAvgBlockHealthPerPoolId(pool.id);
      const totalReward = poolCounts.totalReward || 0;

      let currentEstimatedHashrate = 0;
      let cacheable = true;
      try {
        currentEstimatedHashrate = await bitcoinClient.getNetworkHashPs(totalBlock24h);
      } catch (e) {
        cacheable = false;
        logger.debug('Bitcoin Cash Node is not available, using zeroed value for current hashrate', logger.tags.mining);
      }

      const value = {
        pool: pool,
        blockCount: {
          all: blockCount,
          '24h': blockCount24h,
          '1w': blockCount1w,
        },
        blockShare: {
          all: blockCount / totalBlock,
          '24h': blockCount24h / totalBlock24h,
          '1w': blockCount1w / totalBlock1w,
        },
        estimatedHashrate: currentEstimatedHashrate * (blockCount24h / totalBlock24h),
        reportedHashrate: null,
        avgBlockHealth: avgHealth,
        totalReward: totalReward,
      };
      return { value, cacheable };
    });
  }

  /**
   * Get miner reward stats
   */
  public async $getRewardStats(blockCount: number): Promise<RewardStats> {
    return await BlocksRepository.$getBlockStats(blockCount);
  }

  /**
   * Generate weekly mining pool hashrate history
   */
  public async $generatePoolHashrateHistory(boundary?: DifficultyBlock | null): Promise<void> {
    const now = new Date();

    // Run only if:
    // * this.lastWeeklyHashrateIndexingDate is set to null (node backend restart, reorg, or re-indexing was requested after mining pools update)
    // * we started a new week (around Monday midnight)
    const runIndexing =
      this.lastWeeklyHashrateIndexingDate === null ||
      (now.getUTCDay() === 1 && this.lastWeeklyHashrateIndexingDate !== now.getUTCDate());
    if (!runIndexing) {
      logger.debug(`Pool hashrate history indexing is up to date, nothing to do`, logger.tags.mining);
      return;
    }

    try {
      if (boundary === null) return;
      const oldestConsecutiveBlockTimestamp =
        1000 * (boundary === undefined ? await BlocksRepository.$getOldestConsecutiveBlock() : boundary)!.timestamp;

      const genesisData = await this.getGenesisData();
      const genesisTimestamp = genesisData.timestamp * 1000;

      const indexedTimestamp = await HashratesRepository.$getWeeklyHashrateTimestamps();
      const hashrates: any[] = [];

      const lastMonday = new Date(now.setDate(now.getDate() - ((now.getDay() + 6) % 7)));
      const lastMondayMidnight = this.getDateMidnight(lastMonday);
      let toTimestamp = lastMondayMidnight.getTime();

      const totalWeekIndexed = (await BlocksRepository.$blockCount(null, null)) / 1008;
      let indexedThisRun = 0;
      let totalIndexed = 0;
      let newlyIndexed = 0;
      const startedAt = new Date().getTime() / 1000;
      let timer = new Date().getTime() / 1000;

      logger.debug(`Indexing weekly mining pool hashrate`, logger.tags.mining);
      loadingIndicators.setProgress('weekly-hashrate-indexing', 0);

      while (toTimestamp > genesisTimestamp && toTimestamp > oldestConsecutiveBlockTimestamp) {
        if (shutdown.stopping) return;
        const fromTimestamp = toTimestamp - 604800000;

        // Skip already indexed weeks
        if (indexedTimestamp.includes(toTimestamp / 1000)) {
          toTimestamp -= 604800000;
          ++totalIndexed;
          continue;
        }

        const blockStats: any = await BlocksRepository.$blockCountBetweenTimestamp(
          null,
          fromTimestamp / 1000,
          toTimestamp / 1000
        );

        if (blockStats.blockCount <= 0) {
          logger.debug(
            `No block found between ${fromTimestamp / 1000} and ${
              toTimestamp / 1000
            }, skipping hashrate indexing for this period`,
            logger.tags.mining
          );
        } else {
          const lastBlockHashrate = await bitcoinClient.getNetworkHashPs(
            blockStats.blockCount,
            blockStats.lastBlockHeight
          );

          let pools = await PoolsRepository.$getPoolsInfoBetween(fromTimestamp / 1000, toTimestamp / 1000);
          const totalBlocks = pools.reduce((acc, pool) => acc + pool.blockCount, 0);
          if (totalBlocks > 0) {
            pools = pools.map((pool: any) => {
              pool.hashrate = (pool.blockCount / totalBlocks) * lastBlockHashrate;
              pool.share = pool.blockCount / totalBlocks;
              return pool;
            });

            for (const pool of pools) {
              hashrates.push({
                hashrateTimestamp: toTimestamp / 1000,
                avgHashrate: pool['hashrate'],
                poolId: pool.poolId,
                share: pool['share'],
                type: 'weekly',
              });
            }

            newlyIndexed += hashrates.length / Math.max(1, pools.length);
            await HashratesRepository.$saveHashrates(hashrates);
            hashrates.length = 0;
          }
        }

        const elapsedSeconds = Math.max(1, Math.round(new Date().getTime() / 1000 - timer));
        if (elapsedSeconds > 1) {
          const runningFor = Math.max(1, Math.round(new Date().getTime() / 1000 - startedAt));
          const weeksPerSeconds = Math.max(1, Math.round(indexedThisRun / elapsedSeconds));
          const progress = Math.round((totalIndexed / totalWeekIndexed) * 10000) / 100;
          const formattedDate = new Date(fromTimestamp).toUTCString();
          logger.debug(
            `Getting weekly pool hashrate for ${formattedDate} | ~${weeksPerSeconds.toFixed(
              2
            )} weeks/sec | total: ~${totalIndexed}/${Math.round(
              totalWeekIndexed
            )} (${progress}%) | elapsed: ${runningFor} seconds`,
            logger.tags.mining
          );
          timer = new Date().getTime() / 1000;
          indexedThisRun = 0;
          loadingIndicators.setProgress('weekly-hashrate-indexing', progress, false);
        }

        toTimestamp -= 604800000;
        ++indexedThisRun;
        ++totalIndexed;
      }
      this.lastWeeklyHashrateIndexingDate = new Date().getUTCDate();
      if (newlyIndexed > 0) {
        logger.info(
          `Weekly mining pools hashrates indexing completed: indexed ${newlyIndexed} weeks`,
          logger.tags.mining
        );
      } else {
        logger.debug(
          `Weekly mining pools hashrates indexing completed: indexed ${newlyIndexed} weeks`,
          logger.tags.mining
        );
      }
      loadingIndicators.setProgress('weekly-hashrate-indexing', 100);
    } catch (e) {
      loadingIndicators.setProgress('weekly-hashrate-indexing', 100);
      logger.err(
        `Weekly mining pools hashrates indexing failed. Trying again in 10 seconds. Reason: ${
          e instanceof Error ? e.message : e
        }`,
        logger.tags.mining
      );
      throw e;
    }
  }

  /**
   * Generate daily hashrate data
   */
  public async $generateNetworkHashrateHistory(boundary?: DifficultyBlock | null): Promise<void> {
    // If a re-index was requested, truncate first
    if (this.reindexHashrateRequested === true) {
      logger.notice(`hashrates will now be re-indexed`);
      await database.query(`TRUNCATE hashrates`);
      this.lastHashrateIndexingDate = 0;
      this.lastWeeklyHashrateIndexingDate = null;
      this.reindexHashrateRequested = false;
    }

    // We only run this once a day around midnight
    const today = new Date().getUTCDate();
    if (today === this.lastHashrateIndexingDate) {
      logger.debug(`Network hashrate history indexing is up to date, nothing to do`, logger.tags.mining);
      return;
    }

    if (boundary === null) return;
    const oldestConsecutiveBlockTimestamp =
      1000 * (boundary === undefined ? await BlocksRepository.$getOldestConsecutiveBlock() : boundary)!.timestamp;

    try {
      const genesisData = await this.getGenesisData();
      const genesisTimestamp = genesisData.timestamp * 1000;
      const indexedTimestamp = (await HashratesRepository.$getRawNetworkDailyHashrate(null)).map(
        (hashrate) => hashrate.timestamp
      );
      const lastMidnight = this.getDateMidnight(new Date());
      let toTimestamp = Math.round(lastMidnight.getTime());
      const hashrates: any[] = [];

      // The loop indexes every eligible day, including empty days and already indexed buckets.
      const totalDayIndexed = Math.max(
        0,
        Math.ceil((toTimestamp - Math.max(genesisTimestamp, oldestConsecutiveBlockTimestamp)) / 86400000)
      );
      let indexedThisRun = 0;
      let totalIndexed = 0;
      let newlyIndexed = 0;
      const startedAt = new Date().getTime() / 1000;
      let timer = new Date().getTime() / 1000;

      logger.debug(`Indexing daily network hashrate`, logger.tags.mining);
      loadingIndicators.setProgress('daily-hashrate-indexing', 0);

      while (toTimestamp > genesisTimestamp && toTimestamp > oldestConsecutiveBlockTimestamp) {
        if (shutdown.stopping) return;
        const fromTimestamp = toTimestamp - 86400000;

        // Skip already indexed days
        if (indexedTimestamp.includes(toTimestamp / 1000)) {
          toTimestamp -= 86400000;
          ++totalIndexed;
          continue;
        }

        const blockStats: any = await BlocksRepository.$blockCountBetweenTimestamp(
          null,
          fromTimestamp / 1000,
          toTimestamp / 1000
        );
        const lastBlockHashrate =
          blockStats.blockCount === 0
            ? 0
            : await bitcoinClient.getNetworkHashPs(blockStats.blockCount, blockStats.lastBlockHeight);

        hashrates.push({
          hashrateTimestamp: toTimestamp / 1000,
          avgHashrate: lastBlockHashrate,
          poolId: 0,
          share: 1,
          type: 'daily',
        });

        if (hashrates.length > 10) {
          newlyIndexed += hashrates.length;
          await HashratesRepository.$saveHashrates(hashrates);
          hashrates.length = 0;
        }

        const elapsedSeconds = Math.max(1, Math.round(new Date().getTime() / 1000 - timer));
        if (elapsedSeconds > 1) {
          const runningFor = Math.max(1, Math.round(new Date().getTime() / 1000 - startedAt));
          const daysPerSeconds = Math.max(1, Math.round(indexedThisRun / elapsedSeconds));
          const progress = Math.round((totalIndexed / totalDayIndexed) * 10000) / 100;
          const formattedDate = new Date(fromTimestamp).toUTCString();
          logger.debug(
            `Getting network daily hashrate for ${formattedDate} | ~${daysPerSeconds.toFixed(
              2
            )} days/sec | total: ~${totalIndexed}/${Math.round(
              totalDayIndexed
            )} (${progress}%) | elapsed: ${runningFor} seconds`,
            logger.tags.mining
          );
          timer = new Date().getTime() / 1000;
          indexedThisRun = 0;
          loadingIndicators.setProgress('daily-hashrate-indexing', progress);
        }

        toTimestamp -= 86400000;
        ++indexedThisRun;
        ++totalIndexed;
      }

      // Add genesis block manually
      if (config.EXPLORER.INDEXING_BLOCKS_AMOUNT === -1 && !indexedTimestamp.includes(genesisTimestamp / 1000)) {
        hashrates.push({
          hashrateTimestamp: genesisTimestamp / 1000,
          avgHashrate: await bitcoinClient.getNetworkHashPs(1, 1),
          poolId: 0,
          share: 1,
          type: 'daily',
        });
      }

      newlyIndexed += hashrates.length;
      await HashratesRepository.$saveHashrates(hashrates);

      this.lastHashrateIndexingDate = new Date().getUTCDate();
      if (newlyIndexed > 0) {
        logger.info(`Daily network hashrate indexing completed: indexed ${newlyIndexed} days`, logger.tags.mining);
      } else {
        logger.debug(`Daily network hashrate indexing completed: indexed ${newlyIndexed} days`, logger.tags.mining);
      }
      loadingIndicators.setProgress('daily-hashrate-indexing', 100);
    } catch (e) {
      loadingIndicators.setProgress('daily-hashrate-indexing', 100);
      logger.err(
        `Daily network hashrate indexing failed. Trying again later. Reason: ${e instanceof Error ? e.message : e}`,
        logger.tags.mining
      );
      throw e;
    }
  }

  /**
   * Force re-index daily and weekly hashrate data from genesis block to today.
   * Note: This might take some time to complete or might do quite some backend calls and DB inserts.
   */
  public async $generateAllHashrateHistoryAlways(): Promise<void> {
    logger.notice(`hashrates will now be re-indexed`);
    // Start with truncating the full hashrates table
    await database.query(`TRUNCATE hashrates`);

    logger.info('Starting forced hashrate reindex (daily + weekly) from genesis block to today', logger.tags.mining);

    try {
      // Calculate time range: from genesis block to now
      const now = new Date();
      const genesisData = await this.getGenesisData();
      const genesisTimestamp = genesisData.timestamp * 1000; // Convert to milliseconds
      const toTimestamp = now.getTime();

      logger.info(
        `Reindexing hashrates from ${new Date(genesisTimestamp).toUTCString()} (genesis) to ${now.toUTCString()}`,
        logger.tags.mining
      );

      // === DAILY HASHRATE REINDEXING ===
      logger.info('Starting daily hashrate reindexing', logger.tags.mining);
      loadingIndicators.setProgress('daily-hashrate-indexing', 0);

      const dailyHashrates: any[] = [];
      let dailyNewlyIndexed = 0;
      let dailyTotalProcessed = 0;
      const dailyStartedAt = new Date().getTime() / 1000;
      let dailyTimer = new Date().getTime() / 1000;
      let dailyIndexedThisRun = 0;

      // Calculate total days to process for progress tracking
      const totalDays = Math.ceil((toTimestamp - genesisTimestamp) / 86400000);

      // Process daily hashrates from today back to genesis (but skip genesis itself)
      let currentDayTo = toTimestamp;
      while (currentDayTo > genesisTimestamp) {
        if (shutdown.stopping) return;
        const currentDayFrom = currentDayTo - 86400000;
        dailyTotalProcessed++;

        // Get block stats for this day
        const blockStats: any = await BlocksRepository.$blockCountBetweenTimestamp(
          null,
          currentDayFrom / 1000,
          currentDayTo / 1000
        );

        const lastBlockHashrate =
          blockStats.blockCount === 0
            ? 0
            : await bitcoinClient.getNetworkHashPs(blockStats.blockCount, blockStats.lastBlockHeight);

        dailyHashrates.push({
          hashrateTimestamp: currentDayTo / 1000,
          avgHashrate: lastBlockHashrate,
          poolId: 0,
          share: 1,
          type: 'daily',
        });

        dailyIndexedThisRun++;

        // Save in batches
        if (dailyHashrates.length > 10) {
          await HashratesRepository.$saveHashrates(dailyHashrates);
          dailyNewlyIndexed += dailyHashrates.length;
          dailyHashrates.length = 0;
        }

        // Progress logging
        const elapsedSeconds = Math.max(1, Math.round(new Date().getTime() / 1000 - dailyTimer));
        if (elapsedSeconds > 1) {
          const progress = Math.round((dailyTotalProcessed / totalDays) * 100);
          logger.debug(
            `Daily reindex: ${progress}% (${dailyTotalProcessed}/${totalDays} days) | ${dailyIndexedThisRun} new this batch`,
            logger.tags.mining
          );
          dailyTimer = new Date().getTime() / 1000;
          dailyIndexedThisRun = 0;
          loadingIndicators.setProgress('daily-hashrate-indexing', progress);
        }

        currentDayTo -= 86400000;
      }

      // Add genesis block manually
      if (config.EXPLORER.INDEXING_BLOCKS_AMOUNT === -1) {
        dailyHashrates.push({
          hashrateTimestamp: genesisTimestamp / 1000,
          avgHashrate: await bitcoinClient.getNetworkHashPs(1, 1),
          poolId: 0,
          share: 1,
          type: 'daily',
        });
        dailyIndexedThisRun++;
        logger.debug('Added genesis block daily hashrate entry', logger.tags.mining);
      }

      // Save remaining daily hashrates
      if (dailyHashrates.length > 0) {
        await HashratesRepository.$saveHashrates(dailyHashrates);
        dailyNewlyIndexed += dailyHashrates.length;
      }

      logger.info(`Daily hashrate reindexing completed: indexed ${dailyNewlyIndexed} new days`, logger.tags.mining);
      loadingIndicators.setProgress('daily-hashrate-indexing', 100);

      // === WEEKLY HASHRATE REINDEXING ===
      logger.info('Starting weekly hashrate reindexing', logger.tags.mining);
      loadingIndicators.setProgress('weekly-hashrate-indexing', 0);

      const weeklyHashrates: any[] = [];
      let weeklyNewlyIndexed = 0;
      let weeklyTotalProcessed = 0;
      let weeklyTimer = new Date().getTime() / 1000;
      let weeklyIndexedThisRun = 0;

      // Calculate total weeks to process
      const totalWeeks = Math.ceil(totalDays / 7);

      // Process weekly hashrates from today back to genesis (but skip genesis itself)
      let currentWeekTo = toTimestamp;
      while (currentWeekTo > genesisTimestamp) {
        if (shutdown.stopping) return;
        const currentWeekFrom = currentWeekTo - 604800000; // 7 days
        weeklyTotalProcessed++;

        // Get block stats for this week
        const blockStats: any = await BlocksRepository.$blockCountBetweenTimestamp(
          null,
          currentWeekFrom / 1000,
          currentWeekTo / 1000
        );

        if (blockStats.blockCount > 0) {
          const lastBlockHashrate = await bitcoinClient.getNetworkHashPs(
            blockStats.blockCount,
            blockStats.lastBlockHeight
          );

          // Get pool distribution for this week
          let pools = await PoolsRepository.$getPoolsInfoBetween(currentWeekFrom / 1000, currentWeekTo / 1000);
          const totalBlocks = pools.reduce((acc, pool) => acc + pool.blockCount, 0);

          if (totalBlocks > 0) {
            pools = pools.map((pool: any) => {
              pool.hashrate = (pool.blockCount / totalBlocks) * lastBlockHashrate;
              pool.share = pool.blockCount / totalBlocks;
              return pool;
            });

            for (const pool of pools) {
              weeklyHashrates.push({
                hashrateTimestamp: currentWeekTo / 1000,
                avgHashrate: pool['hashrate'],
                poolId: pool.poolId,
                share: pool['share'],
                type: 'weekly',
              });
            }

            weeklyIndexedThisRun++;
          }
        }

        // Save in batches
        if (weeklyHashrates.length > 10) {
          await HashratesRepository.$saveHashrates(weeklyHashrates);
          weeklyNewlyIndexed += weeklyHashrates.length;
          weeklyHashrates.length = 0;
        }

        // Progress logging
        const elapsedSeconds = Math.max(1, Math.round(new Date().getTime() / 1000 - weeklyTimer));
        if (elapsedSeconds > 1) {
          const progress = Math.round((weeklyTotalProcessed / totalWeeks) * 100);
          logger.debug(
            `Weekly reindex: ${progress}% (${weeklyTotalProcessed}/${totalWeeks} weeks) | ${weeklyIndexedThisRun} new this batch`,
            logger.tags.mining
          );
          weeklyTimer = new Date().getTime() / 1000;
          weeklyIndexedThisRun = 0;
          loadingIndicators.setProgress('weekly-hashrate-indexing', progress);
        }

        currentWeekTo -= 604800000;
      }

      // Save remaining weekly hashrates
      if (weeklyHashrates.length > 0) {
        await HashratesRepository.$saveHashrates(weeklyHashrates);
        weeklyNewlyIndexed += weeklyHashrates.length;
      }

      logger.info(
        `Weekly hashrate reindexing completed: indexed ${weeklyNewlyIndexed} new entries`,
        logger.tags.mining
      );
      loadingIndicators.setProgress('weekly-hashrate-indexing', 100);

      // Mark indexing as done for today so scheduled jobs don't redundantly re-run
      this.lastHashrateIndexingDate = new Date().getUTCDate();
      this.lastWeeklyHashrateIndexingDate = new Date().getUTCDate();

      // Summary
      const totalTime = Math.round(new Date().getTime() / 1000 - dailyStartedAt);
      logger.info(
        `Forced hashrate reindexing completed in ${totalTime}s. Daily: ${dailyNewlyIndexed} new, Weekly: ${weeklyNewlyIndexed} new`,
        logger.tags.mining
      );
    } catch (e) {
      logger.err(
        `Forced hashrate reindexing failed. Reason: ${e instanceof Error ? e.message : e}`,
        logger.tags.mining
      );
      throw e;
    }
  }

  /**
   * Index difficulty adjustments
   */
  public async $indexDifficultyAdjustments(): Promise<DifficultyBlock | null> {
    // If a re-index was requested, truncate first
    if (this.reindexDifficultyAdjustmentRequested === true) {
      logger.notice(`difficulty_adjustments will now be re-indexed`);
      await database.query(`TRUNCATE difficulty_adjustments`);
      this.reindexDifficultyAdjustmentRequested = false;
    }

    const indexedHeightsArray = await DifficultyAdjustmentsRepository.$getAdjustmentsHeights();
    const indexedHeights = {};
    for (const height of indexedHeightsArray) {
      indexedHeights[height] = true;
    }

    // gets {time, height, difficulty, bits} of blocks in ascending order of height
    const blocks = await BlocksRepository.$getBlocksDifficulty();
    const genesisData = await this.getGenesisData();
    let currentDifficulty = genesisData.difficulty;
    let currentBits = genesisData.bits;
    let totalIndexed = 0;

    if (config.EXPLORER.INDEXING_BLOCKS_AMOUNT === -1 && indexedHeights[0] !== true) {
      await DifficultyAdjustmentsRepository.$saveAdjustments({
        time: genesisData.timestamp,
        height: 0,
        difficulty: currentDifficulty,
        adjustment: 0.0,
      });
    }

    if (!blocks?.length) {
      // no blocks in database yet
      return null;
    }

    const oldestConsecutiveBlock = this.getOldestConsecutiveBlock(blocks);

    currentBits = oldestConsecutiveBlock.bits;
    currentDifficulty = oldestConsecutiveBlock.difficulty;

    let totalBlockChecked = 0;
    let timer = new Date().getTime() / 1000;

    for (const block of blocks) {
      if (shutdown.stopping) return null;
      // skip until the first block after the oldest consecutive block
      if (block.height <= oldestConsecutiveBlock.height) {
        continue;
      }

      // difficulty has changed between two consecutive blocks!
      if (block.bits !== currentBits) {
        // skip if already indexed
        if (indexedHeights[block.height] !== true) {
          let adjustment = block.difficulty / currentDifficulty;
          adjustment = Math.round(adjustment * 1000000) / 1000000; // Remove float point noise

          await DifficultyAdjustmentsRepository.$saveAdjustments({
            time: block.time,
            height: block.height,
            difficulty: block.difficulty,
            adjustment: adjustment,
          });

          totalIndexed++;
        }
        // update the current difficulty
        currentDifficulty = block.difficulty;
        currentBits = block.bits;
      }

      totalBlockChecked++;
      const elapsedSeconds = Math.max(1, Math.round(new Date().getTime() / 1000 - timer));
      if (elapsedSeconds > 5) {
        const progress = Math.round((totalBlockChecked / blocks.length) * 100);
        logger.debug(
          `Indexing difficulty adjustment at block #${block.height} | Progress: ${progress}%`,
          logger.tags.mining
        );
        timer = new Date().getTime() / 1000;
      }
    }

    if (totalIndexed > 0) {
      logger.info(`Indexed ${totalIndexed} difficulty adjustments`, logger.tags.mining);
    } else {
      logger.debug(`Indexed ${totalIndexed} difficulty adjustments`, logger.tags.mining);
    }
    // Difficulty rows use `time`; history generators share the boundary's `timestamp` contract.
    return {
      timestamp: oldestConsecutiveBlock.time,
      height: oldestConsecutiveBlock.height,
      difficulty: oldestConsecutiveBlock.difficulty,
      bits: oldestConsecutiveBlock.bits,
    };
  }

  /**
   * Create a link between blocks and the latest price at when they were mined
   */
  public async $indexBlockPrices(heights?: number[]): Promise<number[]> {
    if (shutdown.stopping || this.blocksPriceIndexingRunning === true) {
      return [];
    }
    this.blocksPriceIndexingRunning = true;

    const saved: number[] = [];
    let totalInserted = 0;
    try {
      const blocksWithoutPrices: any[] = await BlocksRepository.$getBlocksWithoutPrice(heights);
      // An already reconciled chain needs no price-history transfer at all.
      const prices = blocksWithoutPrices.length ? await PricesRepository.$getPricesTimesAndId() : [];

      const blocksPrices: BlockPrice[] = [];

      for (const block of blocksWithoutPrices) {
        if (shutdown.stopping) break;
        // Quick optimisation, out mtgox feed only goes back to 2010-07-19 02:00:00, so skip the first 68951 blocks
        if (config.EXPLORER.NETWORK === 'mainnet' && block.height < 68951) {
          blocksPrices.push({
            height: block.height,
            priceId: prices[0].id,
          });
          continue;
        }
        // Prices are ordered by time. Find the first strictly later price without
        // rescanning the full history for every block. Block timestamps need not
        // increase with height, so each lookup searches independently.
        let low = 0;
        let high = prices.length;
        while (low < high) {
          const middle = low + Math.floor((high - low) / 2);
          if (block.timestamp < prices[middle].time) {
            high = middle;
          } else {
            low = middle + 1;
          }
        }
        if (low < prices.length) {
          blocksPrices.push({ height: block.height, priceId: prices[low].id });
        }

        if (blocksPrices.length >= 100000) {
          let logStr = `Linking ${blocksPrices.length} blocks to their closest price`;
          if (blocksWithoutPrices.length > 200000) {
            logStr += ` | Progress ${Math.round(((totalInserted + blocksPrices.length) / blocksWithoutPrices.length) * 100)}%`;
          }
          logger.debug(logStr, logger.tags.mining);
          if (!(await BlocksRepository.$saveBlockPrices(blocksPrices))) {
            throw new Error('Failed to save block prices; retaining pending retries');
          }
          totalInserted += blocksPrices.length;
          saved.push(...blocksPrices.map((block) => block.height));
          blocksPrices.length = 0;
        }
      }

      if (blocksPrices.length > 0) {
        let logStr = `Linking ${blocksPrices.length} blocks to their closest price`;
        if (blocksWithoutPrices.length > 200000) {
          logStr += ` | Progress ${Math.round(((totalInserted + blocksPrices.length) / blocksWithoutPrices.length) * 100)}%`;
        }
        logger.debug(logStr, logger.tags.mining);
        if (!(await BlocksRepository.$saveBlockPrices(blocksPrices))) {
          throw new Error('Failed to save block prices; retaining pending retries');
        }
        totalInserted += blocksPrices.length;
        saved.push(...blocksPrices.map((block) => block.height));
      }
    } catch (e) {
      this.blocksPriceIndexingRunning = false;
      logger.err(`Cannot index block prices. ${e}`);
    }

    if (totalInserted > 0) {
      logger.info(`Indexing blocks prices completed. Indexed ${totalInserted}`, logger.tags.mining);
    } else {
      logger.debug(`Indexing blocks prices completed. Indexed 0.`, logger.tags.mining);
    }

    this.blocksPriceIndexingRunning = false;
    return saved;
  }

  /**
   * Backfill missing coin statistics from BCHN's coinstatsindex.
   * Write each result by block hash after checking that it matches the database row.
   * Shutdown cancels the in-flight RPC batch and preserves completed writes.
   */
  public async $indexCoinStatsIndex(): Promise<void> {
    const signal = shutdown.signal;
    if (signal.aborted) return;
    let timer = new Date().getTime() / 1000;
    let totalIndexed = 0;
    const statsBatchSize = 8;

    const blockchainInfo = await bitcoinClient.getBlockchainInfo();
    let currentBlockHeight = blockchainInfo.blocks;

    while (currentBlockHeight > 0) {
      if (shutdown.stopping) return;
      const indexedBlocks = await BlocksRepository.$getBlocksMissingCoinStatsIndex(
        currentBlockHeight,
        currentBlockHeight - 10000
      );

      for (let offset = 0; offset < indexedBlocks.length; offset += statsBatchSize) {
        if (shutdown.stopping) return;
        const batch = indexedBlocks.slice(offset, offset + statsBatchSize);
        // BCHN runs these lookups serially, so budget one RPC timeout per lookup.
        const replies = await bitcoinClient
          .batch(
            batch.map(({ height }) => ({ method: 'gettxoutsetinfo', params: ['none', height] })),
            {
              timeoutPerCall: true,
              signal,
            }
          )
          .catch((error: unknown) => {
            if (signal.aborted) return [];
            throw error;
          });
        if (signal.aborted) return;

        for (const [index, reply] of replies.entries()) {
          if (shutdown.stopping) return;
          if (!reply.ok) {
            throw reply.error;
          }
          const block = batch[index];
          const txoutset = reply.result as IBitcoinApi.CoinStats | null;
          if (
            !txoutset ||
            typeof txoutset.bestblock !== 'string' ||
            txoutset.height !== block.height ||
            !Number.isSafeInteger(txoutset.txouts) ||
            !Number.isFinite(txoutset.block_info?.prevout_spent)
          ) {
            throw new Error(`Invalid gettxoutsetinfo result for height ${block.height}`);
          }
          // A reorg can change the active hash for a height while the backfill is running.
          if (txoutset.bestblock !== block.hash) {
            continue;
          }
          await BlocksRepository.$updateCoinStatsIndexData(
            block.hash,
            txoutset.txouts,
            Math.round(txoutset.block_info.prevout_spent * 100000000)
          );
          ++totalIndexed;

          const elapsedSeconds = Math.max(1, new Date().getTime() / 1000 - timer);
          if (elapsedSeconds > 5) {
            logger.info(
              `Indexing coinstatsindex data for block #${block.height}. Indexed ${totalIndexed} blocks.`,
              logger.tags.mining
            );
            timer = new Date().getTime() / 1000;
          }
        }
      }

      currentBlockHeight -= 10000;
    }

    if (totalIndexed > 0) {
      logger.info(`Indexing missing coinstatsindex data completed. Indexed ${totalIndexed}`, logger.tags.mining);
    } else {
      logger.debug(`Indexing missing coinstatsindex data completed. Indexed 0.`, logger.tags.mining);
    }
  }

  /**
   * List existing mining pools
   */
  public async $listPools(): Promise<{ name: string; slug: string; unique_id: number }[] | null> {
    const [rows] = await database.query(`
      SELECT
        name,
        slug,
        unique_id
      FROM pools`);
    return rows as { name: string; slug: string; unique_id: number }[];
  }

  private getDateMidnight(date: Date): Date {
    date.setUTCHours(0);
    date.setUTCMinutes(0);
    date.setUTCSeconds(0);
    date.setUTCMilliseconds(0);

    return date;
  }

  private getTimeRange(interval: string | null, scale = 1): number {
    switch (interval) {
      case '4y':
        return 43200 * scale; // 12h
      case '3y':
        return 43200 * scale; // 12h
      case '2y':
        return 28800 * scale; // 8h
      case '1y':
        return 28800 * scale; // 8h
      case '6m':
        return 10800 * scale; // 3h
      case '3m':
        return 7200 * scale; // 2h
      case '1m':
        return 1800 * scale; // 30min
      case '1w':
        return 300 * scale; // 5min
      case '3d':
        return 1 * scale;
      case '24h':
        return 1 * scale;
      default:
        return 86400 * scale;
    }
  }

  private getTimeRangeFromTimespan(from: number, to: number, scale = 1): number {
    const timespan = to - from;
    switch (true) {
      case timespan > 3600 * 24 * 365 * 4:
        return 86400 * scale; // 24h
      case timespan > 3600 * 24 * 365 * 3:
        return 43200 * scale; // 12h
      case timespan > 3600 * 24 * 365 * 2:
        return 43200 * scale; // 12h
      case timespan > 3600 * 24 * 365:
        return 28800 * scale; // 8h
      case timespan > 3600 * 24 * 30 * 6:
        return 28800 * scale; // 8h
      case timespan > 3600 * 24 * 30 * 3:
        return 10800 * scale; // 3h
      case timespan > 3600 * 24 * 30:
        return 7200 * scale; // 2h
      case timespan > 3600 * 24 * 7:
        return 1800 * scale; // 30min
      case timespan > 3600 * 24 * 3:
        return 300 * scale; // 5min
      case timespan > 3600 * 24:
        return 1 * scale;
      default:
        return 1 * scale;
    }
  }

  // Finds the oldest block in a consecutive chain back from the tip
  // assumes `blocks` is sorted in ascending height order
  private getOldestConsecutiveBlock<T extends { height: number }>(blocks: T[]): T {
    for (let i = blocks.length - 1; i > 0; i--) {
      if (blocks[i].height - blocks[i - 1].height > 1) {
        return blocks[i];
      }
    }
    return blocks[0];
  }

  private async getGenesisData(): Promise<{
    timestamp: number;
    bits: number;
    difficulty: number;
  }> {
    if (this.genesisData == null) {
      const genesisBlock: IPublicApi.Block = await bitcoinApi.$getBlock(await bitcoinApi.$getBlockHash(0));
      this.genesisData = {
        timestamp: genesisBlock.timestamp,
        bits: genesisBlock.bits,
        difficulty: genesisBlock.difficulty,
      };
    }
    return this.genesisData;
  }

  /**
   * Largest-Triangle-Three-Buckets (LTTB) downsampling algorithm
   * Reduces the number of data points while preserving the visual shape of the data
   * @param data Array of points with height (h) and timestamp (t)
   * @param threshold Maximum number of points to return
   * @returns Downsampled array of points
   */
  private lttbDownsample(data: { h: number; t: number }[], threshold: number): { h: number; t: number }[] {
    if (data.length <= threshold) {
      return data;
    }

    const sampled: { h: number; t: number }[] = [];
    const bucketSize = (data.length - 2) / (threshold - 2);

    let a = 0; // Initial point
    sampled.push(data[a]);

    for (let i = 0; i < threshold - 2; i++) {
      // Calculate bucket boundaries
      const avgRangeStart = Math.floor((i + 1) * bucketSize) + 1;
      const avgRangeEnd = Math.floor((i + 2) * bucketSize) + 1;

      // Calculate next bucket boundaries
      const nextBucketStart = Math.floor((i + 2) * bucketSize) + 1;
      const nextBucketEnd = Math.floor((i + 3) * bucketSize) + 1;
      const nextBucketLength = nextBucketEnd - nextBucketStart;

      // Calculate average of next bucket
      let avgX = 0;
      let avgY = 0;
      for (let j = nextBucketStart; j < nextBucketEnd && j < data.length; j++) {
        avgX += data[j].h;
        avgY += data[j].t;
      }
      avgX /= nextBucketLength;
      avgY /= nextBucketLength;

      // Find point in current bucket that forms largest triangle
      let maxArea = -1;
      let maxAreaPoint = data[avgRangeStart];

      for (let j = avgRangeStart; j < avgRangeEnd && j < data.length; j++) {
        const point = data[j];

        // Calculate triangle area using cross product
        const area = Math.abs((data[a].h - avgX) * (point.t - data[a].t) - (data[a].h - point.h) * (avgY - data[a].t));

        if (area > maxArea) {
          maxArea = area;
          maxAreaPoint = point;
        }
      }

      sampled.push(maxAreaPoint);
      a = avgRangeStart;
    }

    sampled.push(data[data.length - 1]); // Always include last point
    return sampled;
  }

  /**
   * Get minimal ASERT blocks data (height and timestamp) from a given height to current tip
   * @param fromHeight Starting block height (must be >= the ASERT anchor height for the active network)
   * @param fromTimestamp Optional inclusive lower timestamp bound, in Unix seconds
   * @param toTimestamp Optional inclusive upper timestamp bound, in Unix seconds
   * @returns Array of objects with abbreviated keys: {h: height, t: timestamp}
   */
  public async $getAsertBlocks(
    fromHeight: number,
    fromTimestamp?: number,
    toTimestamp?: number
  ): Promise<{ h: number; t: number }[]> {
    const asertAnchorHeight = getAsertAnchorHeight(config.EXPLORER.NETWORK);
    const DOWNSAMPLE_THRESHOLD = 5000;

    // Validate that fromHeight is not before ASERT anchor
    if (fromHeight < asertAnchorHeight) {
      throw new Error(`Block height must be >= ${asertAnchorHeight} (ASERT anchor height)`);
    }

    const currentTipHeight = blocks.getCurrentBlockHeight();
    // Keep exact API ranges separate; the chart supplies shared minute bounds for cache reuse.
    const cacheKey = `mining:asert-blocks-${fromHeight}-${fromTimestamp ?? ''}-${toTimestamp ?? ''}`;

    // Check Valkey cache first
    if (config.VALKEY.ENABLED) {
      try {
        const cachedData = await valkeyCache.$getCache(cacheKey);
        if (cachedData) {
          return JSON.parse(cachedData);
        }
      } catch (e) {
        logger.warn(`Failed to retrieve ASERT blocks from Valkey cache: ${e instanceof Error ? e.message : e}`);
      }
    }

    // Query database for minimal block data
    const blocksData = await BlocksRepository.$getMinimalBlocksBetweenHeights(
      fromHeight,
      currentTipHeight,
      fromTimestamp,
      toTimestamp
    );

    // Transform to abbreviated keys
    const transformedData = blocksData.map((block) => ({
      h: block.height,
      t: block.timestamp,
    }));

    // Apply LTTB downsampling if data exceeds threshold
    const finalData =
      transformedData.length > DOWNSAMPLE_THRESHOLD
        ? this.lttbDownsample(transformedData, DOWNSAMPLE_THRESHOLD)
        : transformedData;

    // Cache the result in Valkey
    if (config.VALKEY.ENABLED) {
      try {
        // Set cache duration based on data size: 1 min for <=1000 blocks, then increase by 3 min for every additional 1000 blocks, up to a max of 2 hours
        const cacheDuration =
          blocksData.length <= 1000 ? 60 : Math.min(60 + Math.ceil((blocksData.length - 1000) / 1000) * 180, 7200);
        await valkeyCache.$setCache(cacheKey, JSON.stringify(finalData), cacheDuration);
      } catch (e) {
        logger.warn(`Failed to cache ASERT blocks in Valkey: ${e instanceof Error ? e.message : e}`);
      }
    }

    return finalData;
  }
}

export default new Mining();
