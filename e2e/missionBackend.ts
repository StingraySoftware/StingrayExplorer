import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface, type Interface } from 'node:readline';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';
import { apiClient } from '@/api/client';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';

/** Track real loopback launches through the desktop lifecycle and status store. */
export function missionBackend({ diagnosticCurves = false, dynamicalJobs = false, missionIO = false, crossWorkflows = false, simulatorWorkflows = false, simulatorRaces = false, generalIO = false } = {}) {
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
  let control: { output: Interface; send: (action: string) => void } | undefined;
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
          const args = ['-B', '-m', generalIO ? 'tests.serve_io_forms' : 'tests.serve_rxte_forms', String(port)];
          if (diagnosticCurves) args.push('--diagnostic-curves');
          if (dynamicalJobs) args.push('--dynamical-jobs');
          if (missionIO) args.push('--mission-io');
          if (crossWorkflows) args.push('--cross-workflows');
          if (simulatorWorkflows) args.push('--simulator-workflows');
          if (simulatorRaces) args.push('--simulator-races');
          const backend = spawn('python', args, {
            cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
          });
          const closed = once(backend, 'close');
          close = async () => {
            control = undefined;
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
          control = { output, send: action => { backend.stdin.write(action + '\n'); } };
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
    async holdNext(action: 'white-noise-level' | 'significant-powers' | 'modulation-upper-limit' | 'mission-identify' | 'simulator-generation-result' | 'simulator-recovery-result') {
      const current = control;
      if (!current) throw new Error('Backend is unavailable');
      const armed = once(current.output, 'line');
      current.send(action);
      const [ack] = await armed;
      if (ack !== 'armed ' + action) throw new Error('Unexpected control reply');
      const received = once(current.output, 'line');
      return {
        async wait() {
          const [line] = await received;
          if (line !== 'held ' + action + ' 200') throw new Error('Unexpected response ' + line);
        },
        release() { if (current === control) current.send('release'); },
      };
    },
    async ioCommand<T>(command: {
      action: 'grant' | 'reference' | 'requests' | 'corrupt-file' | 'recover-file' |
        'empty' | 'seed' | 'replace' | 'hold' | 'wait' | 'release' | 'verify-exchange';
      access?: 'read' | 'write';
      name?: string;
      route?: string;
      kind?: 'spectrum' | 'lightcurve' | 'analysis_result';
      format?: 'qdp' | 'xspec' | 'presto';
    }): Promise<T> {
      if (!generalIO || !control) throw new Error('General I/O service is unavailable');
      const current = control;
      const response = once(current.output, 'line');
      current.send(JSON.stringify(command));
      const [line] = await response;
      const data = JSON.parse(String(line)) as { result: T; error?: string };
      if (data.error !== undefined) throw new Error(data.error);
      return data.result;
    },
    async changeMissionWorkspace(action: 'replace-mission-header' | 'clear-mission-workspace') {
      if (!missionIO || !control) throw new Error('Mission I/O service is unavailable');
      const current = control;
      const response = once(current.output, 'line');
      current.send(action);
      const [ack] = await response;
      if (ack !== action + ' done') throw new Error('Unexpected mission workspace response');
    },
    async replaceSimulatorParent() {
      if (!simulatorRaces || !control) throw new Error('Simulator race service is unavailable');
      const current = control;
      const response = once(current.output, 'line');
      current.send('replace-simulator-parent');
      const [ack] = await response;
      if (ack !== 'replace-simulator-parent done') throw new Error('Unexpected simulator workspace response');
    },
    async simulatorSubmissions() {
      if (!simulatorRaces || !control) throw new Error('Simulator race service is unavailable');
      const current = control;
      const response = once(current.output, 'line');
      current.send('count-simulator-submissions');
      const [line] = await response;
      const counts = /^simulator submissions (\d+) (\d+)$/.exec(String(line));
      if (!counts) throw new Error('Unexpected simulator submission count');
      return { generation: Number(counts[1]), recovery: Number(counts[2]) };
    },
    async reserveWorkerMemory() {
      if ((!dynamicalJobs && !simulatorWorkflows) || !control) throw new Error('Worker service is unavailable');
      const current = control;
      const response = once(current.output, 'line');
      current.send('reserve-worker-memory');
      const [ack] = await response;
      if (ack !== 'memory reserved') throw new Error('Could not reserve the worker budget');
      return () => { if (control === current) current.send('release-worker-memory'); };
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
