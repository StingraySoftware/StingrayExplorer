import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { apiClient, type ApiResponse } from './client';
import { captureBackendEpoch, publishBackendEpoch } from './backendEpoch';
import { rememberAnalysis, restoreAnalyses, restoredAnalysis, savedAnalyses } from './projectResults';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from './workspaceSession';
import {
  beginWorkspaceRequest, captureWorkspaceRevision, getWorkspaceChanges,
  markWorkspaceChanged, observeBackendWorkspace, resetWorkspaceChanges,
} from './workspaceChanges';
import {
  openAnalysisProject, registerProjectOpenConfirmation, saveAnalysisProject,
} from './projectCommands';

vi.mock('./client', () => ({ apiClient: { get: vi.fn(), post: vi.fn() } }));

const receipt = { backend_session_id: 'session-one', state_revision: 0 };
const record = {
  result: { name: 'stored', result_id: 'immutable-id', power: [2, 3], warnings: ['Saved warning.'] },
  resultInputs: { dt: 0.25 },
  resultIdentity: { resultId: 'immutable-id', backendGeneration: null, backendSessionId: 'historical-session', completedAt: 'original-time' },
  warnings: ['Envelope warning.'], stale: false,
};

function ok<T>(data: T, message = 'Project saved'): ApiResponse<T> {
  return { success: true, data, message, error: null };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((yes) => { resolve = yes; });
  return { promise, resolve };
}

beforeEach(() => {
  publishBackendEpoch(null, true);
  restoreAnalyses({});
  restoreWorkspaceSession();
  resetWorkspaceChanges();
  vi.mocked(apiClient.post).mockReset();
  vi.mocked(apiClient.get).mockReset().mockResolvedValue(ok({ ...receipt, has_data: false, counts: {}, active_jobs: 0 }));
  window.electronAPI = {
    saveGrantedFile: vi.fn().mockResolvedValue({ path: '/analysis.srproj', grant: 'write-grant' }),
    openGrantedFile: vi.fn().mockResolvedValue([{ path: '/analysis.srproj', grant: 'read-grant' }]),
  } as unknown as typeof window.electronAPI;
});

describe('shared project snapshot saving', () => {
  it('coalesces header/menu saves and captures results, warnings and unsent drafts once', async () => {
    rememberAnalysis('Power Spectrum', record);
    setWorkspaceFields({ draft: 'unfinished-value' });
    const pending = deferred<ApiResponse<typeof receipt>>();
    vi.mocked(apiClient.post).mockReturnValueOnce(pending.promise);
    const first = saveAnalysisProject();
    const second = saveAnalysisProject();
    expect(second).toBe(first);
    await vi.waitFor(() => expect(apiClient.post).toHaveBeenCalledOnce());
    expect(apiClient.post).toHaveBeenCalledWith('/api/projects/save', {
      destination_path: '/analysis.srproj', destination_grant: 'write-grant',
      renderer: { 'Power Spectrum': record },
      workspace: expect.objectContaining({ fields: { draft: 'unfinished-value' } }),
    });
    pending.resolve(ok(receipt));
    expect(await first).toMatchObject({ status: 'saved', fullySaved: true });
    expect(window.electronAPI?.saveGrantedFile).toHaveBeenCalledOnce();
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, busy: false });
  });

  it('keeps new edits unsaved when a save acknowledgement arrives late', async () => {
    const pending = deferred<ApiResponse<typeof receipt>>();
    vi.mocked(apiClient.post).mockReturnValueOnce(pending.promise);
    markWorkspaceChanged('original draft');
    const saving = saveAnalysisProject();
    await vi.waitFor(() => expect(apiClient.post).toHaveBeenCalledOnce());
    markWorkspaceChanged('new edit during save');
    const cleanupWarning = 'Private staging directory could not be removed safely.';
    const saved = { ...receipt, warnings: [cleanupWarning] };
    pending.resolve(ok(saved));
    const result = await saving;
    expect(result).toMatchObject({ status: 'saved', fullySaved: false });
    expect(result.message).toContain('still unsaved');
    expect(result.message).toContain(cleanupWarning);
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('keeps a backend publication newer than the saved snapshot dirty', async () => {
    vi.mocked(apiClient.post).mockImplementation(async () => {
      vi.mocked(apiClient.get).mockResolvedValue(ok({ ...receipt, state_revision: 2, has_data: true, counts: {}, active_jobs: 0 }));
      return ok({ ...receipt, state_revision: 1 });
    });
    expect(await saveAnalysisProject()).toMatchObject({ status: 'saved', fullySaved: false });
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('cancellation and failure preserve dirty work and do not pretend it was saved', async () => {
    markWorkspaceChanged('unsaved work');
    vi.mocked(window.electronAPI!.saveGrantedFile).mockResolvedValueOnce(null);
    expect(await saveAnalysisProject()).toMatchObject({ status: 'cancelled' });
    expect(apiClient.post).not.toHaveBeenCalled();
    expect(getWorkspaceChanges().dirty).toBe(true);
    vi.mocked(apiClient.post).mockResolvedValue({ success: false, data: null, message: 'Destination already exists', error: null });
    expect(await saveAnalysisProject()).toMatchObject({ status: 'failed', message: 'Destination already exists' });
    expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: false });
  });

  it('refuses to save while calculations can still publish data', async () => {
    const finish = beginWorkspaceRequest(captureBackendEpoch().version);
    expect(await saveAnalysisProject()).toMatchObject({ status: 'failed', message: expect.stringMatching(/running calculations/) });
    expect(window.electronAPI?.saveGrantedFile).not.toHaveBeenCalled();
    expect(apiClient.post).not.toHaveBeenCalled();
    finish();
  });

  it('rejects an old save response after a backend restart', async () => {
    const pending = deferred<ApiResponse<typeof receipt>>();
    vi.mocked(apiClient.post).mockReturnValueOnce(pending.promise);
    markWorkspaceChanged('keep me');
    const saving = saveAnalysisProject();
    await vi.waitFor(() => expect(apiClient.post).toHaveBeenCalledOnce());
    publishBackendEpoch(2, true);
    pending.resolve(ok(receipt));
    expect(await saving).toMatchObject({ status: 'stale' });
    expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: false });
  });
});

describe('safe project restoration', () => {
  const queryClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });

  it('restores saved results and workspace before invalidating queries, preserving scientific identity', async () => {
    const client = queryClient();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    vi.mocked(apiClient.post).mockResolvedValue(ok({
      ...receipt, state_revision: 1, was_empty: true, merged: false,
      renderer: { 'Power Spectrum': record }, workspace: { version: 1, fields: { draft: 'saved' }, path: '/quicklook/power-spectrum' },
    }, 'Project reopened'));
    expect(await openAnalysisProject(client)).toMatchObject({ status: 'opened' });
    expect(restoredAnalysis('Power Spectrum')).toMatchObject({ result: record.result, resultInputs: record.resultInputs });
    expect(savedAnalyses()['Power Spectrum'].resultIdentity?.resultId).toBe('immutable-id');
    expect(workspaceSession()).toMatchObject({ fields: { draft: 'saved' }, path: '/quicklook/power-spectrum' });
    expect(invalidate).toHaveBeenCalledOnce();
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, busy: false });
  });

  it('does not replace unsaved renderer state without explicit confirmation', async () => {
    setWorkspaceFields({ draft: 'unsaved' });
    const cancel = registerProjectOpenConfirmation(async () => ({ allow: false, revision: captureWorkspaceRevision() }));
    try {
      expect(await openAnalysisProject(queryClient())).toMatchObject({ status: 'cancelled' });
      expect(apiClient.post).not.toHaveBeenCalled();
      expect(workspaceSession().fields).toEqual({ draft: 'unsaved' });
      expect(getWorkspaceChanges().dirty).toBe(true);
    } finally { cancel(); }
  });

  it('keeps work dirty when the native picker is cancelled after a discard choice', async () => {
    markWorkspaceChanged('unsaved');
    const stop = registerProjectOpenConfirmation(async () => ({ allow: true, revision: captureWorkspaceRevision() }));
    vi.mocked(window.electronAPI!.openGrantedFile).mockResolvedValueOnce(null);
    try {
      expect(await openAnalysisProject(queryClient())).toMatchObject({ status: 'cancelled' });
      expect(getWorkspaceChanges().dirty).toBe(true);
      expect(apiClient.post).not.toHaveBeenCalled();
    } finally { stop(); }
  });

  it('does not open after an edit arrives while the native picker is pending', async () => {
    const picker = deferred<Array<{ path: string; grant: string }> | null>();
    vi.mocked(window.electronAPI!.openGrantedFile).mockReturnValueOnce(picker.promise);
    const opening = openAnalysisProject(queryClient());
    await vi.waitFor(() => expect(window.electronAPI?.openGrantedFile).toHaveBeenCalledOnce());
    setWorkspaceFields({ draft: 'arrived while choosing a file' });
    picker.resolve([{ path: '/analysis.srproj', grant: 'read-grant' }]);
    expect(await opening).toMatchObject({ status: 'failed', message: expect.stringMatching(/file picker/) });
    expect(apiClient.post).not.toHaveBeenCalled();
    expect(workspaceSession().fields).toEqual({ draft: 'arrived while choosing a file' });
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('does not open after an unseen backend publication while the native picker is pending', async () => {
    const picker = deferred<Array<{ path: string; grant: string }> | null>();
    vi.mocked(window.electronAPI!.openGrantedFile).mockReturnValueOnce(picker.promise);
    const opening = openAnalysisProject(queryClient());
    await vi.waitFor(() => expect(window.electronAPI?.openGrantedFile).toHaveBeenCalledOnce());
    vi.mocked(apiClient.get).mockResolvedValue(ok({ ...receipt, state_revision: 1, has_data: true, counts: { spectra: 1 }, active_jobs: 0 }));
    picker.resolve([{ path: '/analysis.srproj', grant: 'read-grant' }]);
    expect(await opening).toMatchObject({ status: 'failed', message: expect.stringMatching(/file picker/) });
    expect(apiClient.post).not.toHaveBeenCalled();
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('keeps merged projects dirty rather than claiming the combined backend equals the opened file', async () => {
    const stop = registerProjectOpenConfirmation(async () => ({ allow: true, revision: captureWorkspaceRevision() }));
    observeBackendWorkspace({ ...receipt, has_data: true, counts: { event_data: 1 } });
    vi.mocked(apiClient.post).mockResolvedValue(ok({ ...receipt, state_revision: 1, was_empty: false, merged: true, renderer: {}, workspace: { version: 1, fields: {} } }, 'Project merged'));
    try {
      expect(await openAnalysisProject(queryClient())).toMatchObject({ status: 'opened' });
      expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: false });
    } finally { stop(); }
  });

  it('keeps edits and displayed results if they change during a slow open', async () => {
    const pending = deferred<ApiResponse<unknown>>();
    vi.mocked(apiClient.post).mockReturnValueOnce(pending.promise);
    const opening = openAnalysisProject(queryClient());
    await vi.waitFor(() => expect(apiClient.post).toHaveBeenCalledOnce());
    rememberAnalysis('New result', record);
    setWorkspaceFields({ draft: 'new edit' });
    pending.resolve(ok({ ...receipt, state_revision: 1, was_empty: true, renderer: {}, workspace: { version: 1, fields: { draft: 'old' } } }));
    expect(await opening).toMatchObject({ status: 'failed', message: expect.stringMatching(/current edits/) });
    expect(workspaceSession().fields).toEqual({ draft: 'new edit' });
    expect(savedAnalyses()['New result'].result).toEqual(record.result);
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('accepts observing the open operation’s own backend revision before its response', async () => {
    vi.mocked(apiClient.post).mockImplementation(async () => {
      observeBackendWorkspace({ ...receipt, state_revision: 1, has_data: true, counts: {} });
      return ok({ ...receipt, state_revision: 1, was_empty: true, merged: false, renderer: {}, workspace: { version: 1, fields: {} } });
    });
    expect(await openAnalysisProject(queryClient())).toMatchObject({ status: 'opened' });
    expect(getWorkspaceChanges().dirty).toBe(false);
  });
});
