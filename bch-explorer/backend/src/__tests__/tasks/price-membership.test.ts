import prices from '../../repositories/PricesRepository';
import updater from '../../tasks/price-updater';
import KrakenApi from '../../tasks/price-feeds/kraken-api';
import { query } from '../../utils/axios-query';
jest.mock('../../repositories/PricesRepository', () => ({
  __esModule: true,
  default: { $getPricesTimes: jest.fn(), $savePrices: jest.fn() },
  MAX_PRICES: { USD: 10000000, EUR: 10000000 },
}));
jest.mock('../../utils/axios-query', () => ({ query: jest.fn() }));
beforeEach(() => jest.resetAllMocks());
afterEach(() => jest.restoreAllMocks());

it('skips existing MtGox timestamps using the Set and keeps importing new timestamps', async () => {
  jest.mocked(prices.$getPricesTimes).mockResolvedValue(new Set([100]));
  jest.spyOn(updater as any, 'loadMtGoxPrices').mockReturnValue([
    { ct: 100, c: 1 },
    { ct: 200, c: 2 },
  ]);
  jest.spyOn(KrakenApi.prototype, '$insertHistoricalPrice').mockResolvedValue();
  jest.spyOn(updater as any, '$insertMissingRecentPrices').mockResolvedValue();
  await (updater as any).$insertHistoricalPrices();
  expect(prices.$savePrices).toHaveBeenCalledTimes(1);
  expect(prices.$savePrices).toHaveBeenCalledWith(200, expect.objectContaining({ USD: 2 }));
});
it.each(['day', 'hour'])(
  'skips stored recent %s prices and groups duplicate exchange times before saving',
  async (type) => {
    jest.mocked(prices.$getPricesTimes).mockResolvedValue(new Set([100]));
    const originalFeeds = (updater as any).feeds;
    const originalCurrencies = (updater as any).currencies;
    try {
      (updater as any).currencies = ['USD'];
      (updater as any).feeds = [
        { $fetchRecentPrice: async () => ({ 100: { USD: 1 }, 200: { USD: 20 } }) },
        { $fetchRecentPrice: async () => ({ 200: { USD: 40 } }) },
      ];
      await (updater as any).$insertMissingRecentPrices(type);
      expect(prices.$savePrices).toHaveBeenCalledTimes(1);
      expect(prices.$savePrices).toHaveBeenCalledWith(200, expect.objectContaining({ USD: 30 }));
    } finally {
      (updater as any).feeds = originalFeeds;
      (updater as any).currencies = originalCurrencies;
    }
  }
);
it('checks numeric membership in both Kraken BTC and BCH history loops', async () => {
  const before = 1500000000,
    after = 1502000000;
  jest.mocked(prices.$getPricesTimes).mockResolvedValue(new Set([before, after]));
  const kraken = new KrakenApi();
  kraken.currencies = ['USD'];
  jest
    .mocked(query)
    .mockResolvedValueOnce({
      result: {
        XXBTZUSD: [
          [String(before), 0, 0, 0, 1],
          [String(before + 1), 2, 0, 0, 20],
          [String(after), 0, 0, 0, 3],
        ],
      },
    })
    .mockResolvedValueOnce({
      result: {
        BCHUSD: [
          [String(before), 0, 0, 0, 1],
          [String(after), 0, 0, 0, 3],
          [String(after + 1), 4, 0, 0, 40],
        ],
      },
    });
  await kraken.$insertHistoricalPrice();
  expect(prices.$savePrices).toHaveBeenCalledTimes(2);
  expect(prices.$savePrices).toHaveBeenCalledWith(before + 1, expect.objectContaining({ USD: 2 }));
  expect(prices.$savePrices).toHaveBeenCalledWith(after + 1, expect.objectContaining({ USD: 4 }));
});

it('reads timestamps once for a full refresh and shares successful writes across all four phases', async () => {
  const existing = new Set([100]);
  jest.mocked(prices.$getPricesTimes).mockResolvedValue(existing);
  jest.mocked(prices.$savePrices).mockResolvedValue();
  jest.spyOn(updater as any, 'loadMtGoxPrices').mockReturnValue([
    { ct: 100, c: 1 },
    { ct: 200, c: 2 },
    { ct: 200, c: 2 },
  ]);
  jest.mocked(query).mockImplementation(async (url: string) => {
    const currency = url.slice(-3);
    const btc = url.includes('pair=XBT');
    const ticker = btc ? (['AUD', 'CHF'].includes(currency) ? 'XBT' + currency : 'XXBTZ' + currency) : 'BCH' + currency;
    return {
      result: {
        [ticker]: btc
          ? [
              ['200', 0, 0, 0, 2],
              ['300', 0, 0, 0, 3],
            ]
          : [['1502000000', 0, 0, 0, 4]],
      },
    };
  });
  const originalFeeds = (updater as any).feeds;
  const originalCurrencies = (updater as any).currencies;
  try {
    (updater as any).currencies = ['USD'];
    (updater as any).feeds = [
      {
        $fetchRecentPrice: async (_currencies, type) =>
          type === 'day'
            ? { 200: { USD: 2 }, 300: { USD: 3 }, 400: { USD: 4 }, 500: { USD: -1 }, 1502000000: { USD: 4 } }
            : { 400: { USD: 4 }, 500: { USD: 5 }, 600: { USD: 6 } },
      },
    ];
    await (updater as any).$insertHistoricalPrices();
    expect(prices.$getPricesTimes).toHaveBeenCalledTimes(1);
    // USD=-1 is ignored by the real repository and must remain eligible for the hourly phase.
    expect(jest.mocked(prices.$savePrices).mock.calls.map(([time]) => time)).toEqual([
      200, 300, 1502000000, 400, 500, 500, 600,
    ]);
    expect(existing).toEqual(new Set([100, 200, 300, 1502000000, 400, 500, 600]));
  } finally {
    (updater as any).feeds = originalFeeds;
    (updater as any).currencies = originalCurrencies;
  }
});

it.each(['day', 'hour'])('keeps a failed %s write eligible for retry without re-reading timestamps', async (type) => {
  const existing = new Set<number>();
  const originalFeeds = (updater as any).feeds;
  const originalCurrencies = (updater as any).currencies;
  try {
    (updater as any).feeds = [{ $fetchRecentPrice: async () => ({ 200: { USD: 2 } }) }];
    (updater as any).currencies = ['USD'];
    jest.mocked(prices.$savePrices).mockRejectedValueOnce(new Error('write failed')).mockResolvedValueOnce();
    await expect((updater as any).$insertMissingRecentPrices(type, existing)).rejects.toThrow('write failed');
    expect(existing.has(200)).toBe(false);
    await (updater as any).$insertMissingRecentPrices(type, existing);
    expect(existing.has(200)).toBe(true);
    expect(prices.$getPricesTimes).not.toHaveBeenCalled();
  } finally {
    (updater as any).feeds = originalFeeds;
    (updater as any).currencies = originalCurrencies;
  }
});

it('does not mark a failed Kraken write as present', async () => {
  const existing = new Set<number>();
  const kraken = new KrakenApi();
  kraken.currencies = ['USD'];
  jest
    .mocked(query)
    .mockResolvedValueOnce({ result: { XXBTZUSD: [['100', 0, 0, 0, 2]] } })
    .mockResolvedValueOnce({ result: { BCHUSD: [] } });
  jest.mocked(prices.$savePrices).mockRejectedValueOnce(new Error('write failed'));
  await expect(kraken.$insertHistoricalPrice(existing)).rejects.toThrow('write failed');
  expect(existing.size).toBe(0);
  expect(prices.$getPricesTimes).not.toHaveBeenCalled();
});

it('does not mark a failed MtGox write as present', async () => {
  const existing = new Set<number>();
  jest.mocked(prices.$getPricesTimes).mockResolvedValue(existing);
  jest.spyOn(updater as any, 'loadMtGoxPrices').mockReturnValue([{ ct: 100, c: 2 }]);
  jest.mocked(prices.$savePrices).mockRejectedValueOnce(new Error('write failed'));
  await expect((updater as any).$insertHistoricalPrices()).rejects.toThrow('write failed');
  expect(existing.size).toBe(0);
});
