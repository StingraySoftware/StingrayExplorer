import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface, type Interface } from 'node:readline';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';
import { apiClient } from '@/api/client';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';

/** The actual loopback modeling service follows the desktop lifecycle. */
export function modelingBackend(module: string) {
  const listeners = new Set<(status: BackendStatus) => void>();
  const status = new BackendStatusStore(next => {
    for (const listener of listeners) listener(next);
  });
  const source: BackendStatusSource = {
    getBackendStatus: async () => status.getSnapshot(),
    onBackendStatus: listener => { listeners.add(listener); return () => listeners.delete(listener); },
  };
  let previousPort: number;
  let control: { output: Interface; send: (action: string) => void } | undefined;
  const lifecycle = new BackendLifecycle({
    publish: transition => status.publish(transition),
    onError: error => { throw error; },
    create() {
      let port = 0;
      let ready = false;
      let stop: (() => Promise<void>) | undefined;
      return {
        async start() {
          const child = spawn('python', ['-B', '-m', module], {
            cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
          });
          const closed = once(child, 'close');
          stop = async () => {
            control = undefined;
            child.stdin.end();
            const [code] = await closed;
            if (code !== 0) throw new Error(`Modeling service ${module} exited with ${code}`);
          };
          const output = createInterface({ input: child.stdout });
          const [line] = await Promise.race([
            once(output, 'line'),
            closed.then(() => { throw new Error(`Modeling service ${module} stopped during startup`); }),
          ]);
          port = Number(line);
          if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error('Invalid loopback port');
          control = { output, send: action => { child.stdin.write(action + '\n'); } };
          await apiClient.setPort(port);
          ready = true;
        },
        async stop() { await stop?.(); ready = false; },
        getIsRunning: () => ready,
        getPort: () => port,
      };
    },
  });
  return {
    source,
    async start() {
      previousPort = await apiClient.getPort();
      await lifecycle.start();
    },
    async nextControlLine() {
      if (!control) throw new Error('Modeling service unavailable');
      const [line] = await once(control.output, 'line');
      return String(line);
    },
    async command(action: string) {
      if (!control) throw new Error('Modeling service unavailable');
      const response = once(control.output, 'line');
      control.send(action);
      const [line] = await response;
      return String(line);
    },
    restart: () => lifecycle.restart(),
    async stop() {
      try { await lifecycle.stop(); }
      finally { await apiClient.setPort(previousPort); }
    },
  };
}
