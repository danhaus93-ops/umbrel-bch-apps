import fs from 'fs';
import net from 'net';
import { tmpdir } from 'os';
import { join } from 'path';
import cluster from 'cluster';
import { fork, ChildProcess } from 'child_process';
import { once, EventEmitter } from 'events';
import { prepareUnixSocket } from '../../utils/unix-socket';

let directory: string;
let socketPath: string;
let listener: ChildProcess | undefined;

async function startListener(): Promise<void> {
  const fixture = join(__dirname, '../../../test/fixtures/unix-socket.ts');
  listener = fork(fixture, [socketPath], { execArgv: ['-r', 'ts-node/register/transpile-only'] });
  const result = await Promise.race([
    once(listener, 'message'),
    once(listener, 'exit').then(([code, signal]) => {
      throw new Error(`Socket fixture exited before listening (${code ?? signal})`);
    }),
  ]);
  expect(result).toEqual(['listening']);
}

async function stopListener(): Promise<void> {
  if (listener && listener.exitCode === null && listener.signalCode === null) {
    const exit = once(listener, 'exit');
    listener.kill('SIGKILL');
    await exit;
  }
  listener = undefined;
}

beforeEach(() => {
  directory = fs.mkdtempSync(join(tmpdir(), 'bch-socket-'));
  socketPath = join(directory, 'api.sock');
});
afterEach(async () => {
  jest.restoreAllMocks();
  jest.useRealTimers();
  await stopListener();
  fs.rmSync(directory, { recursive: true, force: true });
});

it.each([
  { name: 'Unix serving is disabled', primary: true },
  { name: 'running in a cluster worker', primary: false },
])('skips cleanup when $name', async ({ primary }) => {
  jest.replaceProperty(cluster, 'isPrimary', primary);
  const inspect = jest.spyOn(fs, 'lstatSync');
  expect(await prepareUnixSocket(primary ? '' : socketPath)).toBe(false);
  expect(inspect).not.toHaveBeenCalled();
});

it.each([
  { state: 'absent', stale: false },
  { state: 'left by a killed process', stale: true },
])('can bind a socket path that was $state', async ({ stale }) => {
  if (stale) {
    await startListener();
    await stopListener();
    expect(fs.lstatSync(socketPath).isSocket()).toBe(true);
  }
  expect(await prepareUnixSocket(socketPath)).toBe(stale);
  const server = net.createServer().listen(socketPath);
  await once(server, 'listening');
  await new Promise<void>((resolve) => server.close(() => resolve()));
});

it('refuses to remove an active listener and leaves it reachable', async () => {
  await startListener();
  await expect(prepareUnixSocket(socketPath)).rejects.toThrow('already listening');
  const socket = net.createConnection(socketPath);
  try {
    await once(socket, 'connect');
  } finally {
    socket.destroy();
  }
  expect(fs.lstatSync(socketPath).isSocket()).toBe(true);
});

it.each(['file', 'symlink'])('preserves a %s at the configured path', async (kind) => {
  const target = join(directory, 'target');
  fs.writeFileSync(target, 'keep');
  if (kind === 'file') {
    fs.writeFileSync(socketPath, 'keep');
  } else {
    fs.symlinkSync(target, socketPath);
  }
  await expect(prepareUnixSocket(socketPath)).rejects.toThrow('not a socket');
  expect(fs.readFileSync(socketPath, 'utf8')).toBe('keep');
});

describe('probe errors and path changes', () => {
  const stat = { isSocket: () => true, dev: 1, ino: 2, ctimeMs: 3 } as fs.Stats;
  let socket: EventEmitter & { destroy: jest.Mock };
  let inspect: jest.SpyInstance;
  let unlink: jest.SpyInstance;

  beforeEach(() => {
    socket = Object.assign(new EventEmitter(), { destroy: jest.fn() });
    jest.spyOn(net, 'createConnection').mockReturnValue(socket as unknown as net.Socket);
    inspect = jest.spyOn(fs, 'lstatSync').mockReturnValue(stat);
    unlink = jest.spyOn(fs, 'unlinkSync');
  });

  afterEach(() => {
    expect(unlink).not.toHaveBeenCalled();
    expect(socket.destroy).toHaveBeenCalled();
  });

  function failProbe(code: string): void {
    socket.emit('error', Object.assign(new Error(code), { code }));
  }

  it('preserves the socket when the probe fails with EACCES', async () => {
    const pending = prepareUnixSocket(socketPath);
    failProbe('EACCES');
    await expect(pending).rejects.toThrow('EACCES');
  });

  it('times out a stalled probe', async () => {
    jest.useFakeTimers();
    const assertion = expect(prepareUnixSocket(socketPath)).rejects.toThrow('timed out');
    jest.advanceTimersByTime(1000);
    await assertion;
  });

  it('preserves a replacement socket', async () => {
    const pending = prepareUnixSocket(socketPath);
    inspect.mockReturnValue({ ...stat, ino: 99 });
    failProbe('ECONNREFUSED');
    await expect(pending).rejects.toThrow('changed during inspection');
  });

  it('allows the socket to disappear during the probe', async () => {
    const pending = prepareUnixSocket(socketPath);
    inspect.mockImplementation(() => {
      throw Object.assign(new Error('missing'), { code: 'ENOENT' });
    });
    failProbe('ENOENT');
    await expect(pending).resolves.toBe(false);
  });
});

it('reports directory permission failure without removing its socket', async () => {
  if (process.getuid?.() === 0) {
    return; // Root bypasses directory permissions; EACCES probing is covered above.
  }
  await startListener();
  await stopListener();
  fs.chmodSync(directory, 0);
  try {
    await expect(prepareUnixSocket(socketPath)).rejects.toThrow('EACCES');
  } finally {
    fs.chmodSync(directory, 0o700);
  }
  expect(fs.lstatSync(socketPath).isSocket()).toBe(true);
});
