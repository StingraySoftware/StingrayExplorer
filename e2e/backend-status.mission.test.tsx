import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { StrictMode } from 'react';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { useBackendStatus } from '@/hooks/useBackendStatus';
import type { BackendStatus, BackendStatusSource } from '@/types/backendStatus';
import { actualJobBackend } from './jobStreamBackend';
import { deferred } from './analysisLifecycleSupport';
import { BackendLifecycle } from '../electron/backendLifecycle';
import { BackendStatusStore } from '../electron/backendStatus';

const backend = actualJobBackend('tests.serve_workspace_lifecycle');
beforeAll(async () => backend.start());
afterEach(() => cleanup());
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

/** Observe and delay actual status-store traffic as it crosses the renderer boundary. */
function observedSource(read = () => backend.source.getBackendStatus(), shouldDeliver = (_status: BackendStatus) => true) {
  const actions: string[] = [];
  const listeners = new Set<(status: BackendStatus) => void>();
  const source: BackendStatusSource = {
    getBackendStatus() { actions.push('snapshot'); return read(); },
    onBackendStatus(listener) {
      actions.push('subscribe'); listeners.add(listener);
      const unsubscribe = backend.source.onBackendStatus(status => { if (shouldDeliver(status)) listener(status); });
      return () => { actions.push('unsubscribe'); listeners.delete(listener); unsubscribe(); };
    },
  };
  return { source, actions, listeners };
}

it('recovers the actual ready snapshot after the readiness event already occurred', async () => {
  const source = observedSource();
  const actual = await backend.source.getBackendStatus();
  const view = renderHook(() => useBackendStatus(source.source));
  await waitFor(() => expect(view.result.current).toMatchObject({ generation: actual.generation, port: actual.port, isReady: true, error: null }));
  expect(source.actions.slice(0, 2)).toEqual(['subscribe', 'snapshot']);
});

it('does not let a delayed actual starting snapshot overwrite a newer ready event', async () => {
  const continueStop = backend.holdNextStop();
  const restarting = backend.restart();
  const held = await backend.source.getBackendStatus();
  expect(held.phase).toBe('starting');
  const snapshot = deferred<BackendStatus>();
  const source = observedSource(() => snapshot.promise);
  const view = renderHook(() => useBackendStatus(source.source));
  try { expect(view.result.current.isReady).toBe(false); } finally {
    continueStop(); await act(async () => restarting);
  }
  const ready = await backend.source.getBackendStatus();
  expect(ready.generation).toBe(held.generation);
  expect(ready.revision).toBeGreaterThan(held.revision);
  expect(view.result.current).toMatchObject({ port: ready.port, isReady: true, error: null });
  await act(async () => snapshot.resolve(held));
  expect(view.result.current).toMatchObject({ port: ready.port, isReady: true, error: null });
}, 65000);

it('recovers actual unexpected-exit errors after reload and restores ready state through restart', async () => {
  const source = observedSource();
  const view = renderHook(() => useBackendStatus(source.source));
  await waitFor(() => expect(view.result.current.isReady).toBe(true));
  await act(async () => backend.exitUnexpectedly());
  const error = await backend.source.getBackendStatus();
  expect(error.phase).toBe('error');
  expect(view.result.current).toMatchObject({ phase: 'error', port: null, isReady: false, error: error.error });
  view.unmount();
  const reloaded = renderHook(() => useBackendStatus(source.source));
  await waitFor(() => expect(reloaded.result.current).toMatchObject({ phase: 'error', port: null, isReady: false, error: error.error }));
  const continueStop = backend.holdNextStop();
  let restarting!: Promise<void>;
  act(() => { restarting = backend.restart(); });
  try { expect(reloaded.result.current).toMatchObject({ phase: 'starting', port: null, isReady: false, error: null }); }
  finally { continueStop(); await act(async () => restarting); }
  expect(reloaded.result.current).toMatchObject({ generation: error.generation + 1, port: backend.getPort(), isReady: true, error: null });
}, 65000);

it('maps a genuine backend launch failure to its supplied not-ready error', async () => {
  const listeners = new Set<(status: BackendStatus) => void>();
  const store = new BackendStatusStore(status => {
    for (const listener of listeners) listener(status);
  });
  const source: BackendStatusSource = {
    getBackendStatus: async () => store.getSnapshot(),
    onBackendStatus: listener => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
  const errors: unknown[] = [];
  const lifecycle = new BackendLifecycle({
    create() {
      let completed: Promise<unknown[]> | undefined;
      return {
        async start() {
          // The existing real backend owns this bound port. A second actual
          // Python launch must fail its socket bind before announcing readiness.
          const process = spawn('python', ['-B', '-m', 'tests.serve_workspace_lifecycle', String(backend.getPort())],
            { cwd: 'python-backend', stdio: ['pipe', 'pipe', 'pipe'] });
          process.stdout.resume(); process.stderr.resume();
          completed = once(process, 'close');
          const [code] = await completed;
          expect(code).not.toBe(0);
          throw new Error(`Backend stopped before readiness (exit ${code})`);
        },
        async stop() { await completed; },
        getPort: () => backend.getPort(),
        getIsRunning: () => false,
      };
    },
    publish: transition => store.publish(transition),
    onError: error => errors.push(error),
  });
  const view = renderHook(() => useBackendStatus(source));
  await act(async () => lifecycle.start());
  expect(errors).toHaveLength(1);
  const actual = store.getSnapshot();
  expect(actual.phase).toBe('error');
  expect(actual.error).toMatch(/exit [1-9]/);
  expect(view.result.current).toMatchObject({ isReady: false, port: null, error: actual.error });
  await act(async () => lifecycle.stop());
}, 65000);

it('ignores a late abandoned StrictMode snapshot and removes both actual listeners', async () => {
  const abandoned = deferred<BackendStatus>();
  let reads = 0;
  let deliver = true;
  const source = observedSource(() => ++reads === 1 ? abandoned.promise : backend.source.getBackendStatus(), () => deliver);
  const view = renderHook(() => useBackendStatus(source.source), { wrapper: StrictMode });
  await waitFor(() => expect(view.result.current.isReady).toBe(true));
  expect(source.actions.filter(action => action === 'subscribe')).toHaveLength(2);
  expect(source.listeners.size).toBe(1);
  const ready = await backend.source.getBackendStatus();
  // Suspend this observer's event delivery to model a renderer IPC race.
  // The abandoned snapshot now receives an actual later process-exit state.
  deliver = false;
  await backend.exitUnexpectedly();
  const later = await backend.source.getBackendStatus();
  expect(later.phase).toBe('error'); expect(later.revision).toBeGreaterThan(ready.revision);
  await act(async () => abandoned.resolve(later));
  expect(view.result.current).toMatchObject({ port: ready.port, isReady: true, error: null });
  view.unmount();
  expect(source.listeners.size).toBe(0);
  expect(source.actions.filter(action => action === 'unsubscribe')).toHaveLength(2);
  await backend.restart();
}, 65000);

it('handles a genuinely rejected transport handshake without an unhandled rejection', async () => {
  const errors: unknown[] = [];
  const onUnhandled = (event: PromiseRejectionEvent) => errors.push(event.reason);
  window.addEventListener('unhandledrejection', onUnhandled);
  const rejected = deferred<void>();
  const source = observedSource(async () => {
    const controller = new AbortController();
    const request = fetch(`http://127.0.0.1:${backend.getPort()}/api/data/`, { signal: controller.signal });
    controller.abort();
    try { await request; } finally { rejected.resolve(); }
    return backend.source.getBackendStatus();
  });
  try {
    const view = renderHook(() => useBackendStatus(source.source));
    await act(async () => rejected.promise);
    expect(view.result.current).toMatchObject({ port: null, isReady: false, error: null });
    expect(errors).toEqual([]);
    expect(source.actions.filter(action => action === 'snapshot')).toHaveLength(1);
  } finally { window.removeEventListener('unhandledrejection', onUnhandled); }
});

it('preserves actual same-port launch identity when the observer misses starting', async () => {
  let synchronousGeneration: number | null = null;
  let synchronousVersion = 0;
  const initial = await backend.source.getBackendStatus();
  const original = observedSource(undefined, status => status.phase === 'ready');
  const source: BackendStatusSource = {
    getBackendStatus: original.source.getBackendStatus,
    onBackendStatus(listener) {
      return original.source.onBackendStatus(status => {
        listener(status);
        synchronousGeneration = captureBackendEpoch().generation;
        synchronousVersion = captureBackendEpoch().version;
      });
    },
  };
  const view = renderHook(() => useBackendStatus(source));
  await waitFor(() => expect(view.result.current.generation).toBe(initial.generation));
  const previous = captureBackendEpoch();
  await act(async () => backend.restart());
  expect(synchronousGeneration).toBe(initial.generation + 1);
  expect(synchronousVersion).toBeGreaterThan(previous.version);
  expect(view.result.current).toMatchObject({ generation: initial.generation + 1, phase: 'ready', port: initial.port, isReady: true });
}, 65000);

it('rejects deliberate decreasing-generation metadata even when its revision is larger', async () => {
  const old = await backend.source.getBackendStatus();
  await backend.restart();
  const latest = await backend.source.getBackendStatus();
  const source = observedSource();
  const view = renderHook(() => useBackendStatus(source.source));
  await waitFor(() => expect(view.result.current.generation).toBe(latest.generation));
  // Only protocol revision metadata is corrupted: this represents an invalid
  // late message from the real earlier launch, not any scientific payload.
  act(() => { for (const listener of source.listeners) listener({ ...old, revision: latest.revision + 1 }); });
  expect(view.result.current).toMatchObject({ generation: latest.generation, phase: 'ready', port: latest.port, error: null });
}, 65000);
