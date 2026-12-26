export class AddressTransactionLookupError extends Error {
  readonly status = 503;
  readonly code = 'ADDRESS_TRANSACTION_LOOKUP_FAILED';

  constructor() {
    super('Address history temporarily unavailable');
  }
}
