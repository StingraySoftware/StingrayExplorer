import React from 'react';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { analysisFailure } from '@/api/analysisFailure';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { BackendContext, BackendStatusProvider, useBackendContext } from '@/context/BackendContext';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { backendStateFromStatus, useBackendStatus } from '@/hooks/useBackendStatus';
import { useUIStore } from '@/store/uiStore';
import { analysisBackend, deferred, heldResponse, type Spectrum, type SpectrumResponse } from './analysisLifecycleSupport';

const backend = analysisBackend();
const label = 'Measured spectrum';
const Wrapper = ({ children }: { children: React.ReactNode }) => (
  <BackendStatusProvider source={backend.source}>{children}</BackendStatusProvider>
);

async function mount(name = label) {
  const view = renderHook(() => useAnalysisRunner<Spectrum>(name), { wrapper: Wrapper });
  await waitFor(() => expect(view.result.current.backendAvailable).toBe(true));
  return view;
}

async function run(view: Awaited<ReturnType<typeof mount>>, compute = () => backend.spectrum(), inputs?: Record<string, unknown>) {
  let response!: SpectrumResponse;
  await act(async () => view.result.current.run(async () => { response = await compute(); return response; }, inputs));
  return response;
}

function start(view: Awaited<ReturnType<typeof mount>>, compute: () => Promise<SpectrumResponse>, inputs?: Record<string, unknown>) {
  let completion!: Promise<void>;
  act(() => { completion = view.result.current.run(compute, inputs); });
  return { completion };
}

async function release(held: ReturnType<typeof heldResponse<SpectrumResponse>>, completion: Promise<void>) {
  const response = await held.received;
  await act(async () => { held.release(); await completion; });
  return response;
}

async function abortNetwork() {
  const controller = new AbortController();
  const request = fetch(`http://127.0.0.1:${backend.getPort()}/api/data/`, { signal: controller.signal });
  controller.abort();
  return await request.then(() => { throw new Error('Expected the aborted request to reject'); });
}

beforeAll(async () => backend.start());
beforeEach(() => {
  restoreAnalyses({});
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
});
afterEach(() => { cleanup(); restoreAnalyses({}); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

it('stores a measured spectrum and publishes its actual success notification', async () => {
  const view = await mount();
  const response = await run(view);
  expect(response.success).toBe(true);
  expect(view.result.current.result).toEqual(response.data);
  expect(view.result.current.running).toBe(false);
  expect(view.result.current.error).toBeNull();
  expect(useUIStore.getState().notifications[0]).toMatchObject({ type: 'success', title: label, message: response.message });
});

it('uses the separate stored correlation identity returned by the real backend', async () => {
  const view = renderHook(() => useAnalysisRunner<Record<string, unknown>>('Correlation'), { wrapper: Wrapper });
  await waitFor(() => expect(view.result.current.backendAvailable).toBe(true));
  const response = await backend.correlation();
  expect(response.success).toBe(true);
  expect(response.stored_result).toMatchObject({ kind: 'auto_correlation', name: 'hook-correlation' });
  expect(response.data).not.toHaveProperty('result_id');
  await act(async () => view.result.current.run(async () => response));
  expect(view.result.current.result).toEqual(response.data);
  expect(view.result.current.resultIdentity).toMatchObject({
    resultId: response.stored_result!.result_id,
    backendSessionId: response.stored_result!.backend_session_id,
    completedAt: response.stored_result!.created_at,
  });
});

it('reports actual backend errors while retaining the last result and its identity', async () => {
  const view = await mount();
  const inputs = { dt: 0.06250001, segment_size: 8.01 };
  const accepted = await run(view, () => backend.spectrum(), inputs);
  const identity = view.result.current.resultIdentity;
  const failure = await run(view, () => backend.conversionFailure(), { epoch_mjd: -1 });
  expect(failure.success).toBe(false);
  expect(failure.warnings?.length).toBeGreaterThan(0);
  expect(view.result.current.error).toBe(analysisFailure(failure));
  expect(view.result.current.result).toEqual(accepted.data);
  expect(view.result.current.warnings).toEqual(failure.warnings);
  expect(view.result.current.resultInputs).toEqual(inputs);
  expect(view.result.current.resultIdentity).toBe(identity);
  expect(identity).toMatchObject({ resultId: accepted.data!.result_id, backendSessionId: accepted.data!.backend_session_id });
  expect(view.result.current.resultStatus).toBe('previous');
  expect(useUIStore.getState().notifications[0].type).toBe('error');
  act(() => view.result.current.reset());
  expect(view.result.current).toMatchObject({ result: null, error: null, running: false, warnings: [] });
});

it('captures a real aborted HTTP request error', async () => {
  const view = await mount();
  let error: unknown;
  await act(async () => view.result.current.run(async () => {
    try { await abortNetwork(); } catch (reason) { error = reason; throw reason; }
    throw new Error('Aborted connection unexpectedly succeeded');
  }));
  expect(error).toMatchObject({ name: 'AbortError' });
  expect(view.result.current.error).toBe((error as Error).message);
});

it('freezes the actual submitted selection snapshot while a measured calculation completes', async () => {
  const view = await mount();
  const held = heldResponse(() => backend.spectrum());
  const inputs = { event_list_name: 'm82', settings: { dt: 0.06250001 }, frequency_range: [0.125, 7.875] };
  const original = structuredClone(inputs);
  const { completion } = start(view, held.run, inputs);
  inputs.event_list_name = 'edited'; inputs.frequency_range[0] = 99; inputs.settings.dt = 1;
  const response = await release(held, completion);
  expect(response.success).toBe(true);
  expect(view.result.current.resultInputs).toEqual(original);
  expect(Object.isFrozen(view.result.current.resultInputs)).toBe(true);
  expect(Object.isFrozen(view.result.current.resultInputs?.settings)).toBe(true);
  expect(Object.isFrozen(view.result.current.resultInputs?.frequency_range)).toBe(true);
  expect(view.result.current.resultStatus).toBe('current');
});

it('falls back to detached, actual backend provenance when no inputs are supplied', async () => {
  const view = await mount();
  const response = await run(view);
  const original = structuredClone(response.data!.provenance);
  expect(original).toBeDefined();
  Object.assign(response.data!.provenance, { parameters: { dt: 99 } });
  expect(view.result.current.resultInputs).toEqual(original);
});

it('ignores a real older overlapping network failure and its notification', async () => {
  const view = await mount();
  const oldReady = deferred<void>();
  const oldRelease = deferred<void>();
  const first = start(view, async () => {
    try { await abortNetwork(); } catch (error) {
      oldReady.resolve(); await oldRelease.promise; throw error;
    }
    throw new Error('Aborted request unexpectedly succeeded');
  });
  await oldReady.promise;
  const inputs = { dt: 0.125, segment_size: 8 };
  const newer = await run(view, () => backend.spectrum('exact'), inputs);
  await act(async () => { oldRelease.resolve(); await first.completion; });
  expect(view.result.current.result).toEqual(newer.data);
  expect(view.result.current.resultInputs).toEqual(inputs);
  expect(view.result.current.error).toBeNull();
  expect(useUIStore.getState().notifications).toHaveLength(1);
});

it('does not resurrect actual work after reset and does not notify about detached failures', async () => {
  const view = await mount();
  const held = heldResponse(() => backend.spectrum());
  const { completion } = start(view, held.run);
  act(() => view.result.current.reset());
  await release(held, completion);
  expect(view.result.current.resultStatus).toBe('empty');
  const failure = heldResponse(() => backend.spectrum('invalid'));
  const abandoned = start(view, failure.run);
  view.unmount();
  const response = await release(failure, abandoned.completion);
  expect(response.success).toBe(false);
  expect(useUIStore.getState().notifications).toHaveLength(0);
});

it('invalidates old work through actual same-port restart before the view receives new context', async () => {
  // The actual lifecycle listener synchronously publishes epochs; hold only
  // the view context update to reproduce an IPC/render ordering boundary.
  const listener = renderHook(() => useBackendStatus(backend.source));
  await waitFor(() => expect(listener.result.current.isReady).toBe(true));
  let state = listener.result.current;
  const wrapper = ({ children }: { children: React.ReactNode }) => <BackendContext.Provider value={state}>{children}</BackendContext.Provider>;
  const view = renderHook(() => useAnalysisRunner<Spectrum>(label), { wrapper });
  const inputs = { dt: 0.06250001, segment_size: 8.01 };
  const previous = await run(view, () => backend.spectrum(), inputs);
  const held = heldResponse(() => backend.spectrum());
  const { completion } = start(view, held.run);
  await held.received;
  useUIStore.setState({ notifications: [] });
  const port = backend.getPort();
  await act(async () => backend.restart());
  expect(backend.getPort()).toBe(port);
  expect(listener.result.current.generation).not.toBe(state.generation);
  await release(held, completion);
  expect(view.result.current.result).toEqual(previous.data);
  expect(useUIStore.getState().notifications).toHaveLength(0);
  state = listener.result.current; view.rerender();
  expect(view.result.current.resultStatus).toBe('stale');
  expect(view.result.current.running).toBe(false);
  expect(view.result.current.resultInputs).toEqual(inputs);
  const next = await run(view, () => backend.spectrum('exact'));
  expect(next.data!.backend_session_id).not.toBe(previous.data!.backend_session_id);
  expect(view.result.current.resultStatus).toBe('current');
  expect(view.result.current.resultIdentity?.backendGeneration).toBe(state.generation);
}, 65000);

it('clears pending state when a view missed the actual starting transition', async () => {
  let state = backendStateFromStatus(await backend.status());
  const wrapper = ({ children }: { children: React.ReactNode }) => <BackendContext.Provider value={state}>{children}</BackendContext.Provider>;
  // Only ready statuses are forwarded to this subscriber, representing a
  // renderer that was suspended during the actual starting transition.
  const source = { getBackendStatus: backend.source.getBackendStatus,
    onBackendStatus: (listener: Parameters<typeof backend.source.onBackendStatus>[0]) => backend.source.onBackendStatus(status => {
      if (status.phase === 'ready') listener(status);
    }) };
  const listener = renderHook(() => useBackendStatus(source));
  await waitFor(() => expect(listener.result.current.isReady).toBe(true));
  const view = renderHook(() => useAnalysisRunner<Spectrum>(label), { wrapper });
  const held = heldResponse(() => backend.spectrum());
  const { completion } = start(view, held.run);
  await held.received;
  await act(async () => backend.restart());
  state = listener.result.current; view.rerender();
  expect(view.result.current.running).toBe(false);
  await release(held, completion);
  expect(view.result.current.result).toBeNull();
  expect(useUIStore.getState().notifications).toHaveLength(0);
}, 65000);

it('blocks computation during the actual managed backend restart', async () => {
  const view = await mount();
  let restart!: Promise<void>;
  act(() => { restart = backend.restart(); });
  try {
    expect(view.result.current.backendAvailable).toBe(false);
    let calls = 0;
    await act(async () => view.result.current.run(() => { calls++; return backend.spectrum(); }));
    expect(calls).toBe(0);
    expect(view.result.current.error).toMatch(/not ready/);
  } finally { await act(async () => restart); }
}, 65000);

it('retains actual advisories during pending and failed analyses without rewriting saved warnings', async () => {
  const view = await mount();
  const measured = await run(view);
  expect(measured.warnings?.length).toBeGreaterThan(0);
  const held = heldResponse(() => backend.conversionFailure());
  const { completion } = start(view, held.run);
  expect(view.result.current.result?.warnings).toEqual(measured.data!.warnings);
  const failure = await release(held, completion);
  expect(view.result.current.result).toEqual(measured.data);
  expect(view.result.current.warnings).toEqual(failure.warnings);
  expect(savedAnalyses()[label].warnings).toEqual(measured.warnings);
  const nextFailure = await run(view, () => backend.spectrum('invalid'));
  expect(nextFailure.success).toBe(false);
  expect(view.result.current.warnings).toEqual(nextFailure.warnings ?? []);
  expect(view.result.current.result?.warnings).toEqual(measured.data!.warnings);
  const next = await run(view, () => backend.spectrum('exact'));
  expect(view.result.current.result).toEqual(next.data);
  expect(view.result.current.warnings).toEqual([]);
});

it('restores actual project warnings and retains them following a rejected calculation', async () => {
  const view = await mount();
  const response = await run(view);
  const snapshot = structuredClone(savedAnalyses());
  view.unmount(); restoreAnalyses(snapshot);
  const restored = await mount();
  expect(restored.result.current.result?.warnings).toEqual(response.data!.warnings);
  await run(restored, () => backend.spectrum('invalid'));
  expect(restored.result.current.result).toEqual(response.data);
  expect(restored.result.current.result?.warnings).toEqual(response.data!.warnings);
  act(() => restored.result.current.reset());
  expect(restored.result.current.warnings).toEqual([]);
  expect(restored.result.current.result).toBeNull();
});

it('owns a detached scientific response so caller mutations cannot rewrite arrays or parameters', async () => {
  const view = await mount();
  const response = await run(view);
  const original = structuredClone(response.data!);
  response.data!.parameters.dt = 99;
  response.data!.dyn_ps[0][0] = 999;
  expect(view.result.current.result?.parameters).toEqual(original.parameters);
  expect(view.result.current.result?.dyn_ps).toEqual(original.dyn_ps);
  expect(Object.isFrozen(view.result.current.result?.dyn_ps)).toBe(false);
});

it('does not let a detached view start work or cancel the remounted request', async () => {
  const first = await mount();
  const detachedRun = first.result.current.run;
  first.unmount();
  const next = await mount();
  const held = heldResponse(() => backend.spectrum());
  const { completion } = start(next, held.run);
  let calls = 0;
  await act(async () => detachedRun(() => { calls++; return backend.spectrum(); }));
  expect(calls).toBe(0);
  expect(next.result.current.running).toBe(true);
  const response = await release(held, completion);
  expect(next.result.current.result).toEqual(response.data);
});

it('retains new-generation work begun in a layout effect while keeping the older result stale', async () => {
  const initial = await backend.status();
  const loaded = deferred<void>();
  const held = heldResponse(async () => { await loaded.promise; return backend.spectrum('exact'); });
  let completion!: Promise<void>;
  const view = renderHook(() => {
    const runner = useAnalysisRunner<Spectrum>(label);
    const { run } = runner;
    const state = useBackendContext();
    React.useLayoutEffect(() => {
      if (state.isReady && state.generation !== initial.generation) {
        completion = run(held.run, { dt: 0.125, segment_size: 8 });
      }
    }, [state.generation, state.isReady, run]);
    return runner;
  }, { wrapper: Wrapper });
  await waitFor(() => expect(view.result.current.backendAvailable).toBe(true));
  await run(view);
  await act(async () => backend.restart());
  expect(view.result.current.running).toBe(true);
  expect(view.result.current.resultStatus).toBe('stale');
  loaded.resolve();
  const response = await release(held, completion);
  expect(view.result.current.result).toEqual(response.data);
  expect(view.result.current.resultInputs).toEqual({ dt: 0.125, segment_size: 8 });
  expect(view.result.current.resultIdentity?.backendGeneration).toBe((await backend.status()).generation);
  expect(view.result.current.resultStatus).toBe('current');
}, 65000);
