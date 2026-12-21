import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { apiClient, type ApiResponse } from '@/api/client';
import { runBackgroundAnalysis } from '@/api/backgroundJobs';
import { saveAnalysisProject } from '@/api/projectCommands';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import type { Job } from '@/types/job';
import dynamical from '@/test/rxteDynamical.json';
import { workspaceLifecycleBackend } from './workspaceLifecycleBackend';
import { expectRxteDynamicalPower } from './rxteDynamicalOracle';

const backend = workspaceLifecycleBackend();
const originalBridge = window.electronAPI;
let source: string;
let analysisId: string;
const start = (name: string) => apiClient.post<{ job_id: string }>('/api/spectrum/dynamical-power-spectrum', {
  event_list_name: 'm82', expected_dataset_id: source, dt: 0.06250001, segment_size: 8.01, norm: 'leahy', output_name: name, background: true,
});
async function readMeasuredJob() {
  const paths = [
    '/api/jobs/?include_completed=true&limit=50', '/api/jobs/active', '/api/jobs/resources',
    `/api/jobs/${analysisId}`, `/api/jobs/${analysisId}/partials`, `/api/jobs/${analysisId}/result`,
  ];
  for (const path of paths) expect((await apiClient.get(path)).success).toBe(true);
}

beforeAll(async () => {
  await backend.start(); await backend.load('m82'); source = await backend.identity();
  const computed = await runBackgroundAnalysis<typeof dynamical.data>(() => start('workspace-spectrum'), {
    onJob(job) { analysisId = job.id; },
  });
  expect(computed.success).toBe(true);
  expect(computed.data).toMatchObject({ freq: dynamical.data.freq, time: dynamical.data.time,
    shape: dynamical.data.shape, norm: 'leahy', segment_size: 8 });
  expectRxteDynamicalPower(computed.data);
});
beforeEach(() => { restoreWorkspaceSession(); resetWorkspaceChanges(); });
afterEach(() => { window.electronAPI = originalBridge; });
afterAll(async () => backend.stop());

it('leaves the workspace revision unchanged while observing an actual completed scientific job', async () => {
  const before = getWorkspaceChanges();
  await readMeasuredJob();
  expect(getWorkspaceChanges()).toEqual(before);
});

it('does not count the actual name availability check as pending or persistent work', async () => {
  const held = await backend.hold('POST', '/api/jobs/check-name');
  const checking = apiClient.post<{ has_conflict: boolean }>('/api/jobs/check-name', { name: 'candidate' });
  await held.wait();
  expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  await held.release();
  expect(await checking).toMatchObject({ success: true, data: { has_conflict: false } });
  expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
});

async function mutation<T>(method: 'POST' | 'DELETE', path: string, perform: () => Promise<ApiResponse<T>>) {
  const held = await backend.hold(method, path);
  const pending = perform();
  await held.wait();
  expect(getWorkspaceChanges()).toMatchObject({ dirty: true, pending: true });
  await held.release();
  const response = await pending;
  expect(response.success).toBe(true);
  expect(getWorkspaceChanges()).toMatchObject({ dirty: true, pending: false, revision: 3 });
  return response;
}

it('protects a real granted background load and its accepted publication', async () => {
  const approved = await backend.readSelection();
  const response = await mutation<Job>('POST', '/api/jobs/submit-load', () => apiClient.post('/api/jobs/submit-load', {
    ...approved, name: 'workspace-background', use_partial_loading: true, partial_mode: 'event_count', event_start_index: 123, event_count: 17,
  }));
  const drained = await backend.command<Job>('drain', { id: response.data!.id });
  expect(drained).toMatchObject({ status: 'completed', result: { event_count: 17 } });
});

it('protects cancellation of an actual running scientific job', async () => {
  const submitted = await start('workspace-cancel');
  expect(submitted.success).toBe(true);
  resetWorkspaceChanges();
  const id = submitted.data!.job_id;
  await mutation('POST', `/api/jobs/${id}/cancel`, () => apiClient.post(`/api/jobs/${id}/cancel`));
  expect(await backend.command<Job>('drain', { id })).toMatchObject({ status: 'cancelled' });
});

it('protects a direct granted FITS load', async () => {
  const approved = await backend.readSelection();
  await mutation('POST', '/api/data/load', () => apiClient.post('/api/data/load', { ...approved, name: 'workspace-direct' }));
  expect(await backend.identity('workspace-direct')).toBeTruthy();
});

const filter = () => apiClient.post('/api/data/derived/filter', {
  event_list_name: 'm82', expected_dataset_id: source, output_name: 'workspace-filter', selection: { pi_range: [4, 8] },
});
it('protects a genuinely filtered measured EventList', async () => {
  await mutation('POST', '/api/data/derived/filter', filter);
  expect(await backend.identity('workspace-filter')).toBeTruthy();
});

it('protects deletion of a genuinely derived EventList with its actual identity', async () => {
  let identity = await backend.command<string | null>('identity', { name: 'workspace-filter' });
  if (!identity) { expect((await filter()).success).toBe(true); identity = await backend.identity('workspace-filter'); }
  resetWorkspaceChanges();
  await mutation('DELETE', '/api/data/workspace-filter', () => apiClient.delete(`/api/data/workspace-filter?expected_dataset_id=${identity}`));
  expect(await backend.command('identity', { name: 'workspace-filter' })).toBeNull();
});

it.each(['polls only', 'a real form edit', 'a newer backend publication'] as const)(
  'acknowledges only the actual saved archive while job polling overlaps %s', async arrival => {
    // Supply a real approved file selection, exactly as Electron delivers it
    // after the native picker. The desktop picker itself is tested separately.
    const destination = await backend.saveSelection();
    window.electronAPI = { ...originalBridge, saveGrantedFile: async () => destination } as typeof window.electronAPI;
    const held = await backend.hold('POST', '/api/projects/save');
    setWorkspaceFields({ draft: '0.06250001' });
    const saving = saveAnalysisProject();
    await held.wait();
    const beforePolling = getWorkspaceChanges();
    await readMeasuredJob();
    expect(getWorkspaceChanges().revision).toBe(beforePolling.revision);
    if (arrival === 'a real form edit') setWorkspaceFields({ draft: '0.125' });
    if (arrival === 'a newer backend publication') await backend.load('publication-during-save');
    const archived = await backend.command<{ fields: Record<string, unknown> }>('saved-workspace', { path: destination.path });
    expect(archived.fields).toEqual({ draft: '0.06250001' });
    await held.release();
    expect(await saving).toMatchObject({ status: 'saved', fullySaved: arrival === 'polls only' });
    expect(getWorkspaceChanges()).toMatchObject({ dirty: arrival !== 'polls only', busy: false, pending: false });
    expect(workspaceSession().fields).toEqual({ draft: arrival === 'a real form edit' ? '0.125' : '0.06250001' });
  }, 65000,
);
