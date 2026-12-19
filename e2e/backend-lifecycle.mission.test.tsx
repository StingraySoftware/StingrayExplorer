import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { expect, it } from 'vitest';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore, type BackendStatusTransition } from '../electron/backendStatus';
import { deferred } from './analysisLifecycleSupport';

interface LaunchPlan {
  holdStartup?: boolean;
  holdShutdown?: boolean;
  checkAfterReleasedStartup?: boolean;
  shortFirstShutdownDeadline?: boolean;
}

/** A genuine child process whose launch/shutdown delivery can be delayed. */
function managedProcess(plan: LaunchPlan = {}) {
  const started = deferred<void>();
  const stopping = deferred<void>();
  const startup = deferred<void>();
  const shutdown = deferred<void>();
  let child: ChildProcessWithoutNullStreams | undefined;
  let closed: Promise<unknown[]> | undefined;
  let port = 0;
  let starts = 0;
  let stops = 0;
  let running = false;
  let startupFailure: unknown;
  const process = {
    started: started.promise,
    stopping: stopping.promise,
    releaseStartup: () => startup.resolve(),
    releaseShutdown: () => shutdown.resolve(),
    get starts() { return starts; },
    get stops() { return stops; },
    get startupFailure() { return startupFailure; },
    getPort: () => port,
    getIsRunning: () => running,
    async start() {
      starts++;
      child = spawn('python', ['-B', '-m', 'tests.serve_workspace_lifecycle', '0'], { cwd: 'python-backend', stdio: 'pipe' });
      // Forward diagnostics while keeping the real control protocol separate.
      child.stderr.pipe(globalThis.process.stderr, { end: false });
      closed = once(child, 'close');
      const output = createInterface({ input: child.stdout });
      const [line] = await Promise.race([
        once(output, 'line'),
        closed.then(() => { throw new Error('Backend stopped before its handshake'); }),
      ]);
      port = Number(line);
      expect(port).toBeGreaterThan(0);
      expect(port).toBeLessThan(65536);
      running = true;
      const actual = await fetch(`http://127.0.0.1:${port}/api/data/`);
      expect((await actual.json()).success).toBe(true);
      started.resolve();
      if (plan.holdStartup) await startup.promise;
      if (plan.checkAfterReleasedStartup) {
        // If this genuine process was superseded, its socket is now closed.
        try {
          const check = await fetch(`http://127.0.0.1:${port}/api/data/`);
          await check.json();
        } catch (error) {
          startupFailure = error;
          throw error;
        }
      }
    },
    async stop() {
      stops++;
      stopping.resolve();
      if (!child || !closed) return;
      if (plan.holdShutdown) await shutdown.promise;
      if (!child.stdin.writableEnded) child.stdin.end();
      if (plan.shortFirstShutdownDeadline && stops === 1) {
        // Try a genuinely insufficient wait budget while this actual process
        // is still retiring. The second lifecycle stop must await its exit.
        await Promise.race([closed, new Promise<never>((_, reject) => setTimeout(() => reject(new Error('Process shutdown deadline elapsed')), 0))]);
      } else {
        const [code] = await closed;
        expect(code).toBe(0);
      }
      running = false;
    },
    async cleanup() {
      startup.resolve(); shutdown.resolve();
      if (child && closed) {
        if (!child.stdin.writableEnded) child.stdin.end();
        await closed;
      }
    },
  };
  return process;
}

function launchHarness(...plans: LaunchPlan[]) {
  const managers = plans.map(managedProcess);
  const transitions: BackendStatusTransition[] = [];
  const errors: unknown[] = [];
  const status = new BackendStatusStore(() => undefined);
  let created = 0;
  const lifecycle = new BackendLifecycle({
    create: () => managers[created++],
    publish: transition => { transitions.push(transition); status.publish(transition); },
    onError: error => errors.push(error),
  });
  return { managers, transitions, errors, lifecycle, status, get created() { return created; },
    async cleanup() { for (const manager of managers) await manager.cleanup(); },
  };
}

it('coalesces starts and replaces a living process with delayed readiness', async () => {
  const harness = launchHarness({ holdStartup: true }, { holdStartup: true });
  const { lifecycle, managers: [first, replacement], transitions, errors } = harness;
  try {
    const beginning = lifecycle.start();
    expect(lifecycle.start()).toBe(beginning);
    await first.started;
    const restart = lifecycle.restart();
    expect(lifecycle.restart()).toBe(restart);
    await replacement.started;
    expect(first.stops).toBe(1);
    expect(lifecycle.getManager()).toBe(replacement);
    first.releaseStartup(); await beginning;
    expect(transitions).not.toContainEqual({ phase: 'ready', port: first.getPort() });
    replacement.releaseStartup(); await restart;
    expect(transitions.at(-1)).toEqual({ phase: 'ready', port: replacement.getPort() });
    expect(errors).toEqual([]);
    await lifecycle.stop();
  } finally { await harness.cleanup(); }
}, 65000);

it('suppresses an actual startup socket error after an explicit replacement', async () => {
  const harness = launchHarness({ holdStartup: true, checkAfterReleasedStartup: true }, { holdStartup: true });
  const { lifecycle, managers: [first, replacement], transitions, errors } = harness;
  try {
    const initial = lifecycle.start(); await first.started;
    const restart = lifecycle.restart(); await replacement.started;
    expect(first.getPort()).not.toBe(replacement.getPort());
    first.releaseStartup(); await initial;
    expect(first.startupFailure).toBeInstanceOf(Error);
    replacement.releaseStartup(); await restart;
    expect(errors).toEqual([]);
    expect(transitions.map(state => state.phase)).toEqual(['starting', 'starting', 'ready']);
    await lifecycle.stop();
  } finally { await harness.cleanup(); }
}, 65000);

it('waits for the actual process to stop and supersedes a queued restart on quit', async () => {
  const harness = launchHarness({ holdStartup: true, holdShutdown: true }, {});
  const { lifecycle, managers: [first], transitions } = harness;
  try {
    const initial = lifecycle.start(); await first.started;
    const restart = lifecycle.restart(); await first.stopping;
    const quit = lifecycle.stop();
    expect(lifecycle.stop()).toBe(quit);
    expect(transitions.at(-1)).toEqual({ phase: 'stopping' });
    expect(transitions).not.toContainEqual({ phase: 'stopped' });
    expect((await fetch(`http://127.0.0.1:${first.getPort()}/api/data/`)).ok).toBe(true);
    first.releaseShutdown(); first.releaseStartup();
    await Promise.all([initial, restart, quit]);
    expect(harness.created).toBe(1);
    expect(lifecycle.getManager()).toBeNull();
    expect(transitions.map(state => state.phase)).toEqual(['starting', 'starting', 'stopping', 'stopped']);
  } finally { await harness.cleanup(); }
}, 65000);

it('retains actual process shutdown ownership after an insufficient wait deadline', async () => {
  const harness = launchHarness({ holdStartup: true, shortFirstShutdownDeadline: true });
  const { lifecycle, managers: [first] } = harness;
  try {
    const initial = lifecycle.start(); await first.started;
    await expect(lifecycle.stop()).rejects.toThrow('Process shutdown deadline elapsed');
    await lifecycle.stop();
    expect(first.stops).toBe(2);
    first.releaseStartup(); await initial;
    expect(lifecycle.getManager()).toBeNull();
  } finally { await harness.cleanup(); }
}, 65000);
