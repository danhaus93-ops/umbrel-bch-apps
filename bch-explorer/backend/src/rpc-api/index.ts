import commands from './commands';
import { JsonRPC, RpcBatchCall, RpcBatchOptions, RpcBatchOutcome, RpcClientOptions } from './jsonrpc';

/** Owns the pooled JSON-RPC transport used by named commands and batches. */
class RpcClient {
  private readonly rpc: JsonRPC;

  constructor(options?: RpcClientOptions) {
    this.rpc = new JsonRPC(options);
  }

  destroy(): void {
    this.rpc.destroy();
  }

  /** Call an RPC method by name or submit a batch through the same transport. */
  cmd(method: string, ...args: unknown[]): Promise<any>;
  cmd(calls: readonly RpcBatchCall[]): Promise<RpcBatchOutcome[]>;
  cmd(method: string | readonly RpcBatchCall[], ...args: unknown[]): Promise<any> {
    if (typeof method !== 'string') {
      return this.batch(method);
    }

    // Strip a trailing legacy callback before serializing the RPC arguments.
    if (typeof args.at(-1) === 'function') {
      args.pop();
    }
    return this.rpc.call(method, args);
  }

  /** Return one outcome per call in request order. */
  batch(calls: readonly RpcBatchCall[], options?: RpcBatchOptions): Promise<RpcBatchOutcome[]> {
    return this.rpc.call(calls, undefined, options);
  }
}

// Include the command methods installed on the prototype in the public client type.
type CommandName = keyof typeof commands;
export type Client = RpcClient & Record<CommandName, (...args: unknown[]) => Promise<any>>;
export const Client = RpcClient as new (options?: RpcClientOptions) => Client;

// Map Explorer method names such as getTxOut to their BCHN names such as gettxout.
const commandWrappers = RpcClient.prototype as Client;
for (const name of Object.keys(commands) as CommandName[]) {
  commandWrappers[name] = function (this: Client, ...args: unknown[]) {
    return this.cmd(commands[name], ...args);
  };
}
