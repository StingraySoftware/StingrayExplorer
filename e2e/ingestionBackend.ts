import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';
import { apiClient } from '@/api/client';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';
import type { GrantedFileSelection } from '@/components/utilities/GrantedFileField';

type SelectionKey = 'nicer' | 'rxte' | 'shared-first' | 'shared-second' | 'not-curve' | 'scalar' | 'bands' | 'large'
  | 'nicer-bz2' | 'nicer-xz' | 'nicer-zip' | 'nicer-Z' | 'nustar-det3' | 'nustar-det3-alt'
  | 'response-gz' | 'response-bz2' | 'response-xz' | 'response-Z';
type Reply = { id?: number; result?: unknown; error?: string; held?: string; status?: number; port?: number };

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

/** A real loopback ingestion backend, with private genuine mission grants. */
export function ingestionBackend(largeSource?: string) {
  let directory: string;
  let port = 0;
  let previousPort: number;
  let serial = 0;
  const listeners = new Set<(status: BackendStatus) => void>();
  const status = new BackendStatusStore(next => listeners.forEach(listener => listener(next)));
  const source: BackendStatusSource = {
    getBackendStatus: async () => status.getSnapshot(),
    onBackendStatus: listener => { listeners.add(listener); return () => { listeners.delete(listener); }; },
  };
  let send: ((request: Record<string, unknown>) => void) | null = null;
  const replies = new Map<number, ReturnType<typeof deferred<unknown>>>();
  const holds = new Map<string, ReturnType<typeof deferred<number>>>();
  const lifecycle = new BackendLifecycle({
    publish: transition => status.publish(transition),
    onError: error => { throw error; },
    create() {
      let closing: (() => Promise<void>) | undefined;
      let ready = false;
      return {
        async start() {
          const process = spawn('python', [
            '-B', '-m', 'tests.serve_ingestion_mission', String(port), directory,
            ...(largeSource ? [largeSource] : []),
          ], {
            cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
          });
          const closed = once(process, 'close');
          closing = async () => {
            send = null;
            process.stdin.end();
            const [code] = await closed;
            if (code !== 0) throw new Error(`Mission ingestion backend exited with ${code}`);
          };
          const started = deferred<number>();
          const output = createInterface({ input: process.stdout });
          output.on('line', line => {
            const reply = JSON.parse(line) as Reply;
            if (reply.port) started.resolve(reply.port);
            if (reply.held) holds.get(reply.held)?.resolve(reply.status ?? 0);
            if (reply.id !== undefined) {
              const pending = replies.get(reply.id);
              replies.delete(reply.id);
              if (reply.error) pending?.reject(new Error(reply.error));
              else pending?.resolve(reply.result);
            }
          });
          const bound = await Promise.race([started.promise, closed.then(() => {
            throw new Error('Mission ingestion backend closed before startup');
          })]);
          if (port !== 0 && bound !== port) throw new Error('Unexpected changed backend port');
          port = bound;
          await apiClient.setPort(port);
          send = request => { process.stdin.write(JSON.stringify(request) + '\n'); };
          ready = true;
        },
        async stop() { await closing?.(); ready = false; },
        getIsRunning: () => ready,
        getPort: () => port,
      };
    },
  });
  const command = async <T>(action: string, fields: Record<string, unknown> = {}) => {
    if (!send) throw new Error('Mission ingestion backend unavailable');
    const id = ++serial;
    const pending = deferred<unknown>();
    replies.set(id, pending);
    send({ id, action, ...fields });
    return await pending.promise as T;
  };
  return {
    source,
    port: () => port,
    async start() {
      directory = await mkdtemp(join(tmpdir(), 'stingray-ingestion-mission-'));
      previousPort = await apiClient.getPort();
      await lifecycle.start();
    },
    async stop() {
      try { await lifecycle.stop(); }
      finally {
        await apiClient.setPort(previousPort);
        await rm(directory, { recursive: true, force: true });
      }
    },
    restart: () => lifecycle.restart(),
    select: (...keys: SelectionKey[]) => command<GrantedFileSelection[]>('select', { keys }),
    save: () => command<GrantedFileSelection>('save'),
    sizes: () => command<Record<SelectionKey, number>>('sizes'),
    reference: (key: 'scalar' | 'bands') => command<{ time: number[]; counts: number[]; counts_err: number[] }>('reference', { key }),
    verifyExport: () => command<number>('verify-export'),
    verifySlice: (name: string, start: number, count: number) => command<number>('verify-slice', { name, start, count }),
    verifyMissionEvents: (name: string, key: 'rxte' | 'nicer', selection: Record<string, number> = {}) =>
      command<number>('verify-mission-events', { name, key, selection }),
    allowRejectedRemoteAdmission: (response: GrantedFileSelection, wrong: GrantedFileSelection) =>
      command('allow-rejected-remote', { response, wrong }),
    verifyCalibratedResponse: (name: string) => command<number>('verify-calibrated-response', { name }),
    supportsLzw: () => command<boolean>('supports-lzw'),
    counts: () => command<Record<string, number>>('counts'),
    seed: (...keys: ('nicer' | 'rxte')[]) => command('seed', { keys }),
    reset: () => command('reset'),
    async hold(path: string) {
      const token = `hold-${++serial}`;
      const pending = deferred<number>();
      holds.set(token, pending);
      await command('hold', { path, token });
      return {
        async received() { return await pending.promise; },
        async release() { await command('release', { token }); holds.delete(token); },
      };
    },
  };
}

export type { SelectionKey };
