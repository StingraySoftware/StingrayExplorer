import { EventEmitter } from 'node:events';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Exceptional lifecycle states are exercised with controlled in-process OS
// event boundaries. No native process, signal or request socket is created;
// credentials and scientific inputs are never inspected. Genuine native
// process and measured mission checks remain in native-workspace-runtime.cjs,
// packaged-native-worker-group.mjs, packaged-native-spawn-failure.mjs, and
// the Win32 and readiness-exit qualification drivers under e2e/.
// Earlier exact assertions remain in e2e/python-manager.legacy-reference.txt.
type ResponseCallback = (response: { statusCode: number; resume: () => void }) => void;
type RequestOptions = { path?: string; port?: number };
const controls = vi.hoisted(() => ({
  spawn: undefined as (() => unknown) | undefined,
  request: undefined as ((options: RequestOptions, callback: ResponseCallback) => unknown) | undefined,
}));
vi.mock('electron', () => ({ app: { isPackaged: false, getAppPath: () => '/controlled-manager', getVersion: () => '2.0.0-alpha.1' } }));
vi.mock('child_process', () => ({ spawn: () => {
  if (!controls.spawn) throw Error('Unexpected native process request in controlled lifecycle test');
  return controls.spawn();
} }));
vi.mock('http', () => ({ default: { request: (options: RequestOptions, callback: ResponseCallback) => {
  if (!controls.request) throw Error('Unexpected request in controlled lifecycle test');
  return controls.request(options, callback);
} } }));

import { DEFAULT_BACKEND_PORT, PythonManager, PythonStartupCancelledError } from '../../electron/pythonManager';

class ControlledChild extends EventEmitter {
  readonly stdout = new EventEmitter();
  readonly stderr = new EventEmitter();
  readonly signals: NodeJS.Signals[] = [];
  pid?: number;
  exitCode: number | null = null;
  signalCode: NodeJS.Signals | null = null;
  respondsToStop = true;

  announce(port: number) {
    this.stdout.emit('data', Buffer.from(`BACKEND_PORT:${port}\n`));
  }

  exit(signal: NodeJS.Signals) {
    this.signalCode = signal;
    this.emit('exit', null, signal);
  }

  kill(signal: NodeJS.Signals = 'SIGTERM') {
    this.signals.push(signal);
    if (this.respondsToStop) queueMicrotask(() => this.exit(signal));
    return true;
  }
}

class ControlledRequest extends EventEmitter {
  destroys = 0;
  resumes = 0;
  constructor(readonly route: 'health' | 'ready', readonly port: number, private readonly callback: ResponseCallback,
    private readonly onEnd: (request: ControlledRequest) => void) {
    super();
  }

  end() { this.onEnd(this); }
  destroy() { this.destroys += 1; }
  deliver(statusCode: number) {
    // A real callback may already be queued when its request is destroyed.
    this.callback({ statusCode, resume: () => { this.resumes += 1; } });
  }
}

function controlledBoundary(children: ControlledChild[], autoReady = true) {
  const launched: ControlledChild[] = [];
  const readiness: ControlledRequest[] = [];
  controls.spawn = () => {
    const child = children[launched.length];
    if (!child) throw Error('Unexpected additional controlled process launch');
    launched.push(child);
    return child;
  };
  controls.request = (options, callback) => {
    // Allow only the manager's two ordinary operational probes. Deliberately
    // do not inspect or retain headers, request bodies, or spawn arguments.
    const route = options.path === '/health' ? 'health' : options.path === '/api/status' ? 'ready' : null;
    if (!route || typeof options.port !== 'number') throw Error('Unexpected controlled probe');
    return new ControlledRequest(route, options.port, callback, request => {
      if (request.route === 'health') queueMicrotask(() => request.deliver(404));
      else {
        readiness.push(request);
        if (autoReady) queueMicrotask(() => request.deliver(200));
      }
    });
  };
  const manager = new PythonManager();
  manager.setLogCallback(() => undefined);
  return { manager, launched, readiness };
}

function outcome(promise: Promise<void>) {
  return promise.then(() => ({ resolved: true as const }), (error: unknown) => ({ resolved: false as const, error }));
}

function expectLaunches(launched: ControlledChild[], ...expected: ControlledChild[]) {
  expect(launched).toHaveLength(expected.length);
  expected.forEach((child, index) => expect(launched[index]).toBe(child));
}

async function ready(manager: PythonManager, child: ControlledChild, port: number) {
  const starting = manager.start();
  await vi.advanceTimersByTimeAsync(0);
  child.announce(port);
  await vi.advanceTimersByTimeAsync(500);
  await starting;
  expect(manager.getPort()).toBe(port);
  expect(manager.getIsRunning()).toBe(true);
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.restoreAllMocks();
  controls.spawn = undefined;
  controls.request = undefined;
});

describe('PythonManager controlled exceptional lifecycle handling', () => {
  it('ignores buffered output from the retired child after replacement starts', async () => {
    const first = new ControlledChild();
    const second = new ControlledChild();
    const { manager, launched } = controlledBoundary([first, second]);
    const original = outcome(manager.start());
    await vi.advanceTimersByTimeAsync(0);
    expectLaunches(launched, first);
    await manager.stop();
    expect(await original).toMatchObject({ resolved: false, error: expect.any(PythonStartupCancelledError) });

    const replacement = manager.start();
    await vi.advanceTimersByTimeAsync(0);
    expectLaunches(launched, first, second);
    first.announce(54321);
    first.emit('error', Error('Late retired child error'));
    expect(manager.getPort()).toBe(DEFAULT_BACKEND_PORT);
    expect(manager.getIsRunning()).toBe(false);
    second.announce(54322);
    await vi.advanceTimersByTimeAsync(500);
    await replacement;
    expect(manager.getPort()).toBe(54322);
    expect(manager.getIsRunning()).toBe(true);
    expect(second.signals).toEqual([]);
    await manager.stop();
  });

  it('aborts an old readiness probe and rejects its delayed success during replacement startup', async () => {
    const first = new ControlledChild();
    const second = new ControlledChild();
    const { manager, launched, readiness } = controlledBoundary([first, second], false);
    const original = outcome(manager.start());
    await vi.advanceTimersByTimeAsync(0);
    first.announce(54321);
    await vi.advanceTimersByTimeAsync(500);
    expect(readiness).toHaveLength(1);
    const oldProbe = readiness[0];
    expect(oldProbe.port).toBe(54321);
    expect(manager.getIsRunning()).toBe(false);

    const stopped = manager.stop();
    const replacement = manager.start();
    await vi.advanceTimersByTimeAsync(0);
    await stopped;
    expect(await original).toMatchObject({ resolved: false, error: expect.any(PythonStartupCancelledError) });
    expect(oldProbe.destroys).toBe(1);
    expectLaunches(launched, first, second);
    second.announce(54322);
    await vi.advanceTimersByTimeAsync(500);
    expect(readiness).toHaveLength(2);
    const newProbe = readiness[1];
    expect(newProbe.port).toBe(54322);
    oldProbe.deliver(200);
    await vi.advanceTimersByTimeAsync(0);
    expect(oldProbe.resumes).toBe(1);
    expect(manager.getPort()).toBe(54322);
    expect(manager.getIsRunning()).toBe(false);
    expect(readiness).toHaveLength(2);

    newProbe.deliver(200);
    await vi.advanceTimersByTimeAsync(0);
    // Actual manager requires an independent fresh confirmation after its
    // synchronous ready notification as well as the first successful probe.
    expect(readiness).toHaveLength(3);
    expect(readiness[2].port).toBe(54322);
    expect(manager.getIsRunning()).toBe(false);
    readiness[2].deliver(200);
    await replacement;
    expect(manager.getIsRunning()).toBe(true);
    expect(second.signals).toEqual([]);
    await manager.stop();
  });

  it('rejects a shutdown that exceeds its deadline and retains ownership until cleanup succeeds', async () => {
    const first = new ControlledChild();
    const second = new ControlledChild();
    first.respondsToStop = false;
    // On POSIX, the simulated group ID is outside the native PID integer
    // range. Every call is intercepted and no real signal is ever sent.
    const signals: NodeJS.Signals[] = [];
    let groupAlive = true;
    if (process.platform !== 'win32') {
      const sentinel = 9_000_000_001;
      first.pid = sentinel;
      vi.spyOn(process, 'kill').mockImplementation((pid, signal) => {
        if (pid !== -sentinel) throw Error('Unexpected process identity in controlled tree test');
        if (signal === 0 && !groupAlive) throw Object.assign(Error('Controlled group exited'), { code: 'ESRCH' });
        if (signal === 'SIGTERM' || signal === 'SIGKILL') signals.push(signal);
        return true;
      });
    }
    const recordedSignals = () => first.pid === undefined ? first.signals : signals;
    const { manager, launched } = controlledBoundary([first, second]);
    await ready(manager, first, 54321);
    const shutdown = outcome(manager.stop());
    expect(recordedSignals()).toEqual(['SIGTERM']);
    await vi.advanceTimersByTimeAsync(4999);
    expect(recordedSignals()).toEqual(['SIGTERM']);
    await vi.advanceTimersByTimeAsync(1);
    expect(recordedSignals()).toEqual(['SIGTERM', 'SIGKILL']);
    await vi.advanceTimersByTimeAsync(3000);
    expect(await shutdown).toMatchObject({ resolved: false, error: expect.objectContaining({ message: 'The Python backend process tree did not stop within 8 seconds' }) });
    expect(manager.getIsRunning()).toBe(false);
    expect(manager.getPort()).toBe(DEFAULT_BACKEND_PORT);

    // The failed cleanup must not relinquish an owned process or allow a
    // second backend to replace it until its own termination is confirmed.
    const retry = manager.start();
    expect(manager.start()).toBe(retry);
    const retryOutcome = outcome(retry);
    await vi.advanceTimersByTimeAsync(8000);
    expect(await retryOutcome).toMatchObject({ resolved: false, error: expect.objectContaining({ message: 'The Python backend process tree did not stop within 8 seconds' }) });
    expectLaunches(launched, first);
    expect(manager.getIsRunning()).toBe(false);
    expect(recordedSignals()).toEqual(['SIGTERM', 'SIGKILL', 'SIGTERM', 'SIGKILL']);

    const replacement = manager.start();
    expect(manager.start()).toBe(replacement);
    await vi.advanceTimersByTimeAsync(0);
    expectLaunches(launched, first);
    groupAlive = false;
    first.exit('SIGKILL');
    await vi.advanceTimersByTimeAsync(0);
    expectLaunches(launched, first, second);
    second.announce(54322);
    await vi.advanceTimersByTimeAsync(500);
    await replacement;
    expect(manager.getIsRunning()).toBe(true);
    expect(manager.getPort()).toBe(54322);
    expect(second.signals).toEqual([]);
    await manager.stop();
  });

  it.each([
    ['zero', 'BACKEND_PORT:0\n'],
    ['duplicate', 'BACKEND_PORT:54321\nBACKEND_PORT:54322\n'],
  ])('terminates startup on a controlled %s port announcement', async (_kind, message) => {
    const child = new ControlledChild();
    const replacement = new ControlledChild();
    const { manager, readiness, launched } = controlledBoundary([child, replacement]);
    const starting = outcome(manager.start());
    await vi.advanceTimersByTimeAsync(0);
    child.stdout.emit('data', Buffer.from(message));
    await vi.advanceTimersByTimeAsync(500);
    expect(await starting).toMatchObject({ resolved: false, error: expect.objectContaining({ message: 'Python backend announced an invalid or duplicate port' }) });
    expect(child.signals).toContain('SIGTERM');
    expect(manager.getPort()).toBe(DEFAULT_BACKEND_PORT);
    expect(manager.getIsRunning()).toBe(false);
    expect(readiness).toHaveLength(0);
    await expect(manager.issueFileGrant('files/data/xte_gx_test.evt.gz', 'read')).rejects.toThrow(/unavailable until/);
    await ready(manager, replacement, 54323);
    expectLaunches(launched, child, replacement);
    await manager.stop();
  });
});
