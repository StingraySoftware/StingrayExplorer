import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from './client';
import { publishBackendEpoch } from './backendEpoch';
import { saveAnalysisProject } from './projectCommands';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from './workspaceSession';
import { getWorkspaceChanges, resetWorkspaceChanges } from './workspaceChanges';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => { resolve = complete; });
  return { promise, resolve };
}

function response(data: unknown) {
  return { ok: true, status: 200, json: async () => ({ success: true, data, message: 'Success', error: null }) };
}

const completedJobs = [{ id: 'completed-analysis', status: 'completed', type: 'analysis' }];
const jobReadPaths = [
  '/api/jobs/?include_completed=true&limit=50',
  '/api/jobs/active',
  '/api/jobs/resources',
  '/api/jobs/completed-analysis',
  '/api/jobs/completed-analysis/partials',
  '/api/jobs/completed-analysis/result',
];

beforeEach(() => {
  publishBackendEpoch(null, true);
  restoreWorkspaceSession();
  resetWorkspaceChanges();
  window.electronAPI = {
    saveGrantedFile: vi.fn().mockResolvedValue({ path: '/snapshot.srproj', grant: 'test-write-grant' }),
  } as unknown as typeof window.electronAPI;
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('read-only job observations and workspace protection', () => {
  it('leaves a clean workspace and its revision unchanged while observing completed jobs', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => response(completedJobs)));
    const before = getWorkspaceChanges();
    for (const path of jobReadPaths) await apiClient.get(path);
    expect(getWorkspaceChanges()).toEqual(before);
  });

  it('does not treat name validation as a pending calculation or a persistent edit', async () => {
    const started = deferred<void>();
    const checked = deferred<ReturnType<typeof response>>();
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => {
      started.resolve();
      return checked.promise;
    }));
    const checking = apiClient.post('/api/jobs/check-name', { name: 'candidate' });
    await started.promise;
    const whileChecking = getWorkspaceChanges();
    checked.resolve(response({ conflict: false }));
    await checking;
    expect(whileChecking).toMatchObject({ dirty: false, pending: false });
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it.each([
    ['POST', '/api/jobs/submit-load'],
    ['POST', '/api/jobs/running-analysis/cancel'],
    ['POST', '/api/data/load'],
    ['POST', '/api/data/derived/filter'],
    ['DELETE', '/api/data/observation'],
  ])('still protects a successful %s mutation at %s', async (method, endpoint) => {
    const started = deferred<void>();
    const finished = deferred<ReturnType<typeof response>>();
    vi.stubGlobal('fetch', vi.fn().mockImplementation(() => {
      started.resolve();
      return finished.promise;
    }));
    const mutation = apiClient.request(endpoint, { method });
    await started.promise;
    const whileRunning = getWorkspaceChanges();
    finished.resolve(response({ id: 'new-work' }));
    await mutation;
    expect(whileRunning).toMatchObject({ dirty: true, pending: true });
    expect(getWorkspaceChanges()).toMatchObject({ dirty: true, pending: false });
    // One pending lease begins/ends and the accepted publication is one edit.
    expect(getWorkspaceChanges().revision).toBe(3);
  });

  it.each(['polls only', 'a real form edit', 'a newer backend publication'] as const)(
    'acknowledges only the actual saved snapshot when job polling overlaps %s', async (arrival) => {
      const receipt = { backend_session_id: 'scientific-session', state_revision: 7 };
      let currentBackendRevision = receipt.state_revision;
      const saveStarted = deferred<void>();
      const saveResponse = deferred<ReturnType<typeof response>>();
      let capturedBody: { workspace: { fields: Record<string, unknown> } } | undefined;
      vi.stubGlobal('fetch', vi.fn().mockImplementation(async (url: string, options?: RequestInit) => {
        const endpoint = new URL(url).pathname;
        if (endpoint === '/api/projects/status') {
          return response({ ...receipt, state_revision: currentBackendRevision, has_data: true, counts: { spectra: 1 }, active_jobs: 0 });
        }
        if (endpoint === '/api/projects/save' && options?.method === 'POST') {
          capturedBody = JSON.parse(options.body as string);
          saveStarted.resolve();
          return saveResponse.promise;
        }
        return response(completedJobs);
      }));
      setWorkspaceFields({ draft: '24' });
      const saving = saveAnalysisProject();
      await saveStarted.promise;
      const beforePolling = getWorkspaceChanges();
      for (const path of jobReadPaths) await apiClient.get(path);
      const afterPolling = getWorkspaceChanges();
      if (arrival === 'a real form edit') setWorkspaceFields({ draft: '25' });
      if (arrival === 'a newer backend publication') currentBackendRevision += 1;
      saveResponse.resolve(response(receipt));
      const saved = await saving;

      expect(afterPolling.revision).toBe(beforePolling.revision);
      expect(capturedBody?.workspace.fields).toEqual({ draft: '24' });
      expect(saved).toMatchObject({ status: 'saved', fullySaved: arrival === 'polls only' });
      expect(getWorkspaceChanges()).toMatchObject({ dirty: arrival !== 'polls only', busy: false, pending: false });
      expect(workspaceSession().fields).toEqual({ draft: arrival === 'a real form edit' ? '25' : '24' });
    }
  );
});
