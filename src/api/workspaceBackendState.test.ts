import { beforeEach, expect, it, vi } from 'vitest';
import { apiClient } from './client';
import { publishBackendEpoch } from './backendEpoch';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved } from './workspaceChanges';
import { refreshWorkspaceBackendState } from './workspaceBackendState';

vi.mock('./client', () => ({ apiClient: { get: vi.fn() } }));
const state = (state_revision: number) => ({
  backend_session_id: 'current', state_revision, has_data: state_revision > 0,
  counts: { event_lists: state_revision > 0 ? 1 : 0 }, active_jobs: 0,
});
const response = (data: unknown) => ({ success: true, data, message: '', error: null });
beforeEach(() => { publishBackendEpoch(1, true); vi.mocked(apiClient.get).mockReset(); });

it('recognizes loaded backend objects without relying on a mounted analysis page', async () => {
  vi.mocked(apiClient.get).mockResolvedValue(response(state(1)));
  expect(await refreshWorkspaceBackendState()).toEqual(state(1));
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('rejects a status response from an earlier backend epoch', async () => {
  let resolve!: (value: ReturnType<typeof response>) => void;
  vi.mocked(apiClient.get).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const pending = refreshWorkspaceBackendState();
  publishBackendEpoch(2, true);
  resolve(response(state(1)));
  await expect(pending).rejects.toThrow(/backend changed/);
  expect(getWorkspaceChanges().dirty).toBe(false);
});

it('does not let an older polling response replace a newer guard status', async () => {
  let resolve!: (value: ReturnType<typeof response>) => void;
  vi.mocked(apiClient.get).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const older = refreshWorkspaceBackendState();
  vi.mocked(apiClient.get).mockResolvedValueOnce(response(state(2)));
  await refreshWorkspaceBackendState();
  resolve(response(state(1)));
  await expect(older).rejects.toThrow(/newer workspace check/);
  expect(markWorkspaceSaved(captureWorkspaceRevision(), state(1))).toBe(false);
  expect(markWorkspaceSaved(captureWorkspaceRevision(), state(2))).toBe(true);
});

it('accepts identical overlapping checks without changing a saved workspace', async () => {
  let resolve!: (value: ReturnType<typeof response>) => void;
  vi.mocked(apiClient.get).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const older = refreshWorkspaceBackendState();
  const latest = { ...state(2), counts: { spectra: 1, event_lists: 1 } };
  vi.mocked(apiClient.get).mockResolvedValueOnce(response(latest));
  await refreshWorkspaceBackendState();
  expect(markWorkspaceSaved(captureWorkspaceRevision(), latest)).toBe(true);
  const saved = getWorkspaceChanges();
  resolve(response({ ...latest, counts: { event_lists: 1, spectra: 1 }, active_jobs: undefined }));
  expect(await older).toEqual(latest);
  expect(getWorkspaceChanges()).toEqual(saved);
});

it.each([
  ['higher revision', { ...state(2), state_revision: 3 }],
  ['different session', { ...state(2), backend_session_id: 'replacement' }],
  ['different active jobs', { ...state(2), active_jobs: 1 }],
  ['different data presence', { ...state(2), has_data: false }],
  ['different count values', { ...state(2), counts: { event_lists: 2 } }],
  ['different count keys', { ...state(2), counts: { spectra: 1 } }],
])('fails closed when a superseded response contains %s', async (_label, olderState) => {
  let resolve!: (value: ReturnType<typeof response>) => void;
  vi.mocked(apiClient.get).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const older = refreshWorkspaceBackendState();
  vi.mocked(apiClient.get).mockResolvedValueOnce(response(state(2)));
  await refreshWorkspaceBackendState();
  resolve(response(olderState));
  await expect(older).rejects.toThrow(/newer workspace check/);
});

it('does not reuse identical accepted state across a backend epoch change', async () => {
  let resolve!: (value: ReturnType<typeof response>) => void;
  vi.mocked(apiClient.get).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const older = refreshWorkspaceBackendState();
  vi.mocked(apiClient.get).mockResolvedValueOnce(response(state(2)));
  await refreshWorkspaceBackendState();
  publishBackendEpoch(2, true);
  resolve(response(state(2)));
  await expect(older).rejects.toThrow(/backend changed/);
});

it('owns and freezes cached status independently of responses and returned values', async () => {
  let resolve!: (value: ReturnType<typeof response>) => void;
  vi.mocked(apiClient.get).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const older = refreshWorkspaceBackendState();
  const input = state(2);
  vi.mocked(apiClient.get).mockResolvedValueOnce(response(input));
  const accepted = await refreshWorkspaceBackendState();
  input.counts.event_lists = 999;
  expect(Object.isFrozen(accepted)).toBe(true);
  expect(Object.isFrozen(accepted.counts)).toBe(true);
  expect(() => { accepted.counts.event_lists = 999; }).toThrow();
  resolve(response(state(2)));
  const reused = await older;
  expect(reused).toEqual(state(2));
  expect(reused).not.toBe(accepted);
  expect(reused.counts).not.toBe(accepted.counts);
});

it('validates a superseded response before considering accepted state reuse', async () => {
  let resolve!: (value: ReturnType<typeof response>) => void;
  vi.mocked(apiClient.get).mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  const older = refreshWorkspaceBackendState();
  vi.mocked(apiClient.get).mockResolvedValueOnce(response(state(2)));
  await refreshWorkspaceBackendState();
  resolve(response({ ...state(2), active_jobs: -1 }));
  await expect(older).rejects.toThrow(/invalid workspace status/);
});

it('fails closed on invalid status instead of treating unknown data as clean', async () => {
  for (const invalid of [
    { ...state(0), backend_session_id: '' },
    { ...state(0), state_revision: -1 },
    { ...state(0), active_jobs: -1 },
    { ...state(0), counts: { event_lists: Number.NaN } },
  ]) {
    vi.mocked(apiClient.get).mockResolvedValueOnce(response(invalid));
    await expect(refreshWorkspaceBackendState()).rejects.toThrow(/invalid workspace status/);
  }
});
