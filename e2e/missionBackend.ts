import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';
import { apiClient } from '@/api/client';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';

/** Track real loopback launches through the desktop lifecycle and status store. */
export function missionBackend() {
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
  let port = 0;
  let policy: string;
  let previous: number;
  const lifecycle = new BackendLifecycle({
    publish: transition => status.publish(transition),
    onError: error => { throw error; },
    create() {
      let close: (() => Promise<void>) | undefined;
      let ready = false;
      return {
        async start() {
          const backend = spawn('python', ['-B', '-m', 'tests.serve_rxte_forms', String(port)], {
            cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
          });
          const closed = once(backend, 'close');
          close = async () => {
            backend.stdin.end();
            const [code] = await closed;
            if (code !== 0) throw new Error(`RXTE form service exited with ${code}`);
          };
          const output = createInterface({ input: backend.stdout });
          const [line] = await Promise.race([
            once(output, 'line'),
            closed.then(() => {
              ready = false;
              throw new Error('RXTE form service stopped before startup');
            }),
          ]);
          const [address, readerPolicy] = String(line).split(' ');
          const bound = Number(address);
          if (!Number.isInteger(bound) || bound <= 0 || bound > 65535 ||
              (port !== 0 && port !== bound) || !['threshold', 'legacy'].includes(readerPolicy)) {
            throw new Error('Unexpected mission service handshake');
          }
          port = bound;
          policy = readerPolicy;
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
      return policy;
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
