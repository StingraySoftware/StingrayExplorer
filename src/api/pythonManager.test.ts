import { EventEmitter } from 'node:events';
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  request: vi.fn(),
  spawn: vi.fn(),
  isPackaged: false,
}));

vi.mock('electron', () => ({
  app: {
    get isPackaged() { return mocks.isPackaged; },
    getAppPath: () => '/test-app',
    getVersion: () => '9.8.7',
  },
}));
vi.mock('child_process', () => ({
  default: { spawn: mocks.spawn },
  spawn: mocks.spawn,
}));
vi.mock('http', () => ({
  default: { request: mocks.request },
  request: mocks.request,
}));

import {
  DEFAULT_BACKEND_PORT,
  parseBackendPortAnnouncement,
  pixiPythonExecutable,
  PythonManager,
  PythonStartupCancelledError,
} from '../../electron/pythonManager';

const originalResourcesPath = Object.getOwnPropertyDescriptor(process, 'resourcesPath');
const temporaryDirectories: string[] = [];

class FakeChild extends EventEmitter {
  readonly stdout = new EventEmitter();
  readonly stderr = new EventEmitter();
  readonly kill = vi.fn((signal?: string) => {
    queueMicrotask(() => this.emit('exit', null, signal ?? 'SIGTERM'));
    return true;
  });
}

function installHttpResponses(statusFor: (options: { port?: number; path?: string }) => number) {
  mocks.request.mockImplementation((options: { port?: number; path?: string }, callback) => {
    const request = new EventEmitter() as EventEmitter & {
      end: () => void;
      destroy: () => void;
    };
    request.end = () => {
      queueMicrotask(() => {
        const response = new EventEmitter() as EventEmitter & {
          statusCode: number;
          resume: () => void;
        };
        response.statusCode = statusFor(options);
        response.resume = () => undefined;
        callback(response);
      });
    };
    request.destroy = () => undefined;
    return request;
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.unstubAllEnvs();
  mocks.isPackaged = false;
  if (originalResourcesPath) Object.defineProperty(process, 'resourcesPath', originalResourcesPath);
  else Reflect.deleteProperty(process, 'resourcesPath');
  for (const directory of temporaryDirectories.splice(0)) rmSync(directory, { recursive: true, force: true });
});

describe('PythonManager packaged launch isolation', () => {
  function resourcesDirectory(): string {
    const directory = mkdtempSync(path.join(tmpdir(), 'stingray-packaged-runtime-'));
    temporaryDirectories.push(directory);
    Object.defineProperty(process, 'resourcesPath', { configurable: true, value: directory });
    return directory;
  }

  it('uses only the shipped onedir executable even with inherited development settings', async () => {
    mocks.isPackaged = true;
    vi.stubEnv('NODE_ENV', 'development');
    vi.stubEnv('ELECTRON_RENDERER_URL', 'http://127.0.0.1:1/foreign-renderer');
    const resources = resourcesDirectory();
    const executable = path.join(resources, 'python-backend', process.platform === 'win32' ? 'stingray-backend.exe' : 'stingray-backend');
    mkdirSync(path.dirname(executable));
    writeFileSync(executable, 'test-owned executable placeholder', { mode: 0o700 });
    const child = new FakeChild();
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn.mockImplementation(() => {
      queueMicrotask(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
      return child;
    });
    const manager = new PythonManager();
    await manager.start();
    expect(mocks.spawn).toHaveBeenCalledOnce();
    const [command, args, options] = mocks.spawn.mock.calls[0];
    expect(command).toBe(executable);
    expect(args).toEqual([]);
    expect(options.cwd).toBeUndefined();
    await manager.stop();
  });

  it('refuses a missing bundled backend instead of falling back to Pixi or system Python', async () => {
    mocks.isPackaged = true;
    vi.stubEnv('NODE_ENV', 'development');
    resourcesDirectory();
    installHttpResponses(() => 404);
    const manager = new PythonManager();
    await expect(manager.start()).rejects.toThrow('bundled scientific backend is missing or is not executable');
    expect(mocks.spawn).not.toHaveBeenCalled();
    expect(manager.getIsRunning()).toBe(false);
  });

  it.skipIf(process.platform === 'win32')('refuses a nonexecutable bundled backend', async () => {
    mocks.isPackaged = true;
    const resources = resourcesDirectory();
    const executable = path.join(resources, 'python-backend', 'stingray-backend');
    mkdirSync(path.dirname(executable));
    writeFileSync(executable, 'not executable');
    chmodSync(executable, 0o600);
    installHttpResponses(() => 404);
    await expect(new PythonManager().start()).rejects.toThrow('bundled scientific backend is missing or is not executable');
    expect(mocks.spawn).not.toHaveBeenCalled();
  });
});

describe('PythonManager cancelled launches and owned process trees', () => {
  it('coalesces overlapping starts into one child launch', async () => {
    const child = new FakeChild();
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn.mockImplementation(() => {
      queueMicrotask(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
      return child;
    });
    const manager = new PythonManager();
    const first = manager.start();
    const second = manager.start();
    expect(second).toBe(first);
    await first;
    expect(mocks.spawn).toHaveBeenCalledOnce();
    expect(mocks.spawn.mock.calls[0][2].detached).toBe(process.platform !== 'win32');
    // No console window opens beside the app on Windows.
    expect(mocks.spawn.mock.calls[0][2].windowsHide).toBe(true);
    await manager.stop();
  });

  it('cancels preflight without spawning a child after stop', async () => {
    const destroy = vi.fn();
    mocks.request.mockImplementation(() => {
      const request = new EventEmitter();
      return Object.assign(request, { end: () => undefined, destroy });
    });
    const manager = new PythonManager();
    const started = manager.start();
    const cancelled = expect(started).rejects.toBeInstanceOf(PythonStartupCancelledError);
    await Promise.resolve();
    await manager.stop();
    await cancelled;
    expect(destroy).toHaveBeenCalledOnce();
    expect(mocks.spawn).not.toHaveBeenCalled();
    expect(manager.getIsRunning()).toBe(false);
  });

  it('can retry after a failed spawn without waiting for a nonexistent process tree', async () => {
    const failed = new FakeChild();
    const ready = new FakeChild();
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn
      .mockImplementationOnce(() => {
        queueMicrotask(() => failed.emit('error', new Error('interpreter unavailable')));
        return failed;
      })
      .mockImplementationOnce(() => {
        queueMicrotask(() => ready.stdout.emit('data', Buffer.from('BACKEND_PORT:54322\n')));
        return ready;
      });
    const manager = new PythonManager();
    await expect(manager.start()).rejects.toThrow('interpreter unavailable');
    await manager.start();
    expect(manager.getPort()).toBe(54322);
    expect(ready.kill).not.toHaveBeenCalled();
    await manager.stop();
  });

  it('rejects a root exit between the readiness response and startup completion', async () => {
    const child = new FakeChild();
    mocks.request.mockImplementation((options, callback) => Object.assign(new EventEmitter(), {
      destroy: vi.fn(),
      end: () => queueMicrotask(() => {
        callback(Object.assign(new EventEmitter(), {
          statusCode: options.path === '/health' ? 404 : 200,
          resume: () => undefined,
        }));
        if (options.path === '/api/status') queueMicrotask(() => child.emit('exit', 1, null));
      }),
    }));
    mocks.spawn.mockImplementation(() => {
      queueMicrotask(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
      return child;
    });
    const manager = new PythonManager();
    await expect(manager.start()).rejects.toThrow('exited before becoming ready');
    expect(manager.getIsRunning()).toBe(false);
    expect(manager.getPort()).toBe(DEFAULT_BACKEND_PORT);
  });

  it('cancels a living startup and ignores its later output after replacement', async () => {
    const firstChild = new FakeChild();
    const secondChild = new FakeChild();
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn
      .mockImplementationOnce(() => firstChild)
      .mockImplementationOnce(() => {
        queueMicrotask(() => secondChild.stdout.emit('data', Buffer.from('BACKEND_PORT:54322\n')));
        return secondChild;
      });
    const manager = new PythonManager();
    const started = manager.start();
    const cancelled = expect(started).rejects.toBeInstanceOf(PythonStartupCancelledError);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mocks.spawn).toHaveBeenCalledOnce();
    await manager.stop();
    await cancelled;
    const replacement = manager.start();
    firstChild.stdout.emit('data', Buffer.from('BACKEND_PORT:65432\n'));
    firstChild.emit('error', new Error('late old child error'));
    await replacement;
    expect(manager.getPort()).toBe(54322);
    expect(manager.getIsRunning()).toBe(true);
    expect(secondChild.kill).not.toHaveBeenCalled();
    await manager.stop();
  });

  it('aborts an outstanding authenticated probe so an old success cannot authorize a new child', async () => {
    const firstChild = new FakeChild();
    const secondChild = new FakeChild();
    let oldCallback!: (response: EventEmitter & { statusCode: number; resume: () => void }) => void;
    let probeStarted!: () => void;
    const oldProbe = new Promise<void>((resolve) => { probeStarted = resolve; });
    const oldDestroy = vi.fn();
    mocks.request.mockImplementation((options, callback) => {
      const request = new EventEmitter();
      const old = options.path === '/api/status' && options.port === 54321;
      return Object.assign(request, {
        destroy: old ? oldDestroy : vi.fn(),
        end: () => {
          if (old) {
            oldCallback = callback;
            probeStarted();
          } else {
            queueMicrotask(() => callback(Object.assign(new EventEmitter(), {
              statusCode: options.path === '/health' ? 404 : 200,
              resume: () => undefined,
            })));
          }
        },
      });
    });
    mocks.spawn
      .mockImplementationOnce(() => {
        queueMicrotask(() => firstChild.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
        return firstChild;
      })
      .mockImplementationOnce(() => {
        queueMicrotask(() => secondChild.stdout.emit('data', Buffer.from('BACKEND_PORT:54322\n')));
        return secondChild;
      });
    const manager = new PythonManager();
    const started = manager.start();
    const cancelled = expect(started).rejects.toBeInstanceOf(PythonStartupCancelledError);
    await oldProbe;
    await manager.stop();
    await cancelled;
    await manager.start();
    oldCallback(Object.assign(new EventEmitter(), { statusCode: 200, resume: () => undefined }));
    expect(oldDestroy).toHaveBeenCalledOnce();
    expect(manager.getPort()).toBe(54322);
    expect(manager.getIsRunning()).toBe(true);
    expect(secondChild.kill).not.toHaveBeenCalled();
    await manager.stop();
  });

  it.skipIf(process.platform === 'win32')('kills surviving workers even when the root exits first', async () => {
    const child = Object.assign(new FakeChild(), { pid: 43210 });
    let groupAlive = true;
    const signals = vi.spyOn(process, 'kill').mockImplementation((_pid, signal) => {
      if (signal === 0) {
        if (!groupAlive) throw Object.assign(new Error('gone'), { code: 'ESRCH' });
      } else if (signal === 'SIGTERM') {
        queueMicrotask(() => child.emit('exit', 0, null));
      } else if (signal === 'SIGKILL') {
        groupAlive = false;
      }
      return true;
    });
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn.mockImplementation(() => {
      queueMicrotask(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
      return child;
    });
    const manager = new PythonManager();
    await manager.start();
    await manager.stop();
    expect(signals).toHaveBeenCalledWith(-43210, 'SIGTERM');
    expect(signals).toHaveBeenCalledWith(-43210, 'SIGKILL');
    expect(groupAlive).toBe(false);
    expect(manager.getIsRunning()).toBe(false);
  });

  it.skipIf(process.platform === 'win32')('retains and cleans the owned worker group after an unexpected root exit', async () => {
    const child = Object.assign(new FakeChild(), { pid: 43210 });
    let groupAlive = true;
    const signals = vi.spyOn(process, 'kill').mockImplementation((_pid, signal) => {
      if (signal === 0 && !groupAlive) throw Object.assign(new Error('gone'), { code: 'ESRCH' });
      if (signal === 'SIGTERM') groupAlive = false;
      return true;
    });
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn.mockImplementation(() => {
      queueMicrotask(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
      return child;
    });
    const manager = new PythonManager();
    await manager.start();
    child.emit('exit', 137, null);
    await manager.stop();
    expect(signals).toHaveBeenCalledWith(-43210, 'SIGTERM');
    expect(groupAlive).toBe(false);
    expect(manager.getIsRunning()).toBe(false);
  });

  it.skipIf(process.platform === 'win32')('shares bounded shutdown and never targets a replacement with old timers', async () => {
    vi.useFakeTimers();
    const firstChild = Object.assign(new FakeChild(), { pid: 43210 });
    const secondChild = new FakeChild();
    let groupAlive = true;
    const signals = vi.spyOn(process, 'kill').mockImplementation((pid, signal) => {
      expect(pid).toBe(-43210);
      if (signal === 0 && !groupAlive) throw Object.assign(new Error('gone'), { code: 'ESRCH' });
      if (signal === 'SIGKILL') {
        groupAlive = false;
        queueMicrotask(() => firstChild.emit('exit', null, 'SIGKILL'));
      }
      return true;
    });
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn
      .mockImplementationOnce(() => {
        queueMicrotask(() => firstChild.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
        return firstChild;
      })
      .mockImplementationOnce(() => {
        queueMicrotask(() => secondChild.stdout.emit('data', Buffer.from('BACKEND_PORT:54322\n')));
        return secondChild;
      });
    const manager = new PythonManager();
    const started = manager.start();
    await vi.advanceTimersByTimeAsync(500);
    await started;
    const stopping = manager.stop();
    expect(manager.stop()).toBe(stopping);
    const replacement = manager.start();
    await vi.advanceTimersByTimeAsync(4999);
    expect(mocks.spawn).toHaveBeenCalledOnce();
    expect(signals).not.toHaveBeenCalledWith(-43210, 'SIGKILL');
    await vi.advanceTimersByTimeAsync(501);
    await stopping;
    await replacement;
    expect(manager.getPort()).toBe(54322);
    await vi.advanceTimersByTimeAsync(8000);
    expect(secondChild.kill).not.toHaveBeenCalled();
    await manager.stop();
  });

  it.skipIf(process.platform === 'win32')('rejects within the shutdown deadline if the owned tree cannot terminate', async () => {
    vi.useFakeTimers();
    const child = Object.assign(new FakeChild(), { pid: 43210 });
    const signals = vi.spyOn(process, 'kill').mockReturnValue(true);
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn.mockImplementation(() => {
      queueMicrotask(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
      return child;
    });
    const manager = new PythonManager();
    const started = manager.start();
    await vi.advanceTimersByTimeAsync(500);
    await started;
    const stopped = expect(manager.stop()).rejects.toThrow('did not stop within 8 seconds');
    await vi.advanceTimersByTimeAsync(8000);
    await stopped;
    expect(signals).toHaveBeenCalledWith(-43210, 'SIGKILL');
    expect(manager.getIsRunning()).toBe(false);
  });

  it.skipIf(process.platform === 'win32')('cancels a queued restart when a later stop supersedes it', async () => {
    vi.useFakeTimers();
    const child = Object.assign(new FakeChild(), { pid: 43210 });
    let groupAlive = true;
    vi.spyOn(process, 'kill').mockImplementation((_pid, signal) => {
      if (signal === 0 && !groupAlive) throw Object.assign(new Error('gone'), { code: 'ESRCH' });
      if (signal === 'SIGKILL') {
        groupAlive = false;
        queueMicrotask(() => child.emit('exit', null, 'SIGKILL'));
      }
      return true;
    });
    installHttpResponses((options) => options.path === '/health' ? 404 : 200);
    mocks.spawn.mockImplementation(() => {
      queueMicrotask(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')));
      return child;
    });
    const manager = new PythonManager();
    const started = manager.start();
    await vi.advanceTimersByTimeAsync(500);
    await started;
    const restarting = expect(manager.restart()).rejects.toBeInstanceOf(PythonStartupCancelledError);
    const stopped = manager.stop();
    await vi.advanceTimersByTimeAsync(5000);
    await stopped;
    await restarting;
    expect(mocks.spawn).toHaveBeenCalledOnce();
  });
});

describe('PythonManager backend announcement protocol', () => {
  it.each([
    ['win32', 'C:\\Science workspace', 'C:\\Science workspace\\.pixi\\envs\\default\\python.exe'],
    ['linux', '/science workspace', '/science workspace/.pixi/envs/default/bin/python'],
    ['darwin', '/science workspace', '/science workspace/.pixi/envs/default/bin/python'],
  ] as const)('locates the native Pixi interpreter on %s', (platform, root, expected) => {
    expect(pixiPythonExecutable(root, platform)).toBe(expected);
  });
  it.each([
    ['BACKEND_PORT:1', 1],
    ['BACKEND_PORT:8765', 8765],
    ['BACKEND_PORT:65535', 65535],
  ])('accepts canonical port line %s', (line, expected) => {
    expect(parseBackendPortAnnouncement(line)).toBe(expected);
  });

  it.each([
    'BACKEND_PORT:0',
    'BACKEND_PORT:65536',
    'BACKEND_PORT:+1',
    'BACKEND_PORT:01',
    'BACKEND_PORT:8765 ',
    'BACKEND_PORT:８７６５',
    'BACKEND_PORT:8765:extra',
  ])('rejects malformed port line %s', (line) => {
    expect(parseBackendPortAnnouncement(line)).toBeNull();
  });

  it('does not send credentials to the hostile default port before announcement', async () => {
    const child = new FakeChild();
    installHttpResponses((options) => {
      if (options.path === '/health') return 404;
      if (options.path === '/api/status' && options.port === 54321) return 200;
      throw new Error(`unexpected request ${options.path}:${options.port}`);
    });
    mocks.spawn.mockImplementation(() => {
      setTimeout(() => {
        child.stdout.emit('data', Buffer.from('BACKEND_'));
        child.stdout.emit('data', Buffer.from('PORT:54321\r\n'));
      }, 10);
      return child;
    });

    const manager = new PythonManager();
    const start = manager.start();
    await new Promise((resolve) => setTimeout(resolve, 1));
    expect(manager.getPort()).toBe(DEFAULT_BACKEND_PORT);
    expect(() => manager.getBackendSessionSecret()).toThrow();
    await start;

    const calls = mocks.request.mock.calls.map(([options]) => options as {
      port?: number;
      path?: string;
      headers?: Record<string, string>;
    });
    expect(calls[0]).toMatchObject({ port: DEFAULT_BACKEND_PORT, path: '/health' });
    expect(calls[0].headers).toBeUndefined();
    expect(calls.filter((options) => options.path === '/health')).toHaveLength(1);
    const authenticated = calls.find((options) => options.path === '/api/status');
    expect(authenticated).toMatchObject({ port: 54321 });
    expect(authenticated?.headers).toHaveProperty('X-Stingray-Session');
    expect(manager.getPort()).toBe(54321);
    expect(manager.getIsRunning()).toBe(true);
  });

  it('passes the package.json application version to the backend', async () => {
    const child = new FakeChild();
    installHttpResponses((options) => (options.path === '/health' ? 404 : 200));
    mocks.spawn.mockImplementation(() => {
      setTimeout(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')), 0);
      return child;
    });

    await new PythonManager().start();

    const [, , spawnOptions] = mocks.spawn.mock.calls[0] as [
      string,
      string[],
      { env: Record<string, string> },
    ];
    expect(spawnOptions.env.STINGRAY_EXPLORER_VERSION).toBe('9.8.7');
  });

  it('tells the backend which process to outlive no longer', async () => {
    const child = new FakeChild();
    installHttpResponses((options) => (options.path === '/health' ? 404 : 200));
    mocks.spawn.mockImplementation(() => {
      setTimeout(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')), 0);
      return child;
    });

    await new PythonManager().start();

    const [, , spawnOptions] = mocks.spawn.mock.calls[0] as [
      string,
      string[],
      { env: Record<string, string> },
    ];
    // python-backend/utils/parent_watchdog.py stops the backend when this
    // process is gone, so a crashed or killed app leaves no orphan on the port.
    expect(spawnOptions.env.STINGRAY_PARENT_PID).toBe(String(process.pid));
  });

  it('rejects an external backend on the default port without spawning', async () => {
    installHttpResponses((options) => (options.path === '/health' ? 200 : 500));
    const manager = new PythonManager();

    await expect(manager.start()).rejects.toThrow(
      'Electron did not launch it and cannot authenticate it'
    );
    expect(mocks.spawn).not.toHaveBeenCalled();
    expect(() => manager.getBackendSessionSecret()).toThrow();
  });

  it.each(['BACKEND_PORT:0\n', 'BACKEND_PORT:8765\nBACKEND_PORT:8766\n'])(
    'terminates startup for invalid or duplicate announcements',
    async (output) => {
      const child = new FakeChild();
      installHttpResponses((options) => (options.path === '/health' ? 404 : 500));
      mocks.spawn.mockImplementation(() => {
        setTimeout(() => child.stdout.emit('data', Buffer.from(output)), 0);
        return child;
      });

      const manager = new PythonManager();
      await expect(manager.start()).rejects.toThrow();
      expect(child.kill).toHaveBeenCalled();
      expect(manager.getPort()).toBe(DEFAULT_BACKEND_PORT);
      expect(manager.getIsRunning()).toBe(false);
      expect(() => manager.getBackendSessionSecret()).toThrow();
    }
  );

  it('reports an unexpected child exit after authenticated readiness', async () => {
    const child = new FakeChild();
    const unexpectedExit = vi.fn();
    installHttpResponses((options) => {
      if (options.path === '/health') return 404;
      if (options.path === '/api/status' && options.port === 54321) return 200;
      return 500;
    });
    mocks.spawn.mockImplementation(() => {
      setTimeout(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')), 0);
      return child;
    });

    const manager = new PythonManager();
    manager.setUnexpectedExitCallback(unexpectedExit);
    await manager.start();

    child.emit('exit', 137, null);

    expect(unexpectedExit).toHaveBeenCalledOnce();
    expect(unexpectedExit).toHaveBeenCalledWith({ code: 137, signal: null });
    expect(manager.getIsRunning()).toBe(false);
    expect(manager.getPort()).toBe(DEFAULT_BACKEND_PORT);
  });

  it('does not report a deliberate stop as an unexpected exit', async () => {
    const child = new FakeChild();
    const unexpectedExit = vi.fn();
    installHttpResponses((options) => {
      if (options.path === '/health') return 404;
      if (options.path === '/api/status' && options.port === 54321) return 200;
      return 500;
    });
    mocks.spawn.mockImplementation(() => {
      setTimeout(() => child.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')), 0);
      return child;
    });

    const manager = new PythonManager();
    manager.setUnexpectedExitCallback(unexpectedExit);
    await manager.start();
    await manager.stop();

    expect(unexpectedExit).not.toHaveBeenCalled();
    expect(manager.getIsRunning()).toBe(false);
  });

  it('does not report the expected stop inside restart and reaches ready again', async () => {
    const firstChild = new FakeChild();
    const secondChild = new FakeChild();
    const unexpectedExit = vi.fn();
    installHttpResponses((options) => {
      if (options.path === '/health') return 404;
      if (options.path === '/api/status') return 200;
      return 500;
    });
    mocks.spawn
      .mockImplementationOnce(() => {
        setTimeout(
          () => firstChild.stdout.emit('data', Buffer.from('BACKEND_PORT:54321\n')),
          0
        );
        return firstChild;
      })
      .mockImplementationOnce(() => {
        setTimeout(
          () => secondChild.stdout.emit('data', Buffer.from('BACKEND_PORT:54322\n')),
          0
        );
        return secondChild;
      });

    const manager = new PythonManager();
    manager.setUnexpectedExitCallback(unexpectedExit);
    await manager.start();
    await manager.restart();

    expect(unexpectedExit).not.toHaveBeenCalled();
    expect(manager.getIsRunning()).toBe(true);
    expect(manager.getPort()).toBe(54322);
    await manager.stop();
  });

  it('leaves pre-readiness startup exits to the start rejection path', async () => {
    const child = new FakeChild();
    const unexpectedExit = vi.fn();
    installHttpResponses((options) => (options.path === '/health' ? 404 : 500));
    mocks.spawn.mockImplementation(() => {
      setTimeout(() => child.emit('exit', 1, null), 0);
      return child;
    });

    const manager = new PythonManager();
    manager.setUnexpectedExitCallback(unexpectedExit);

    await expect(manager.start()).rejects.toThrow(
      'Python backend process exited before becoming ready'
    );
    expect(unexpectedExit).not.toHaveBeenCalled();
  });
});
