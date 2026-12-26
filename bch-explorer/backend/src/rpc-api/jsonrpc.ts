import * as http from 'node:http';
import * as https from 'node:https';
import { readFileSync } from 'node:fs';

export interface RpcClientOptions {
  host?: string;
  port?: number;
  user?: string;
  pass?: string;
  timeout?: number;
  cookie?: string;
  ssl?: boolean;
  sslStrict?: boolean;
  sslCa?: string | Buffer;
}

export interface RpcBatchCall {
  method: string;
  params: unknown[];
}

export interface RpcBatchOptions {
  signal?: AbortSignal;
  /** Scale the total deadline by the number of calls in the batch. */
  timeoutPerCall?: boolean;
}

export type RpcBatchOutcome = { ok: true; result: unknown } | { ok: false; error: Error & { code: number } };

const MAX_RPC_BATCH_CALLS = 32;
const MAX_TIMER_MS = 2_147_483_647;

function invalidResponse() {
  return Object.assign(new Error('Invalid JSON-RPC response'), { code: -32603 });
}

/**
 * Validate that each request ID has exactly one reply and restore request order.
 * A successful null result and an RPC error are both valid outcomes.
 * @throws If any reply is malformed or has a missing, duplicate, or unexpected ID.
 */
function decodeBatch(decoded: unknown, ids: string[]): RpcBatchOutcome[] {
  if (!Array.isArray(decoded) || decoded.length !== ids.length) {
    throw invalidResponse();
  }

  const positions = new Map(ids.map((id, index) => [id, index]));
  const outcomes: RpcBatchOutcome[] = Array(ids.length);
  for (const reply of decoded) {
    const position = positions.get(reply?.id);
    if (position === undefined) {
      throw invalidResponse();
    }
    positions.delete(reply.id);

    if (reply.error !== null && reply.error !== undefined) {
      const { code, message } = reply.error;
      if (
        !Number.isInteger(code) ||
        typeof message !== 'string' ||
        (reply.result !== null && reply.result !== undefined)
      ) {
        throw invalidResponse();
      }
      outcomes[position] = { ok: false, error: Object.assign(new Error(message), { code }) };
    } else {
      if (!Object.hasOwn(reply, 'result')) {
        throw invalidResponse();
      }
      outcomes[position] = { ok: true, result: reply.result };
    }
  }
  return outcomes;
}

export class JsonRPC {
  private readonly http: typeof http | typeof https;
  readonly agent: http.Agent;
  readonly pending = new Set<() => void>();
  private destroyed = false;
  private cachedCookie?: string;

  constructor(readonly opts: RpcClientOptions = {}) {
    this.http = opts.ssl ? https : http;
    this.agent = new this.http.Agent({ keepAlive: true, maxSockets: 16, maxFreeSockets: 4, scheduling: 'lifo' });
  }

  /** Resolve with one RPC result or reject on an RPC or transport error. */
  call(method: string, params: unknown[]): Promise<any>;
  /**
   * Send a batch through the shared connection pool under one deadline covering
   * socket queueing and the complete response. Reject on a transport failure or
   * malformed batch response and return individual RPC errors as outcomes.
   */
  call(calls: readonly RpcBatchCall[], params?: undefined, options?: RpcBatchOptions): Promise<RpcBatchOutcome[]>;
  call(method: string | readonly RpcBatchCall[], params?: unknown[], options?: RpcBatchOptions): Promise<any> {
    return new Promise((resolve, reject) => {
      if (this.destroyed) {
        reject(new Error('RPC client destroyed'));
        return;
      }
      const { signal, timeoutPerCall } = options ?? {};
      const abortError = () => Object.assign(new Error('RPC batch aborted'), { name: 'AbortError' });
      if (signal?.aborted) {
        reject(abortError());
        return;
      }

      const time = Date.now();
      let batchIds: string[] | undefined;
      let payload;
      if (typeof method === 'string') {
        payload = { id: time, method, params };
      } else {
        const calls = method;
        if (!calls.length) {
          resolve([]);
          return;
        }
        if (calls.length > MAX_RPC_BATCH_CALLS) {
          reject(new RangeError(`RPC batch exceeds ${MAX_RPC_BATCH_CALLS} calls`));
          return;
        }
        payload = calls.map((batchCall, i) => ({
          id: time + '-' + i,
          method: batchCall.method,
          params: batchCall.params,
        }));
        batchIds = payload.map(({ id }) => id);
      }
      const requestJSON = JSON.stringify(payload);
      const timeoutMs = this.opts.timeout || 30000;
      const deadlineMs = timeoutPerCall && batchIds ? Math.min(MAX_TIMER_MS, timeoutMs * batchIds.length) : timeoutMs;

      // prepare request options
      const requestOptions: https.RequestOptions = {
        host: this.opts.host || 'localhost',
        port: this.opts.port || 8332,
        method: 'POST',
        path: '/',
        headers: {
          Host: this.opts.host || 'localhost',
          'Content-Length': Buffer.byteLength(requestJSON),
        },
        agent: this.agent,
        rejectUnauthorized: this.opts.ssl && this.opts.sslStrict !== false,
      };

      if (this.opts.ssl && this.opts.sslCa) {
        requestOptions.ca = this.opts.sslCa;
      }

      // use HTTP auth if user and password set
      if (this.opts.cookie) {
        if (!this.cachedCookie) {
          this.cachedCookie = readFileSync(this.opts.cookie).toString();
        }
        requestOptions.auth = this.cachedCookie;
      } else if (this.opts.user && this.opts.pass) {
        requestOptions.auth = this.opts.user + ':' + this.opts.pass;
      }

      // Now we'll make a request to the server
      let cbCalled = false;
      const request = this.http.request(requestOptions);

      const finish = (err: unknown, result?: unknown) => {
        if (cbCalled) {
          return;
        }
        cbCalled = true;
        clearTimeout(reqTimeout);
        this.pending.delete(cancel);
        signal?.removeEventListener('abort', abort);
        if (err) {
          request.destroy();
          reject(err);
        } else {
          resolve(result);
        }
      };
      const cancel = () => finish(new Error('RPC client destroyed'));
      const abort = () => finish(abortError());
      const timeout = (code) => finish(Object.assign(new Error(code), { code }));
      this.pending.add(cancel);

      // Include agent queueing and the entire response body in the deadline.
      const reqTimeout = setTimeout(() => timeout('ETIMEDOUT'), Math.max(1, deadlineMs - (Date.now() - time)));
      request.setTimeout(deadlineMs, () => timeout('ESOCKETTIMEDOUT'));
      request.on('error', (err) => finish(err));

      request.on('response', (response) => {
        response.on('error', (err) => finish(err));
        response.on('aborted', () => finish(new Error('RPC response aborted')));
        response.on('close', () => {
          if (!response.complete) {
            finish(new Error('Incomplete RPC response'));
          }
        });

        response.setEncoding('utf8');
        let buffer = '';
        response.on('data', function (chunk) {
          buffer = buffer + chunk;
        });
        response.on('end', () => {
          if (cbCalled) {
            return;
          }
          let decoded;
          try {
            decoded = JSON.parse(buffer);
          } catch {
            // if we authenticated using a cookie and it failed, read the cookie file again
            if (response.statusCode === 401 /* Unauthorized */ && this.opts.cookie) {
              this.cachedCookie = undefined;
            }

            if (response.statusCode !== 200) {
              finish(
                Object.assign(new Error('Invalid params, response status code: ' + response.statusCode), {
                  code: -32602,
                })
              );
            } else {
              finish(Object.assign(new Error('Problem parsing JSON response from server'), { code: -32603 }));
            }
            return;
          }

          if (batchIds) {
            if (response.statusCode !== 200) {
              if (response.statusCode === 401 && this.opts.cookie) {
                this.cachedCookie = undefined;
              }
              finish(invalidResponse());
              return;
            }
            try {
              finish(null, decodeBatch(decoded, batchIds));
            } catch (error) {
              finish(error);
            }
            return;
          }

          const reply = Array.isArray(decoded) ? decoded[0] : decoded;
          if (!reply || typeof reply !== 'object') {
            finish(invalidResponse());
          } else if (Object.hasOwn(reply, 'error') && reply.error) {
            const error = new Error(reply.error.message || '');
            finish(reply.error.code ? Object.assign(error, { code: reply.error.code }) : error);
          } else if (Object.hasOwn(reply, 'result')) {
            finish(null, reply.result);
          } else {
            finish(invalidResponse());
          }
        });
      });
      signal?.addEventListener('abort', abort, { once: true });
      if (signal?.aborted) {
        abort();
      } else {
        request.end(requestJSON);
      }
    });
  }

  destroy(): void {
    if (this.destroyed) {
      return;
    }
    this.destroyed = true;
    for (const cancel of this.pending) {
      cancel();
    }
    this.agent.destroy();
  }
}
