import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { WorkspaceActionGate } from '../electron/workspaceActionGate';
import { saveAnalysisProject } from '@/api/projectCommands';
import { refreshWorkspaceBackendState } from '@/api/workspaceBackendState';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields } from '@/api/workspaceSession';
import type { WorkspaceAction, WorkspaceActionRequest, WorkspaceState } from '@/types/workspaceCommands';
import { workspaceLifecycleBackend } from './workspaceLifecycleBackend';
import { deferred } from './analysisLifecycleSupport';

const backend = workspaceLifecycleBackend();
const originalBridge = window.electronAPI;
beforeAll(async () => backend.start());
beforeEach(() => { restoreWorkspaceSession(); resetWorkspaceChanges(); });
afterEach(() => { window.electronAPI = originalBridge; });
afterAll(async () => backend.stop());

function nativeApproval() {
  const requests: WorkspaceActionRequest[] = [];
  const fallback: Array<{ action: WorkspaceAction; state: Readonly<WorkspaceState> }> = [];
  const blocked: boolean[] = [];
  let decision = deferred<boolean>();
  const gate = new WorkspaceActionGate({
    sendRequest: request => requests.push(request),
    confirmUnavailable: async (action, state) => { fallback.push({ action, state }); return decision.promise; },
    setExecutionBlocked: value => blocked.push(value),
  });
  const sync = () => {
    const { revision, dirty, busy } = getWorkspaceChanges();
    gate.updateState({ revision, dirty, busy });
  };
  return { gate, requests, fallback, blocked, sync,
    async refresh() { const actual = await refreshWorkspaceBackendState(); sync(); return actual; },
    decide(allow: boolean) { decision.resolve(allow); decision = deferred<boolean>(); },
    approve(discard?: boolean) {
      const request = requests.at(-1)!;
      return gate.respond({ id: request.id, allow: true, revision: gate.getState().revision, discard });
    },
  };
}

it('refreshes despite a clean cached state and rejects stale approval after real measured work', async () => {
  const native = nativeApproval(); native.gate.setRendererReady(true);
  const initial = await native.refresh();
  expect(markWorkspaceSaved(captureWorkspaceRevision(), initial)).toBe(true); native.sync();
  const beginning = await backend.source.getBackendStatus();
  const perform = () => backend.restart();
  const first = native.gate.run('restart', perform);
  await Promise.resolve();
  expect(native.requests).toHaveLength(1);
  expect((await backend.source.getBackendStatus()).generation).toBe(beginning.generation);
  await backend.load('approval-measurements'); await native.refresh();
  expect(native.gate.getState().dirty).toBe(true);
  expect(await native.gate.respond({ id: native.requests[0].id, allow: true, revision: native.requests[0].revision, discard: true })).toBe(false);
  expect(await first).toBe(false);
  expect((await backend.source.getBackendStatus()).generation).toBe(beginning.generation);
  const fresh = native.gate.run('restart', perform); await Promise.resolve();
  expect(native.approve(true)).toBe(fresh);
  expect(await fresh).toBe(true);
  expect((await backend.source.getBackendStatus()).generation).toBe(beginning.generation + 1);
}, 65000);

it('coalesces duplicate native quit approval and shuts down one real process', async () => {
  const native = nativeApproval(); native.gate.setRendererReady(true);
  const state = await native.refresh(); expect(markWorkspaceSaved(captureWorkspaceRevision(), state)).toBe(true); native.sync();
  let shutdowns = 0;
  const perform = async () => { shutdowns++; await backend.stop(); };
  const quit = native.gate.run('quit', perform);
  expect(native.gate.run('quit', perform)).toBe(quit);
  expect(await native.gate.run('restart', perform)).toBe(false);
  await Promise.resolve();
  expect(shutdowns).toBe(0);
  expect(native.approve()).toBe(quit);
  expect(await quit).toBe(true);
  expect(shutdowns).toBe(1);
  expect((await backend.source.getBackendStatus()).phase).toBe('stopped');
  await backend.start();
}, 65000);

it('requires a completed real project save or explicit discard and protects its publication', async () => {
  await backend.load('approval-project');
  const native = nativeApproval(); native.gate.setRendererReady(true);
  await native.refresh();
  const initial = await backend.source.getBackendStatus();
  const perform = () => backend.restart();
  const dirty = native.gate.run('close', perform); await Promise.resolve();
  expect(await native.approve()).toBe(false); expect(await dirty).toBe(false);
  const destination = await backend.saveSelection();
  window.electronAPI = { ...originalBridge, saveGrantedFile: async () => destination } as typeof window.electronAPI;
  setWorkspaceFields({ draft: '0.125' });
  const held = await backend.hold('POST', '/api/projects/save');
  const saving = saveAnalysisProject(); await held.wait(); native.sync();
  expect(native.gate.getState().busy).toBe(true);
  const pending = native.gate.run('close', perform); await Promise.resolve();
  expect(await native.approve(true)).toBe(false); expect(await pending).toBe(false);
  expect((await backend.source.getBackendStatus()).generation).toBe(initial.generation);
  await held.release(); expect(await saving).toMatchObject({ status: 'saved', fullySaved: true }); native.sync();
  const clean = native.gate.run('close', perform); await Promise.resolve();
  expect(await native.approve()).toBe(true); expect(await clean).toBe(true);
  expect((await backend.source.getBackendStatus()).generation).toBe(initial.generation + 1);
}, 65000);

it('cancels a departed renderer approval, then requires actual explicit fallback confirmation', async () => {
  await backend.load('fallback-observation');
  const native = nativeApproval(); native.gate.setRendererReady(true); await native.refresh();
  const perform = () => backend.restart();
  const beginning = await backend.source.getBackendStatus();
  const abandoned = native.gate.run('quit', perform); await Promise.resolve();
  native.gate.setRendererReady(false);
  expect(await abandoned).toBe(false);
  expect(await native.gate.respond({ id: native.requests[0].id, allow: true, revision: native.requests[0].revision, discard: true })).toBe(false);
  const denied = native.gate.run('quit', perform); await Promise.resolve();
  expect(native.fallback).toHaveLength(1);
  native.decide(false); expect(await denied).toBe(false);
  expect((await backend.source.getBackendStatus()).generation).toBe(beginning.generation);
  const approved = native.gate.run('quit', perform); await Promise.resolve();
  native.decide(true); expect(await approved).toBe(true);
  expect((await backend.source.getBackendStatus()).generation).toBe(beginning.generation + 1);
}, 65000);

it.each(['new-publication', 'renderer-recovered'] as const)('rejects fallback approval after %s', async change => {
  await backend.load('fallback-' + change);
  const native = nativeApproval(); await native.refresh();
  const beginning = await backend.source.getBackendStatus();
  const completion = native.gate.run('quit', () => backend.restart()); await Promise.resolve();
  expect(native.fallback).toHaveLength(1);
  if (change === 'new-publication') { await backend.load('new-fallback-publication'); await native.refresh(); }
  else native.gate.setRendererReady(true);
  native.decide(true);
  expect(await completion).toBe(false);
  expect((await backend.source.getBackendStatus()).generation).toBe(beginning.generation);
});

it('blocks execution input for the entire actual retiring process lifetime', async () => {
  const native = nativeApproval(); native.gate.setRendererReady(true);
  const state = await native.refresh(); expect(markWorkspaceSaved(captureWorkspaceRevision(), state)).toBe(true); native.sync();
  const continueStop = backend.holdNextStop();
  const operation = native.gate.run('quit', () => backend.stop()); await Promise.resolve();
  expect(native.blocked).toEqual([]);
  expect(native.approve()).toBe(operation);
  await Promise.resolve();
  try {
    expect(native.blocked).toEqual([true]);
    expect((await backend.source.getBackendStatus()).phase).toBe('stopping');
  } finally { continueStop(); }
  expect(await operation).toBe(true); expect(native.blocked).toEqual([true, false]);
  await backend.start();
}, 65000);

it('restores input after an actual failed transport execution', async () => {
  const native = nativeApproval(); native.gate.setRendererReady(true);
  const state = await native.refresh(); expect(markWorkspaceSaved(captureWorkspaceRevision(), state)).toBe(true); native.sync();
  const entered = deferred<void>();
  const operation = native.gate.run('quit', async () => {
    const signal = new AbortController();
    const request = fetch(`http://127.0.0.1:${backend.getPort()}/api/data/`, { signal: signal.signal });
    entered.resolve(); signal.abort(); await request;
  });
  const rejected = expect(operation).rejects.toMatchObject({ name: 'AbortError' });
  await Promise.resolve(); expect(native.blocked).toEqual([]);
  expect(native.approve()).toBe(operation); await entered.promise;
  expect(native.blocked).toEqual([true]); await rejected;
  expect(native.blocked).toEqual([true, false]);
});
