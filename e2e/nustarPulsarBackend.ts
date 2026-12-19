import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';
import { apiClient } from '@/api/client';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';

/** Real, isolated worker service for the measured pulsar renderer workflows. */
export function nustarPulsarBackend() {
  const listeners = new Set<(status: BackendStatus) => void>();
  const status = new BackendStatusStore(next => {
    for (const listener of listeners) listener(next);
  });
  const source: BackendStatusSource = {
    getBackendStatus: async () => status.getSnapshot(),
    onBackendStatus: listener => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
  let previous: number;
  let lastPort = 0;
  const lifecycle = new BackendLifecycle({
    publish: transition => status.publish(transition),
    onError: error => { throw error; },
    create() {
      let port = 0;
      let ready = false;
      let close: (() => Promise<void>) | undefined;
      return {
        async start() {
          const process = spawn('python', ['-B', '-m', 'tests.serve_nustar_pulsar_forms', String(lastPort)], {
            cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
          });
          const closed = once(process, 'close');
          close = async () => {
            process.stdin.end();
            const [code] = await closed;
            if (code !== 0) throw new Error(`NuSTAR pulsar service exited with ${code}`);
          };
          const output = createInterface({ input: process.stdout });
          const [line] = await Promise.race([
            once(output, 'line'),
            closed.then(() => { throw new Error('NuSTAR pulsar service stopped before startup'); }),
          ]);
          port = Number(line);
          if (!Number.isInteger(port) || port <= 0 || port > 65535 || (lastPort && port !== lastPort)) throw new Error('Invalid pulsar backend handshake');
          lastPort = port;
          await apiClient.setPort(port);
          ready = true;
        },
        async stop() { await close?.(); },
        getIsRunning: () => ready,
        getPort: () => port,
      };
    },
  });
  return {
    source,
    async start() {
      previous = await apiClient.getPort();
      await lifecycle.start();
    },
    restart: () => lifecycle.restart(),
    async stop() {
      try {
        await lifecycle.stop();
      } finally {
        await apiClient.setPort(previous);
      }
    },
  };
}
