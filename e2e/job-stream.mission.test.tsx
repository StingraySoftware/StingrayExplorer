import { act, renderHook, waitFor } from '@testing-library/react';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { apiClient } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, isAwaitingAnalysisResult, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import type { DynamicalPowerSpectrumData } from '@/api/spectrumApi';
import dynamical from '@/test/rxteDynamical.json';
import { BackendStatusProvider } from '@/context/BackendContext';
import { useJobStream } from '@/hooks/useJobStream';
import { EVENT_LISTS_QUERY_KEY, useEventLists } from '@/hooks/useEventLists';
import { useJobStore } from '@/store/jobStore';
import { useUIStore } from '@/store/uiStore';
import type { Job } from '@/types/job';


import { actualJobBackend } from './jobStreamBackend';
import { expectRxteDynamicalPower } from './rxteDynamicalOracle';

const backend = actualJobBackend();
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

function mountJobs() {
  useJobStore.setState({ jobs: {}, isConnected: false, connectionError: null, reconnectAttempts: 0 });
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  let invalidations = 0;
  const unsubscribe = client.getQueryCache().subscribe(event => {
    if (event.type === 'updated' && event.action.type === 'invalidate' &&
        event.query.queryKey[0] === EVENT_LISTS_QUERY_KEY[0]) invalidations += 1;
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <BackendStatusProvider source={backend.source}>{children}</BackendStatusProvider>
    </QueryClientProvider>
  );
  const view = renderHook(() => {
    useJobStream();
    const observations = useEventLists();
    // Access the observed fields during rendering just as a mounted
    // catalogue component does, so query updates notify this consumer.
    return { data: observations.data, isSuccess: observations.isSuccess };
  }, { wrapper });
  return {
    view,
    getInvalidations: () => invalidations,
    names: () => (view.result.current.data ?? []).map(item => item.name).sort(),
    close() { view.unmount(); unsubscribe(); client.clear(); },
  };
}

async function waitReady(view: ReturnType<typeof mountJobs>) {
  await waitFor(() => {
    expect(useJobStore.getState().isConnected).toBe(true);
    expect(view.view.result.current.isSuccess).toBe(true);
  }, { timeout: 10000 });
}

async function submit(name: string, kind = 'single', paused = true) {
  const job = await backend.command<Job>('submit', { name, kind, paused });
  if (paused) await waitFor(() => expect(useJobStore.getState().jobs[job.id]?.status).toBe('running'));
  return job;
}

async function command(action: string, name?: string) {
  await act(async () => { await backend.command(action, name ? { name } : {}); });
}

async function closeJobs(view: ReturnType<typeof mountJobs>) {
  view.close();
  await waitFor(async () => expect(await backend.command<number>('connections')).toBe(0));
}

it('reconciles genuine missed mission completions in bounded snapshots and notifies once', async () => {
  await backend.command('duplicate-frames');
  await backend.command('pause-initial');
  const view = mountJobs();
  try {
    await waitFor(() => expect(view.view.result.current.isSuccess).toBe(true));
    expect(view.names()).toEqual([]);
    expect(useJobStore.getState().isConnected).toBe(false);
    const initial = view.getInvalidations();
    await command('resume');
    await waitReady(view);
    await waitFor(() => expect(view.getInvalidations() - initial).toBe(1));
    expect(view.names()).toEqual([]);
    expect(useUIStore.getState().notifications).toEqual([]);
    const batch = await submit('batch', 'batch');
    const single = await submit('single');
    const failed = await submit('failed', 'failed');
    const cancelled = await submit('cancelled');
    const blocker = await submit('blocker');
    const before = view.getInvalidations();
    await command('pause', 'blocker');
    await command('finish', 'batch');
    await command('finish', 'single');
    await command('finish', 'failed');
    await command('cancel', 'cancelled');
    const unknown = await submit('unknown', 'single', false);
    await command('finish', 'unknown');
    expect(useJobStore.getState().jobs[single.id].status).toBe('running');
    expect(useJobStore.getState().jobs[unknown.id]).toBeUndefined();
    await command('flood', 'blocker');
    await command('resume');
    await waitFor(() => {
      expect(useJobStore.getState().jobs[batch.id].status).toBe('completed');
      expect(useJobStore.getState().jobs[single.id].status).toBe('completed');
      expect(useJobStore.getState().jobs[failed.id].status).toBe('failed');
      expect(useJobStore.getState().jobs[cancelled.id].status).toBe('cancelled');
      expect(useJobStore.getState().jobs[unknown.id].status).toBe('completed');
      expect(useJobStore.getState().jobs[blocker.id].progress).toBeCloseTo(136 / 137, 12);
      expect(view.names()).toEqual(['batch-ok', 'single', 'unknown']);
    });
    expect(view.getInvalidations() - before).toBe(1);
    const notifications = useUIStore.getState().notifications;
    expect(notifications).toHaveLength(4);
    expect(notifications).toEqual(expect.arrayContaining([
      expect.objectContaining({ type: 'success', title: 'Data Loaded', message: expect.stringContaining('17 events') }),
      expect.objectContaining({ type: 'success', title: 'Data Loaded', message: expect.stringContaining('1/2 files loaded') }),
      expect.objectContaining({ type: 'error', title: 'Failed: batch-bad' }),
      expect.objectContaining({ type: 'error', title: 'Load Failed' }),
    ]));
    // Another real overflow of the existing history must be silent and not
    // invalidate the observation query again.
    await command('pause', 'blocker');
    await act(async () => { await backend.command('flood', { name: 'blocker', count: 160 }); });
    await command('resume');
    await waitFor(() => expect(useJobStore.getState().jobs[blocker.id]?.progress).toBeCloseTo(160 / 161, 12));
    expect(useUIStore.getState().notifications).toHaveLength(4);
    expect(view.getInvalidations() - before).toBe(1);
    await command('cancel', 'blocker');
    await waitFor(() => expect(useJobStore.getState().jobs[blocker.id].status).toBe('cancelled'));
    expect(useUIStore.getState().notifications).toHaveLength(4);
    await command('clear');
    await waitFor(() => expect(useJobStore.getState().jobs).toEqual({}));
  } finally { await closeJobs(view); }
});

it('recovers completions on a real reconnect and isolates same-port backend generations', async () => {
  await backend.restart();
  const view = mountJobs();
  try {
    await waitReady(view);
    const already = await submit('already');
    await command('finish', 'already');
    await waitFor(() => {
      expect(useJobStore.getState().jobs[already.id].status).toBe('completed');
      expect(view.names()).toEqual(['already']);
    });
    expect(useUIStore.getState().notifications).toHaveLength(1);
    const missed = await submit('missed');
    const before = view.getInvalidations();
    await command('drop');
    await waitFor(() => expect(useJobStore.getState().isConnected).toBe(false));
    await command('finish', 'missed');
    await waitFor(() => {
      expect(useJobStore.getState().isConnected).toBe(true);
      expect(useJobStore.getState().jobs[missed.id]?.status).toBe('completed');
      expect(view.names()).toEqual(['already', 'missed']);
    }, { timeout: 15000 });
    expect(useUIStore.getState().notifications).toHaveLength(2);
    expect(view.getInvalidations() - before).toBe(1);
    const old = await submit('old');
    await command('pause', 'old');
    await command('finish', 'old');
    expect(useJobStore.getState().jobs[old.id]?.status).toBe('running');
    const previousPort = backend.getPort();
    await act(async () => { await backend.restart(); });
    expect(backend.getPort()).toBe(previousPort);
    await waitFor(() => {
      expect(useJobStore.getState().isConnected).toBe(true);
      expect(useJobStore.getState().jobs).toEqual({});
      expect(view.names()).toEqual([]);
    }, { timeout: 10000 });
    expect(useUIStore.getState().notifications).toHaveLength(2);
    const current = await submit('current');
    await command('finish', 'current');
    await waitFor(() => {
      expect(useJobStore.getState().jobs[current.id]?.status).toBe('completed');
      expect(view.names()).toEqual(['current']);
    });
    expect(useJobStore.getState().jobs[old.id]).toBeUndefined();
    expect(useUIStore.getState().notifications).toHaveLength(3);
  } finally { await closeJobs(view); }
}, 75000);

it('keeps real bounded, out-of-completion-order terminal history silent', async () => {
  await backend.restart();
  await backend.command('duplicate-frames');
  const { oldest, blocker } = await backend.command<{ oldest: string; blocker: string }>('history');
  const view = mountJobs();
  try {
    await waitReady(view);
    const jobs = Object.values(useJobStore.getState().jobs);
    expect(jobs).toHaveLength(101);
    expect(jobs[0].id).toBe(oldest);
    expect(jobs[0].status).toBe('completed');
    const finished = jobs.filter(job => job.completed_at);
    expect(finished).toHaveLength(100);
    expect(finished.every(job => job.completed_at! <= jobs[0].completed_at!)).toBe(true);
    expect(finished.some(job => job.status === 'failed')).toBe(true);
    expect(finished.some(job => job.status === 'cancelled')).toBe(true);
    expect(useUIStore.getState().notifications).toEqual([]);
    const before = view.getInvalidations();
    await command('pause', 'history-blocker');
    await command('flood', 'history-blocker');
    await command('resume');
    await waitFor(() => expect(useJobStore.getState().jobs[blocker]?.progress).toBeCloseTo(136 / 137, 12));
    expect(view.getInvalidations()).toBe(before);
    expect(useUIStore.getState().notifications).toEqual([]);
    for (const name of ['new-one', 'new-two']) {
      const job = await submit(name);
      await command('finish', name);
      await waitFor(() => expect(useJobStore.getState().jobs[job.id]?.status).toBe('completed'));
    }
    await waitFor(() => expect(view.names()).toEqual(expect.arrayContaining(['new-one', 'new-two'])));
    expect(useUIStore.getState().notifications).toHaveLength(2);
    const after = view.getInvalidations();
    await command('pause', 'history-blocker');
    await act(async () => { await backend.command('flood', { name: 'history-blocker', count: 160 }); });
    await command('resume');
    await waitFor(() => expect(useJobStore.getState().jobs[blocker]?.progress).toBeCloseTo(160 / 161, 12));
    expect(useUIStore.getState().notifications).toHaveLength(2);
    expect(view.getInvalidations()).toBe(after);
    await command('cancel', 'history-blocker');
  } finally { await closeJobs(view); }
}, 150000);

it('polls an actual mission analysis through preview, success, failure, cancellation and obsolete start', async () => {
  await backend.restart();
  const dataset = await backend.command<string>('analysis-source');
  const view = mountJobs();
  const start = (name: string, segment = 8.01) => apiClient.post<{ job_id: string }>(
    '/api/spectrum/dynamical-power-spectrum',
    { event_list_name: 'm82', expected_dataset_id: dataset, dt: 0.06250001,
      segment_size: segment, norm: 'leahy', output_name: name, background: true },
  );
  const requests = () => backend.command<{ job: number; partials: number; result: number; cancel: number }>('requests');
  try {
    await waitReady(view);
    const observed: Job[] = [];
    const previews: Array<DynamicalPowerSpectrumData & { preview: boolean; n_segments: number }> = [];
    const result = await runBackgroundAnalysis<DynamicalPowerSpectrumData, typeof previews[number]>(
      () => start('background-success'), {
        onJob: job => {
          expect(isAwaitingAnalysisResult(job.id)).toBe(true);
          observed.push(job);
        },
        onPartial: preview => { previews.push(preview); },
      },
    );
    expect(result.success).toBe(true);
    expect(result.data).toMatchObject({
      freq: dynamical.data.freq, time: dynamical.data.time,
      shape: dynamical.data.shape, norm: 'leahy', segment_size: 8,
    });
    const livePower = expectRxteDynamicalPower(result.data);
    expect(observed.length).toBeGreaterThan(1);
    expect(observed.at(-1)?.status).toBe('completed');
    expect(isAwaitingAnalysisResult(observed[0].id)).toBe(false);
    expect(previews).toHaveLength(1);
    expect(previews[0]).toMatchObject({ preview: true, n_segments: 12, norm: 'leahy' });
    expect(previews[0]).toMatchObject({
      freq: dynamical.data.freq, time: dynamical.data.time, dyn_ps: livePower,
    });
    const afterSuccess = await requests();
    expect(afterSuccess.partials).toBe(1);
    expect(afterSuccess.result).toBe(1);

    const failedJobs: Job[] = [];
    const failure = await runBackgroundAnalysis<DynamicalPowerSpectrumData>(
      () => start('background-fail', 512), { onJob: job => { failedJobs.push(job); } },
    );
    expect(failure.success).toBe(false);
    expect(failure.message).toMatch(/segment/i);
    expect(failedJobs.at(-1)?.status).toBe('failed');
    expect(failure.message).toBe(failedJobs.at(-1)?.error);
    expect((await requests()).result).toBe(afterSuccess.result);

    let cancellation: ReturnType<typeof jobApi.cancelJob> | undefined;
    const cancelled = await runBackgroundAnalysis<DynamicalPowerSpectrumData>(
      () => start('background-cancel'), {
        onJob: job => {
          if (!cancellation && (job.status === 'running' || job.status === 'pending')) {
            cancellation = jobApi.cancelJob(job.id);
          }
        },
      },
    );
    expect((await cancellation)?.success).toBe(true);
    expect(cancelled).toMatchObject({ success: false, message: BACKGROUND_CANCELLED_MESSAGE });
    expect((await requests()).result).toBe(afterSuccess.result);

    let oldId = '';
    const obsolete = await runBackgroundAnalysis<DynamicalPowerSpectrumData>(async () => {
      const actual = await start('background-obsolete');
      expect(actual.success).toBe(true);
      oldId = actual.data!.job_id;
      expect(isAwaitingAnalysisResult(oldId)).toBe(true);
      await act(async () => { await backend.restart(); });
      return actual;
    });
    expect(obsolete).toMatchObject({ success: false, error: 'backend_session_changed' });
    expect(isAwaitingAnalysisResult(oldId)).toBe(false);
    expect(await requests()).toEqual({ job: 0, partials: 0, result: 0, cancel: 0 });

    const rejected = await runBackgroundAnalysis<DynamicalPowerSpectrumData>(() => apiClient.post(
      '/api/spectrum/dynamical-power-spectrum',
      { event_list_name: 'missing', dt: 0.06250001, segment_size: 8.01,
        norm: 'leahy', output_name: 'background-missing', background: true },
    ));
    expect(rejected).toMatchObject({ success: false, message: "EventList 'missing' not found" });
    expect(await requests()).toEqual({ job: 0, partials: 0, result: 0, cancel: 0 });
  } finally { await closeJobs(view); }
}, 120000);
