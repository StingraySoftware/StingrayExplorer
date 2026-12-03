import type { ReactNode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { jobApi } from '@/api/jobApi';
import { BackendContext } from '@/context/BackendContext';
import { useJobStore } from '@/store/jobStore';
import { useUIStore } from '@/store/uiStore';
import type { Job, JobStreamEvent } from '@/types/job';
import type { BackendState } from './useBackendStatus';
import { EVENT_LISTS_QUERY_KEY } from './useEventLists';
import { useJobStream } from './useJobStream';

const timestamp = '2026-11-15T19:00:00.000Z';

function eventStream() {
  const queued: Array<JobStreamEvent | null> = [];
  let resume: ((event: JobStreamEvent | null) => void) | null = null;
  return {
    push(event: JobStreamEvent | null) {
      if (resume) { const complete = resume; resume = null; complete(event); }
      else queued.push(event);
    },
    async *events(): AsyncGenerator<JobStreamEvent> {
      while (true) {
        const event = queued.length ? queued.shift()! : await new Promise<JobStreamEvent | null>((resolve) => { resume = resolve; });
        if (event === null) return;
        yield event;
      }
    },
  };
}

function job(id: string, status: Job['status'], extra: Partial<Job> = {}): Job {
  const terminal = ['completed', 'failed', 'cancelled'].includes(status);
  return {
    id, status, type: 'load_event_list', progress: terminal ? 1 : 0.5,
    progress_message: status, total_items: 1, completed_items: terminal ? 1 : 0,
    created_at: timestamp, started_at: timestamp, completed_at: terminal ? timestamp : null,
    result: status === 'completed' ? { name: id, event_count: 1234 } : null,
    error: status === 'failed' ? `${id} could not be loaded` : null, display_name: id,
    ...extra,
  };
}

const streams: ReturnType<typeof eventStream>[] = [];
const clients: QueryClient[] = [];
const views: Array<{ unmount(): void }> = [];

function mountStream() {
  let backend: BackendState = { generation: 1, phase: 'ready', port: 50017, isReady: true, error: null };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity } } });
  clients.push(client);
  const key = [...EVENT_LISTS_QUERY_KEY, 1, captureBackendEpoch().version];
  client.setQueryData(key, []);
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>
    <BackendContext.Provider value={backend}>{children}</BackendContext.Provider>
  </QueryClientProvider>;
  const view = renderHook(useJobStream, { wrapper });
  views.push(view);
  return {
    client, invalidate, key, view,
    replaceBackend(next: BackendState) { backend = next; view.rerender(); },
  };
}

async function emit(stream: ReturnType<typeof eventStream>, event: JobStreamEvent | null) {
  await act(async () => { stream.push(event); await Promise.resolve(); });
}

beforeEach(() => {
  publishBackendEpoch(1, true);
  useJobStore.setState({ jobs: {}, isConnected: false, connectionError: null, reconnectAttempts: 0 });
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
  vi.spyOn(jobApi, 'streamJobUpdates').mockImplementation(() => {
    const stream = eventStream(); streams.push(stream); return stream.events();
  });
});

afterEach(async () => {
  for (const view of views.splice(0)) view.unmount();
  await act(async () => { for (const stream of streams.splice(0)) stream.push(null); await Promise.resolve(); });
  for (const client of clients.splice(0)) client.clear();
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.restoreAllMocks();
  publishBackendEpoch(null, true);
  useJobStore.setState({ jobs: {}, isConnected: false, connectionError: null, reconnectAttempts: 0 });
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
});

describe('job stream authoritative snapshot recovery', () => {
  it('refreshes cached event lists and notifies once when a snapshot recovers a known missed load completion', async () => {
    const { client, invalidate, key } = mountStream();
    expect(streams).toHaveLength(1);
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [job('missed-load', 'running')] });
    invalidate.mockClear();
    client.setQueryData(key, []);
    expect(client.getQueryState(key)?.isInvalidated).toBe(false);
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [job('missed-load', 'completed')] });
    expect(useJobStore.getState().jobs['missed-load'].status).toBe('completed');
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: EVENT_LISTS_QUERY_KEY });
    expect(client.getQueryState(key)?.isInvalidated).toBe(true);
    expect(useUIStore.getState().notifications).toHaveLength(1);
    expect(useUIStore.getState().notifications[0]).toMatchObject({ type: 'success', title: 'Data Loaded' });
  });

  it('refreshes the first empty snapshot once, keeps cancellation silent and recovers an unknown later completion', async () => {
    const { invalidate } = mountStream();
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [] });
    expect(invalidate).toHaveBeenCalledTimes(1);
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [] });
    expect(invalidate).toHaveBeenCalledTimes(1);
    await emit(streams[0], { type: 'job_created', timestamp, job: job('cancelled-load', 'pending') });
    const cancelled = job('cancelled-load', 'cancelled');
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [cancelled] });
    await emit(streams[0], { type: 'job_cancelled', timestamp, job: cancelled });
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(useUIStore.getState().notifications).toEqual([]);
    const unknown = job('missed-creation-and-completion', 'completed');
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [cancelled, unknown] });
    expect(invalidate).toHaveBeenCalledTimes(2);
    expect(useUIStore.getState().notifications).toEqual([]);
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [unknown, cancelled] });
    await emit(streams[0], { type: 'job_completed', timestamp, job: unknown });
    expect(invalidate).toHaveBeenCalledTimes(2);
    expect(useUIStore.getState().notifications).toEqual([]);
  });

  it('silently records unordered terminal history and retains the newest entries in the bounded dedup window', async () => {
    const { invalidate } = mountStream();
    const completed = Array.from({ length: 101 }, (_, index) => job(`historical-${index}`, 'completed', {
      completed_at: new Date(Date.UTC(2026, 10, 15, 19, 0, index)).toISOString(),
    }));
    const failed = job('historical-failure', 'failed', { completed_at: '2026-11-15T19:02:00.000Z' });
    const cancelled = job('historical-cancellation', 'cancelled', { completed_at: '2026-11-15T19:02:01.000Z' });
    // Newest first deliberately differs from the cache-insertion order needed
    // to retain the newest 100 completed/failed records.
    const history = [failed, ...[...completed].reverse(), cancelled];
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: history });
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(useUIStore.getState().notifications).toEqual([]);
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: history });
    for (const value of completed.slice(20)) {
      await emit(streams[0], { type: 'job_completed', timestamp, job: value });
    }
    await emit(streams[0], { type: 'job_failed', timestamp, job: failed });
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(useUIStore.getState().notifications).toEqual([]);
    expect(useUIStore.getState().unreadNotificationCount).toBe(0);
  });

  it('coalesces multiple recovered completions and preserves known batch warnings and failures exactly once', async () => {
    const { client, invalidate, key } = mountStream();
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [
      job('batch', 'running', { type: 'load_batch' }), job('single', 'running'),
      job('failed', 'running'), job('cancelled', 'running'),
    ] });
    invalidate.mockClear(); client.setQueryData(key, []);
    const batch = job('batch', 'completed', {
      type: 'load_batch', total_items: 2, completed_items: 2,
      result: { successful: [{ name: 'loaded-observation' }], failed: [{ name: 'missing-observation', error: 'The selected observation could not be read.' }],
        success_count: 1, failure_count: 1, total_files: 2 },
    });
    const single = job('single', 'completed');
    const failed = job('failed', 'failed', { error: 'The load failed after validation.' });
    const recovered = [batch, single, failed, job('cancelled', 'cancelled'), job('unknown-completion', 'completed')];
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: recovered });
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(client.getQueryState(key)?.isInvalidated).toBe(true);
    expect(useUIStore.getState().notifications).toHaveLength(4);
    expect(useUIStore.getState().notifications).toEqual(expect.arrayContaining([
      expect.objectContaining({ type: 'success', title: 'Data Loaded', message: 'batch (1/2 files loaded)' }),
      expect.objectContaining({ type: 'success', title: 'Data Loaded', message: 'single (1,234 events)' }),
      expect.objectContaining({ type: 'error', title: 'Failed: missing-observation', message: 'The selected observation could not be read.' }),
      expect.objectContaining({ type: 'error', title: 'Load Failed', message: 'The load failed after validation.' }),
    ]));
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [...recovered].reverse() });
    await emit(streams[0], { type: 'job_completed', timestamp, job: batch });
    await emit(streams[0], { type: 'job_completed', timestamp, job: single });
    await emit(streams[0], { type: 'job_failed', timestamp, job: failed });
    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(useUIStore.getState().notifications).toHaveLength(4);
  });

  it('refreshes once on an automatic reconnect and recovers a known completion without replaying prior notifications', async () => {
    vi.useFakeTimers();
    const { invalidate } = mountStream();
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [] });
    await emit(streams[0], { type: 'job_created', timestamp, job: job('reconnect-load', 'running') });
    const alreadyCompleted = job('already-notified', 'completed');
    await emit(streams[0], { type: 'job_completed', timestamp, job: alreadyCompleted });
    expect(invalidate).toHaveBeenCalledTimes(2);
    expect(useUIStore.getState().notifications).toHaveLength(1);
    await emit(streams[0], null);
    expect(streams).toHaveLength(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(streams).toHaveLength(2);
    await emit(streams[1], { type: 'initial_state', timestamp, jobs: [job('reconnect-load', 'completed'), alreadyCompleted] });
    expect(invalidate).toHaveBeenCalledTimes(3);
    expect(useUIStore.getState().notifications).toHaveLength(2);
    await emit(streams[1], { type: 'initial_state', timestamp, jobs: [alreadyCompleted, job('reconnect-load', 'completed')] });
    await emit(streams[1], { type: 'job_completed', timestamp, job: alreadyCompleted });
    expect(invalidate).toHaveBeenCalledTimes(3);
    expect(useUIStore.getState().notifications).toHaveLength(2);
  });

  it('ignores an obsolete snapshot after a same-port generation change and resets recovery authority for the new backend', async () => {
    const { invalidate, replaceBackend } = mountStream();
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [job('reused-id', 'running')] });
    await emit(streams[0], { type: 'job_completed', timestamp, job: job('reused-id', 'completed', { result: { name: 'old-product', result_id: 'old-result' } }) });
    expect(invalidate).toHaveBeenCalledTimes(2);
    expect(useUIStore.getState().notifications).toHaveLength(1);
    act(() => {
      publishBackendEpoch(2, true);
      replaceBackend({ generation: 2, phase: 'ready', port: 50017, isReady: true, error: null });
    });
    expect(streams).toHaveLength(2);
    expect(useJobStore.getState().jobs).toEqual({});
    await emit(streams[0], { type: 'initial_state', timestamp, jobs: [job('obsolete-job', 'completed')] });
    expect(useJobStore.getState().jobs).toEqual({});
    expect(invalidate).toHaveBeenCalledTimes(2);
    expect(useUIStore.getState().notifications).toHaveLength(1);
    await emit(streams[1], { type: 'initial_state', timestamp, jobs: [job('reused-id', 'running')] });
    expect(invalidate).toHaveBeenCalledTimes(3);
    const fresh = job('reused-id', 'completed', { result: { name: 'new-product', result_id: 'new-result' } });
    await emit(streams[1], { type: 'initial_state', timestamp, jobs: [fresh] });
    expect(invalidate).toHaveBeenCalledTimes(4);
    expect(useUIStore.getState().notifications).toHaveLength(2);
    expect(useJobStore.getState().jobs['reused-id'].result).toEqual(fresh.result);
    expect(useJobStore.getState().jobs['obsolete-job']).toBeUndefined();
  });
});
