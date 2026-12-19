import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface, type Interface } from 'node:readline';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';
import { apiClient } from '@/api/client';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';

export function actualJobBackend(module = 'tests.serve_rxte_job_stream') {
  const listeners = new Set<(status: BackendStatus) => void>();
  const status = new BackendStatusStore(next => {
    for (const listener of listeners) listener(next);
  });
  const source: BackendStatusSource = {
    getBackendStatus: async () => status.getSnapshot(),
    onBackendStatus: listener => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
  let control: { output: Interface; send: (action: object) => void } | undefined;
  let port = 0;
  let previous: number;
  let exitOutsideLifecycle: (() => Promise<void>) | undefined;
  let stopDelay: Promise<void> | undefined;
  const lifecycle = new BackendLifecycle({
    publish: transition => status.publish(transition),
    onError: error => { throw error; },
    create() {
      let close: (() => Promise<void>) | undefined;
      let ready = false;
      return {
        async start() {
          const backend = spawn('python', ['-B', '-m', module, String(port)], {
            cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
          });
          const closed = once(backend, 'close');
          close = async () => {
            if (stopDelay) await stopDelay;
            control = undefined;
            exitOutsideLifecycle = undefined;
            if (!backend.stdin.writableEnded) backend.stdin.end();
            const [code] = await closed;
            if (code !== 0) throw new Error(`Job stream backend exited with ${code}`);
          };
          const output = createInterface({ input: backend.stdout });
          const [line] = await Promise.race([
            once(output, 'line'),
            closed.then(() => { throw new Error('Job stream service stopped before startup'); }),
          ]);
          const bound = Number(line);
          if (!Number.isInteger(bound) || bound <= 0 || bound > 65535 || (port !== 0 && port !== bound)) {
            throw new Error('Invalid loopback job backend handshake');
          }
          port = bound;
          control = { output, send: action => { backend.stdin.write(JSON.stringify(action) + '\n'); } };
          exitOutsideLifecycle = async () => {
            // End the actual control pipe without going through lifecycle.stop.
            // Publish the real process exit as the desktop's unexpected-exit
            // callback does, keeping its generation until a restart.
            backend.stdin.end();
            const [code, signal] = await closed;
            control = undefined;
            ready = false;
            status.publish({ phase: 'error', error: `Backend exited (${signal ?? code})` });
          };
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
    async start() { previous = await apiClient.getPort(); await lifecycle.start(); },
    async stop() {
      try { await lifecycle.stop(); } finally { await apiClient.setPort(previous); }
    },
    restart: () => lifecycle.restart(),
    holdNextStop() {
      if (stopDelay) throw new Error('Already holding process shutdown');
      let release!: () => void;
      stopDelay = new Promise<void>(resolve => { release = resolve; });
      return () => { stopDelay = undefined; release(); };
    },
    async exitUnexpectedly() {
      if (!exitOutsideLifecycle) throw new Error('Backend is unavailable');
      await exitOutsideLifecycle();
    },
    getPort: () => port,
    async command<T>(action: string, fields: Record<string, unknown> = {}): Promise<T> {
      const current = control;
      if (!current) throw new Error('Backend is unavailable');
      const reply = once(current.output, 'line');
      current.send({ action, ...fields });
      const [line] = await reply;
      return JSON.parse(String(line)) as T;
    },
  };
}

