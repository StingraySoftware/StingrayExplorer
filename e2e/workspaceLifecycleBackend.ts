import { apiClient } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { backendStateFromStatus } from '@/hooks/useBackendStatus';
import type { BackendStatus } from '@/types/backendStatus';
import type { Job } from '@/types/job';
import type { BackendWorkspaceState } from '@/api/workspaceChanges';
import { actualJobBackend } from './jobStreamBackend';

export function workspaceLifecycleBackend() {
  const backend = actualJobBackend('tests.serve_workspace_lifecycle');
  let unsubscribe: (() => void) | undefined;
  const observe = (status: BackendStatus) => {
    const next = backendStateFromStatus(status);
    publishBackendEpoch(next.generation, next.isReady);
  };
  return {
    ...backend,
    async start() { unsubscribe = backend.source.onBackendStatus(observe); await backend.start(); },
    async stop() { try { await backend.stop(); } finally { unsubscribe?.(); publishBackendEpoch(null, true); } },
    async hold(method: 'GET' | 'POST' | 'DELETE', path: string, part: 'before' | 'headers' | 'body' = 'headers') {
      await backend.command('arm', { method, path, part });
      return {
        wait: () => backend.command('wait-held'),
        release: () => backend.command('release'),
      };
    },
    async load(name: string, paused = false) { return backend.command<Job>('load', { name, paused }); },
    status: () => apiClient.get<BackendWorkspaceState>('/api/projects/status'),
    identity: (name = 'm82') => backend.command<string>('identity', { name }),
    requests: () => backend.command<Array<{ path: string; query: string; method: string; accept: string | null }>>('requests'),
    readSelection: () => backend.command<{ file_path: string; file_grant: string }>('read-selection'),
    saveSelection: () => backend.command<{ path: string; grant: string }>('save-selection'),
  };
}
