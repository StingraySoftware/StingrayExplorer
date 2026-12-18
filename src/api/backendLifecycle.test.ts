import { describe, expect, it, vi } from 'vitest';
import { BackendLifecycle } from '../../electron/backendLifecycle';

function deferred() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<void>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function backend(port: number) {
  const launch = deferred();
  return { launch, start: vi.fn(() => launch.promise), stop: vi.fn(async (): Promise<void> => undefined), getPort: () => port, getIsRunning: () => false };
}

describe('managed backend launch ownership', () => {
  it('coalesces starts but explicit restart supersedes a stalled living launch', async () => {
    const first = backend(50001), replacement = backend(50002);
    const create = vi.fn().mockReturnValueOnce(first).mockReturnValueOnce(replacement);
    const publish = vi.fn(), onError = vi.fn();
    const lifecycle = new BackendLifecycle({ create, publish, onError });
    const starting = lifecycle.start();
    expect(lifecycle.start()).toBe(starting);
    await Promise.resolve();
    const restart = lifecycle.restart();
    expect(lifecycle.restart()).toBe(restart);
    await vi.waitFor(() => expect(replacement.start).toHaveBeenCalledOnce());
    expect(first.stop).toHaveBeenCalledOnce();
    expect(lifecycle.getManager()).toBe(replacement);
    first.launch.resolve();
    await starting;
    expect(publish).not.toHaveBeenCalledWith({ phase: 'ready', port: 50001 });
    replacement.launch.resolve();
    await restart;
    expect(publish).toHaveBeenLastCalledWith({ phase: 'ready', port: 50002 });
    expect(onError).not.toHaveBeenCalled();
  });

  it('suppresses a superseded startup error instead of showing a false failure', async () => {
    const first = backend(50001), replacement = backend(50002);
    const publish = vi.fn(), onError = vi.fn();
    const lifecycle = new BackendLifecycle({ create: vi.fn().mockReturnValueOnce(first).mockReturnValueOnce(replacement), publish, onError });
    const initial = lifecycle.start();
    await Promise.resolve();
    const restarted = lifecycle.restart();
    await vi.waitFor(() => expect(replacement.start).toHaveBeenCalledOnce());
    first.launch.reject(new Error('cancelled original import'));
    await initial;
    replacement.launch.resolve();
    await restarted;
    expect(onError).not.toHaveBeenCalled();
    expect(publish.mock.calls.map(([state]) => state.phase)).toEqual(['starting', 'starting', 'ready']);
  });

  it('awaits shutdown and prevents a queued restart from launching after quit', async () => {
    const first = backend(50001), replacement = backend(50002);
    const stopped = deferred();
    first.stop.mockImplementation(() => stopped.promise);
    const create = vi.fn().mockReturnValueOnce(first).mockReturnValueOnce(replacement);
    const publish = vi.fn();
    const lifecycle = new BackendLifecycle({ create, publish, onError: vi.fn() });
    const initial = lifecycle.start();
    await Promise.resolve();
    const restart = lifecycle.restart();
    const quit = lifecycle.stop();
    expect(lifecycle.stop()).toBe(quit);
    expect(publish).toHaveBeenLastCalledWith({ phase: 'stopping' });
    expect(publish).not.toHaveBeenCalledWith({ phase: 'stopped' });
    stopped.resolve();
    first.launch.resolve();
    await Promise.all([initial, restart, quit]);
    expect(create).toHaveBeenCalledOnce();
    expect(lifecycle.getManager()).toBeNull();
    expect(publish.mock.calls.map(([state]) => state.phase)).toEqual([
      'starting', 'starting', 'stopping', 'stopped',
    ]);
    expect(publish).toHaveBeenLastCalledWith({ phase: 'stopped' });
  });

  it('retains failed shutdown ownership for retry', async () => {
    const first = backend(50001);
    first.stop.mockRejectedValueOnce(new Error('process tree remained alive'));
    const lifecycle = new BackendLifecycle({ create: () => first, publish: vi.fn(), onError: vi.fn() });
    const initial = lifecycle.start();
    await Promise.resolve();
    await expect(lifecycle.stop()).rejects.toThrow('process tree remained alive');
    await lifecycle.stop();
    expect(first.stop).toHaveBeenCalledTimes(2);
    first.launch.resolve();
    await initial;
  });
});
