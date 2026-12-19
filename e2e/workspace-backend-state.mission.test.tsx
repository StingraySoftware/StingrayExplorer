import { afterAll, beforeAll, beforeEach, expect, it } from 'vitest';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { detachedBackendWorkspaceState, refreshWorkspaceBackendState, sameBackendWorkspaceState, validateBackendWorkspaceState } from '@/api/workspaceBackendState';
import { workspaceLifecycleBackend } from './workspaceLifecycleBackend';

const backend = workspaceLifecycleBackend();
beforeAll(async () => backend.start());
beforeEach(() => resetWorkspaceChanges());
afterAll(async () => backend.stop());

it('recognizes actual loaded backend objects without a mounted analysis page', async () => {
  await backend.load('recognized-measured');
  const actual = await backend.status();
  expect(actual.success).toBe(true);
  expect(await refreshWorkspaceBackendState()).toEqual(actual.data);
  expect(actual.data).toMatchObject({ has_data: true, counts: { event_lists: 1 }, active_jobs: 0 });
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('does not let an actual older guard response overwrite a newer publication', async () => {
  const first = await refreshWorkspaceBackendState();
  const hold = await backend.hold('GET', '/api/projects/status');
  const older = refreshWorkspaceBackendState();
  const rejected = expect(older).rejects.toThrow(/newer workspace check/);
  await hold.wait();
  await backend.load('newer-publication');
  const latest = await refreshWorkspaceBackendState();
  expect(latest.state_revision).toBeGreaterThan(first.state_revision);
  await hold.release(); await rejected;
  expect(markWorkspaceSaved(captureWorkspaceRevision(), first)).toBe(false);
  expect(markWorkspaceSaved(captureWorkspaceRevision(), latest)).toBe(true);
});

it('accepts identical overlapping actual observations without modifying a saved workspace', async () => {
  const hold = await backend.hold('GET', '/api/projects/status');
  const older = refreshWorkspaceBackendState();
  await hold.wait();
  const latest = await refreshWorkspaceBackendState();
  expect(markWorkspaceSaved(captureWorkspaceRevision(), latest)).toBe(true);
  const saved = getWorkspaceChanges();
  await hold.release();
  const reused = await older;
  expect(reused).toEqual(latest);
  expect(reused).not.toBe(latest);
  expect(reused.counts).not.toBe(latest.counts);
  expect(Object.isFrozen(reused)).toBe(true);
  expect(Object.isFrozen(reused.counts)).toBe(true);
  expect(getWorkspaceChanges()).toEqual(saved);
});

it('fails closed when the earlier request observes a genuinely higher backend revision', async () => {
  const hold = await backend.hold('GET', '/api/projects/status', 'before');
  const older = refreshWorkspaceBackendState();
  const rejected = expect(older).rejects.toThrow(/newer workspace check/);
  await hold.wait();
  const latest = await refreshWorkspaceBackendState();
  await backend.load('later-measurement');
  await hold.release(); await rejected;
  const current = await refreshWorkspaceBackendState();
  expect(current.state_revision).toBeGreaterThan(latest.state_revision);
});

it('rejects disagreeing actual active-job counts even before a publication changes the state revision', async () => {
  const hold = await backend.hold('GET', '/api/projects/status');
  const older = refreshWorkspaceBackendState();
  const rejected = expect(older).rejects.toThrow(/newer workspace check/);
  await hold.wait();
  const before = (await backend.status()).data!;
  await backend.load('running-observation', true);
  try {
    const active = await refreshWorkspaceBackendState();
    expect(active.state_revision).toBe(before.state_revision);
    expect(active.active_jobs).toBe(1);
    expect(getWorkspaceChanges().pending).toBe(true);
    await hold.release(); await rejected;
  } finally { await backend.command('finish', { name: 'running-observation' }); }
});

it('rejects old-epoch guard responses even when the accepted state was identical', async () => {
  const hold = await backend.hold('GET', '/api/projects/status');
  const older = refreshWorkspaceBackendState();
  const rejected = expect(older).rejects.toThrow(/backend changed/);
  await hold.wait();
  const latest = await refreshWorkspaceBackendState();
  const continueStop = backend.holdNextStop();
  const restart = backend.restart();
  try { await hold.release(); await rejected; } finally { continueStop(); await restart; }
  resetWorkspaceChanges();
  const replacement = await refreshWorkspaceBackendState();
  expect(replacement.backend_session_id).not.toBe(latest.backend_session_id);
  expect(replacement.has_data).toBe(false);
  expect(getWorkspaceChanges().dirty).toBe(false);
}, 65000);

it('rejects malformed or discordant metadata using an actual measured workspace status', async () => {
  await backend.load('metadata-observation');
  const input = (await backend.status()).data!;
  validateBackendWorkspaceState(input);
  const cached = detachedBackendWorkspaceState(input);
  expect(Object.isFrozen(cached)).toBe(true);
  expect(Object.isFrozen(cached.counts)).toBe(true);
  expect(() => { cached.counts.event_lists = 999; }).toThrow();

  const reordered = { ...input, counts: Object.fromEntries(Object.entries(input.counts).reverse()), active_jobs: undefined };
  expect(sameBackendWorkspaceState(input, reordered)).toBe(true);
  // Deliberate authority metadata corruption at the pure comparison and
  // validation boundaries. No HTTP body or scientific array is manufactured.
  for (const different of [
    { ...input, state_revision: input.state_revision + 1 },
    { ...input, backend_session_id: 'other-session' },
    { ...input, active_jobs: 1 },
    { ...input, has_data: !input.has_data },
    { ...input, counts: { ...input.counts, event_lists: input.counts.event_lists + 1 } },
    { ...input, counts: { ...input.counts, unrelated_key: 0 } },
  ]) expect(sameBackendWorkspaceState(input, different)).toBe(false);
  for (const invalid of [
    { ...input, backend_session_id: '' },
    { ...input, state_revision: -1 },
    { ...input, active_jobs: -1 },
    { ...input, counts: { ...input.counts, event_lists: Number.NaN } },
  ]) expect(() => validateBackendWorkspaceState(invalid)).toThrow(/invalid workspace status/);
  input.counts.event_lists = 999;
  expect(cached.counts.event_lists).not.toBe(input.counts.event_lists);
});
