import logger from '../../logger';
import PricesRepository, { ApiPrice, MAX_PRICES } from '../../repositories/PricesRepository';
import { query } from '../../utils/axios-query';
import priceUpdater, { PriceFeed, PriceHistory } from '../price-updater';

type Currency = Exclude<keyof ApiPrice, 'time'>;
type WeeklyPrices = Map<Currency, { open: number; close: number }>;
type KrakenHistory = { result?: Record<string, (number | string)[][]>; error?: string[] };

const WEEK_SECONDS = 7 * 24 * 60 * 60;
const BCH_FORK_TIME = 1501603920;
const ADJACENT_BACKFILL_OFFSETS = [-86400, -3600, 3600, 86400];

function matchesPrice(stored: number, price: number): boolean {
  // MariaDB renders the stored FLOAT rounded to six significant digits.
  return Math.abs(stored - price) <= price * 1e-5;
}

class KrakenApi implements PriceFeed {
  public name = 'Kraken';
  public currencies: Currency[] = ['USD', 'EUR', 'GBP', 'AUD', 'JPY'];

  public url = 'https://api.kraken.com/0/public/Ticker?pair=BCH';
  // Kraken's Bitcoin market provides fiat prices for the chain history shared before the split.
  public sharedChainHistoryUrl = 'https://api.kraken.com/0/public/OHLC?interval={GRANULARITY}&pair=XBT';
  public urlHist = 'https://api.kraken.com/0/public/OHLC?interval={GRANULARITY}&pair=BCH';
  private getSharedChainTicker(currency) {
    let ticker = `XXBTZ${currency}`;
    if (['CHF', 'AUD'].includes(currency)) {
      ticker = `XBT${currency}`;
    }
    return ticker;
  }

  private getTicker(currency) {
    return `BCH${currency}`;
  }

  public async $fetchPrice(currency): Promise<number> {
    const response = await query(this.url + currency);
    const ticker = this.getTicker(currency);
    if (
      response &&
      response['result'] &&
      response['result'][ticker] &&
      response['result'][ticker]['c'] &&
      response['result'][ticker]['c'].length > 0
    ) {
      return parseInt(response['result'][ticker]['c'][0], 10);
    } else {
      return -1;
    }
  }

  public async $fetchRecentPrice(currencies: string[], type: 'hour' | 'day'): Promise<PriceHistory> {
    const priceHistory: PriceHistory = {};

    for (const currency of currencies) {
      if (this.currencies.includes(currency as Currency) === false) {
        continue;
      }

      const response = await query(this.urlHist.replace('{GRANULARITY}', '60') + currency);
      const pricesRaw = response ? response['result'][this.getTicker(currency)] : [];

      for (const price of pricesRaw) {
        if (priceHistory[price[0]] === undefined) {
          priceHistory[price[0]] = priceUpdater.getEmptyPricesObj();
        }
        priceHistory[price[0]][currency] = price[1];
      }
    }

    return priceHistory;
  }

  /**
   * Fetch weekly price and save it into the database
   */
  public async $insertHistoricalPrice(existingPriceTimes?: Set<number>): Promise<void> {
    existingPriceTimes ??= await PricesRepository.$getPricesTimes();

    const priceHistory: PriceHistory = {};
    const repairCandidates = new Map<number, WeeklyPrices>();
    let complete = true;

    for (const currency of this.currencies) {
      const sharedChainHistory = (await query(
        this.sharedChainHistoryUrl.replace('{GRANULARITY}', '10080') + currency
      )) as KrakenHistory;
      const bchHistory = (await query(this.urlHist.replace('{GRANULARITY}', '10080') + currency)) as KrakenHistory;
      const feeds = [
        {
          rows: sharedChainHistory?.result?.[this.getSharedChainTicker(currency)],
          beforeFork: true,
          errors: sharedChainHistory?.error,
        },
        { rows: bchHistory?.result?.[this.getTicker(currency)], beforeFork: false, errors: bchHistory?.error },
      ];

      for (const { rows, beforeFork, errors } of feeds) {
        if (!Array.isArray(rows) || !rows.length || errors?.length) {
          complete = false;
          continue;
        }
        for (const [index, candle] of rows.entries()) {
          const time = Number(candle?.[0]);
          if (!Number.isSafeInteger(time) || time <= 0) {
            complete = false;
            continue;
          }
          const candleBeforeFork = time <= BCH_FORK_TIME;
          if (candleBeforeFork !== beforeFork) {
            continue;
          }

          if (!existingPriceTimes.has(time)) {
            priceHistory[time] ??= priceUpdater.getEmptyPricesObj();
            priceHistory[time][currency] = Number(candle[1]);
            continue;
          }

          // Use completed, unambiguous weeks and keep adjacent daily/hourly history intact.
          if (
            index === rows.length - 1 ||
            (beforeFork && time + WEEK_SECONDS > BCH_FORK_TIME) ||
            ADJACENT_BACKFILL_OFFSETS.some((offset) => existingPriceTimes.has(time + offset))
          ) {
            continue;
          }
          const open = Number(candle[1]);
          const close = Number(candle[4]);
          if (!(open > 0 && open <= MAX_PRICES[currency] && close > 0 && close <= MAX_PRICES[currency])) {
            complete = false;
            continue;
          }
          let prices = repairCandidates.get(time);
          if (!prices) {
            prices = new Map();
            repairCandidates.set(time, prices);
          }
          prices.set(currency, { open, close });
        }
      }
    }

    for (const time in priceHistory) {
      if (priceHistory[time].USD === -1) {
        delete priceHistory[time];
        continue;
      }
      const timestamp = parseInt(time, 10);
      await PricesRepository.$savePrices(timestamp, priceHistory[time]);
      existingPriceTimes.add(timestamp);
    }

    if (Object.keys(priceHistory).length > 0) {
      logger.info(
        `Inserted ${
          Object.keys(priceHistory).length
        } Kraken EUR, USD, GBP, JPY, CAD, CHF and AUD weekly price history into db`,
        logger.tags.mining
      );
    }

    if (complete && repairCandidates.size) {
      await this.$repairWeeklyPrices(repairCandidates);
    }
  }

  private async $repairWeeklyPrices(candidates: Map<number, WeeklyPrices>): Promise<void> {
    const rows = await PricesRepository.$getWeeklyPriceRows([...candidates.keys()]);
    let repaired = 0;
    for (const row of rows) {
      const direct = candidates.get(Number(row.time))!;
      const changes = new Map<Currency, number>();
      for (const [currency, { open, close }] of direct) {
        const stored = Number(row[currency]);
        if (stored > 0 && matchesPrice(stored, close) && !matchesPrice(stored, open)) {
          changes.set(currency, open);
        }
      }
      if (changes.size && (await PricesRepository.$repairWeeklyPrice(row, changes, new Set(direct.keys())))) {
        repaired++;
      }
    }
    if (repaired) {
      logger.notice(`Corrected ${repaired} Kraken weekly prices to their candle opens`, logger.tags.mining);
    }
  }
}

export default KrakenApi;
