import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { once } from 'node:events';
import { createInterface, type Interface } from 'node:readline';
import { apiClient } from '@/api/client';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';

/** A genuine isolated local backend. The parent pipe alone can hold a real response. */
export function measuredStatisticsBackend(mode: 'statistics' | 'colors') {
  const listeners = new Set<(status: BackendStatus) => void>();
  const status = new BackendStatusStore(next => { for (const listener of listeners) listener(next); });
  const source: BackendStatusSource = {
    getBackendStatus: async () => status.getSnapshot(),
    onBackendStatus: listener => { listeners.add(listener); return () => listeners.delete(listener); },
  };
  let previous: number;
  let child: ChildProcessWithoutNullStreams | null = null;
  let lines: Interface | null = null;
  const lifecycle = new BackendLifecycle({
    publish: transition => status.publish(transition),
    onError: error => { throw error; },
    create() {
      let port = 0;
      let ready = false;
      let closed: Promise<unknown[]>;
      return {
        async start() {
          child = spawn('python', ['-B', '-m', 'tests.serve_statistics_forms', mode], { cwd: 'python-backend', stdio: 'pipe' });
          child.stderr.pipe(process.stderr);
          closed = once(child, 'close');
          lines = createInterface({ input: child.stdout });
          const [line] = await Promise.race([once(lines, 'line'), closed.then(() => { throw new Error('Measured statistic worker failed to start'); })]);
          port = Number(line);
          if (!Number.isInteger(port) || port <= 0 || port > 65535) throw new Error('Invalid loopback handshake');
          await apiClient.setPort(port);
          ready = true;
        },
        async stop() { child?.stdin.end(); if ((await closed)[0] !== 0) throw new Error('Measured statistics process failed'); },
        getIsRunning: () => ready,
        getPort: () => port,
      };
    },
  });
  function waitForLine(expected: string | RegExp): Promise<string> {
    return new Promise((resolve, reject) => {
      const output = lines;
      if (!output) { reject(new Error('Measured statistics service is unavailable')); return; }
      const listener = (line: string) => {
        if (typeof expected === 'string' ? line === expected : expected.test(line)) { cleanup(); resolve(line); }
      };
      const timer = setTimeout(() => { cleanup(); reject(new Error(`Missing response: ${expected}`)); }, 30_000);
      function cleanup() { clearTimeout(timer); output!.off('line', listener); }
      output.on('line', listener);
    });
  }
  return {
    source,
    async start() { previous = await apiClient.getPort(); await lifecycle.start(); },
    async stop() { try { await lifecycle.stop(); } finally { await apiClient.setPort(previous); } },
    waitForLine,
    async command(command: string, expected?: string | RegExp) {
      const response = expected === undefined ? undefined : waitForLine(expected);
      child?.stdin.write(`${command}\n`);
      return response;
    },
  };
}
