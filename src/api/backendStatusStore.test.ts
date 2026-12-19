import { describe, expect, it } from 'vitest';
import { BackendStatusStore } from '../../electron/backendStatus';
import { backendStateFromStatus } from '@/hooks/useBackendStatus';
import type { BackendStatus } from '@/types/backendStatus';

describe('BackendStatusStore', () => {
  it('withdraws the port during shutdown without declaring the process dead', () => {
    const store = new BackendStatusStore(() => undefined);
    const ready = store.publish({ phase: 'ready', port: 52123 });
    const stopping = store.publish({ phase: 'stopping' });
    expect(stopping).toEqual({
      generation: ready.generation, revision: ready.revision + 1,
      phase: 'stopping', port: null, error: null,
    });
    expect(backendStateFromStatus(stopping)).toEqual({
      generation: ready.generation, phase: 'stopping', port: null, error: null, isReady: false,
    });
    expect(store.publish({ phase: 'error', error: 'Shutdown failed' })).toMatchObject({
      generation: ready.generation, phase: 'error', error: 'Shutdown failed',
    });
  });

  it('owns an atomic, monotonically revisioned lifecycle snapshot', () => {
    const observed: BackendStatus[] = [];
    const store = new BackendStatusStore(next => observed.push(next));

    expect(store.getSnapshot()).toEqual({
      revision: 0,
      generation: 0,
      phase: 'stopped',
      port: null,
      error: null,
    });

    expect(store.publish({ phase: 'starting' })).toEqual({
      revision: 1,
      generation: 1,
      phase: 'starting',
      port: null,
      error: null,
    });
    expect(store.publish({ phase: 'ready', port: 54321 })).toEqual({
      revision: 2,
      generation: 1,
      phase: 'ready',
      port: 54321,
      error: null,
    });
    expect(store.publish({ phase: 'error', error: 'backend failed' })).toEqual({
      revision: 3,
      generation: 1,
      phase: 'error',
      port: null,
      error: 'backend failed',
    });

    expect(observed).toHaveLength(3);
    expect(observed.at(-1)).toEqual(store.getSnapshot());
  });

  it('does not expose its stored snapshot for external mutation', () => {
    const store = new BackendStatusStore(() => undefined);
    const snapshot = store.publish({ phase: 'ready', port: 49152 });
    snapshot.phase = 'stopped';
    snapshot.port = null;

    expect(store.getSnapshot()).toEqual({
      revision: 1,
      generation: 1,
      phase: 'ready',
      port: 49152,
      error: null,
    });
  });

  it('changes generation for a new launch even when the same port is reused', () => {
    const store = new BackendStatusStore(() => undefined);
    store.publish({ phase: 'starting' });
    const first = store.publish({ phase: 'ready', port: 54321 });
    store.publish({ phase: 'starting' });
    const replacement = store.publish({ phase: 'ready', port: 54321 });

    expect(first.generation).toBe(1);
    expect(replacement.generation).toBe(2);
    expect(first.port).toBe(replacement.port);
    expect(replacement.revision).toBeGreaterThan(first.revision);
  });

  it('keeps one generation across duplicate starting, ready, and terminal notifications', () => {
    const store = new BackendStatusStore(() => undefined);
    store.publish({ phase: 'starting' });
    expect(store.publish({ phase: 'starting' }).generation).toBe(1);
    expect(store.publish({ phase: 'ready', port: 54321 }).generation).toBe(1);
    expect(store.publish({ phase: 'ready', port: 54321 }).generation).toBe(1);
    expect(store.publish({ phase: 'error', error: 'lost process' }).generation).toBe(1);
    expect(store.publish({ phase: 'stopped' }).generation).toBe(1);
    expect(store.publish({ phase: 'starting' }).generation).toBe(2);
  });

  it('does not expose its generation for mutation through returned snapshots', () => {
    const store = new BackendStatusStore(() => undefined);
    const snapshot = store.publish({ phase: 'starting' });
    snapshot.generation = 99;
    expect(store.getSnapshot().generation).toBe(1);
  });

  it('invalidates an unfinished launch when an explicit replacement begins', () => {
    const store = new BackendStatusStore(() => undefined);
    expect(store.publish({ phase: 'starting', newGeneration: true }).generation).toBe(1);
    expect(store.publish({ phase: 'starting', newGeneration: true }).generation).toBe(2);
    expect(store.publish({ phase: 'ready', port: 54321 }).generation).toBe(2);
  });
});
