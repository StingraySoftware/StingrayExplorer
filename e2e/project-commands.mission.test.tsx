import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { savedAnalyses, restoreAnalyses, restoredAnalysis } from '@/api/projectResults';
import { openAnalysisProject, registerProjectOpenConfirmation, saveAnalysisProject } from '@/api/projectCommands';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { captureWorkspaceRevision, getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { refreshWorkspaceBackendState } from '@/api/workspaceBackendState';
import { clearRecentProjects, recentProjects } from '@/api/recentProjects';
import NativeWorkspaceCommands from '@/components/analysis/NativeWorkspaceCommands';
import SaveProjectButton from '@/components/analysis/SaveProjectButton';
import ProjectPanel from '@/components/analysis/ProjectPanel';
import { projectCommandsBackend } from './projectCommandsBackend';

const backend = projectCommandsBackend();
const queryClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });

function checkIdentity(reference: Awaited<ReturnType<typeof backend.source>>, inspection: Awaited<ReturnType<typeof backend.inspect>>, key: 'a' | 'b') {
  const restored = inspection.identities[key];
  expect(restored.id).toBe(reference.record.resultIdentity?.resultId);
  expect(restored.source).toBe(reference.datasetId);
  expect(restored.power).toEqual((reference.record.result as { power: number[] }).power);
  expect(restored.freq).toEqual((reference.record.result as { freq: number[] }).freq);
}

beforeAll(async () => { await backend.start(); });
afterAll(async () => { await backend.stop(); });
beforeEach(async () => {
  Reflect.deleteProperty(window, 'electronAPI');
  publishBackendEpoch(null, true);
  restoreAnalyses({});
  restoreWorkspaceSession();
  resetWorkspaceChanges();
  clearRecentProjects();
  await backend.reset();
  await refreshWorkspaceBackendState();
});

describe('real workspace archives and granted project commands', () => {
  it('restores a genuine stored spectrum, identity and unsent draft before invalidating catalogue queries', async () => {
    const reference = await backend.source('a');
    const client = queryClient();
    client.setQueryData(['stored-spectrum'], reference.record.result);
    expect(await openAnalysisProject(client, reference.source)).toMatchObject({ status: 'opened' });
    expect(restoredAnalysis('Power Spectrum')).toMatchObject({ result: reference.record.result, resultInputs: reference.record.resultInputs });
    expect(savedAnalyses()['Power Spectrum'].resultIdentity?.resultId).toBe(reference.record.resultIdentity?.resultId);
    expect(savedAnalyses()['Power Spectrum'].warnings).toEqual(reference.record.warnings);
    expect(workspaceSession()).toMatchObject(reference.workspace);
    expect(client.getQueryState(['stored-spectrum'])?.isInvalidated).toBe(true);
    expect(recentProjects()).toContain(reference.source.path);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, busy: false });
    checkIdentity(reference, await backend.inspect(), 'a');
    client.clear();
  });

  it('preserves unsaved edits through a real confirmation dialog when reopening is cancelled', async () => {
    const reference = await backend.source('a');
    const count = (await backend.inspect()).openCount;
    const client = queryClient();
    setWorkspaceFields({ draft: 'unfinished measured power settings' });
    render(<QueryClientProvider client={client}><MemoryRouter>
      <NativeWorkspaceCommands onToggleSidebar={() => undefined} preferencesOpen={false} onPreferencesOpenChange={() => undefined} />
    </MemoryRouter></QueryClientProvider>);
    let opening!: ReturnType<typeof openAnalysisProject>;
    act(() => { opening = openAnalysisProject(client, reference.source); });
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    expect(await opening).toMatchObject({ status: 'cancelled' });
    expect(workspaceSession().fields).toEqual({ draft: 'unfinished measured power settings' });
    expect(getWorkspaceChanges().dirty).toBe(true);
    expect((await backend.inspect()).openCount).toBe(count);
    client.clear();
  });

  it('requires a new discard approval after the draft changes while confirmation is visible', async () => {
    const reference = await backend.source('a');
    const count = (await backend.inspect()).openCount;
    const client = queryClient();
    setWorkspaceFields({ draft: 'earlier dt' });
    render(<QueryClientProvider client={client}><MemoryRouter>
      <NativeWorkspaceCommands onToggleSidebar={() => undefined} preferencesOpen={false} onPreferencesOpenChange={() => undefined} />
    </MemoryRouter></QueryClientProvider>);
    let opening!: ReturnType<typeof openAnalysisProject>;
    act(() => { opening = openAnalysisProject(client, reference.source); });
    const discard = await screen.findByRole('button', { name: /discard changes and continue/i });
    act(() => setWorkspaceFields({ draft: 'newer dt' }));
    await userEvent.click(discard);
    expect(await screen.findByText(/workspace changed|work changed|unsaved work changed/i)).toBeInTheDocument();
    expect((await backend.inspect()).openCount).toBe(count);
    expect(workspaceSession().fields).toEqual({ draft: 'newer dt' });
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(await opening).toMatchObject({ status: 'cancelled' });
    client.clear();
  });

  it('merges two distinct observed selections without claiming that the existing workspace was saved', async () => {
    const a = await backend.source('a');
    const b = await backend.source('b');
    const client = queryClient();
    expect(await openAnalysisProject(client, a.source)).toMatchObject({ status: 'opened' });
    const stop = registerProjectOpenConfirmation(async () => ({ allow: true, revision: captureWorkspaceRevision() }));
    try {
      expect(await openAnalysisProject(client, b.source)).toMatchObject({ status: 'opened' });
      expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: false });
      const verified = await backend.inspect();
      checkIdentity(a, verified, 'a');
      checkIdentity(b, verified, 'b');
      expect(savedAnalyses()['Power Spectrum'].resultIdentity?.resultId).toBe(b.record.resultIdentity?.resultId);
    } finally { stop(); client.clear(); }
  });

  it('preserves the previous displayed result and new draft when a genuine merge response is delayed', async () => {
    const a = await backend.source('a');
    const b = await backend.source('b');
    const client = queryClient();
    expect(await openAnalysisProject(client, b.source)).toMatchObject({ status: 'opened' });
    const stop = registerProjectOpenConfirmation(async () => ({ allow: true, revision: captureWorkspaceRevision() }));
    try {
      await backend.holdOpen();
      const opening = openAnalysisProject(client, a.source);
      await backend.waitOpen();
      try {
        expect(getWorkspaceChanges().busy).toBe(true);
        setWorkspaceFields({ draft: 'the next observed-band calculation' });
      } finally { await backend.releaseOpen(); }
      expect(await opening).toMatchObject({ status: 'failed', message: expect.stringMatching(/current edits/) });
      expect(workspaceSession().fields.draft).toBe('the next observed-band calculation');
      expect(savedAnalyses()['Power Spectrum'].resultIdentity?.resultId).toBe(b.record.resultIdentity?.resultId);
      expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: false });
      const verified = await backend.inspect();
      checkIdentity(a, verified, 'a');
      checkIdentity(b, verified, 'b');
    } finally { stop(); client.clear(); }
  });

  it('accepts a real polling observation of the open operation’s own backend revision', async () => {
    const reference = await backend.source('a');
    const client = queryClient();
    await backend.holdOpen();
    const opening = openAnalysisProject(client, reference.source);
    await backend.waitOpen();
    try {
      const publication = await refreshWorkspaceBackendState();
      expect(publication.has_data).toBe(true);
    } finally { await backend.releaseOpen(); }
    expect(await opening).toMatchObject({ status: 'opened' });
    expect(getWorkspaceChanges().dirty).toBe(false);
    checkIdentity(reference, await backend.inspect(), 'a');
    client.clear();
  });

  it('rejects a valid grant from a different measured project and preserves the open result', async () => {
    const a = await backend.source('a');
    const b = await backend.source('b');
    const client = queryClient();
    expect(await openAnalysisProject(client, a.source)).toMatchObject({ status: 'opened' });
    const stop = registerProjectOpenConfirmation(async () => ({ allow: true, revision: captureWorkspaceRevision() }));
    try {
      expect(await openAnalysisProject(client, { path: b.source.path, grant: a.source.grant })).toMatchObject({ status: 'failed' });
      expect(savedAnalyses()['Power Spectrum'].resultIdentity?.resultId).toBe(a.record.resultIdentity?.resultId);
      const verified = await backend.inspect();
      checkIdentity(a, verified, 'a');
      expect(verified.identities.b).toBeUndefined();
      expect(getWorkspaceChanges().dirty).toBe(false);
    } finally { stop(); client.clear(); }
  });

  it('prevents unguarded renderer unload only while a genuine project has unsaved edits', async () => {
    const reference = await backend.source('a');
    const client = queryClient();
    expect(await openAnalysisProject(client, reference.source)).toMatchObject({ status: 'opened' });
    render(<QueryClientProvider client={client}><MemoryRouter>
      <NativeWorkspaceCommands onToggleSidebar={() => undefined} preferencesOpen={false} onPreferencesOpenChange={() => undefined} />
    </MemoryRouter></QueryClientProvider>);
    const clean = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);
    act(() => setWorkspaceFields({ draft: 'next measured power settings' }));
    const unsaved = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(unsaved);
    expect(unsaved.defaultPrevented).toBe(true);
    checkIdentity(reference, await backend.inspect(), 'a');
    client.clear();
  });

  it('keeps unsent settings and provenance if the actual native save bridge is unavailable', async () => {
    const reference = await backend.source('a');
    const client = queryClient();
    expect(await openAnalysisProject(client, reference.source)).toMatchObject({ status: 'opened' });
    setWorkspaceFields({ draft: 'unsubmitted settings' });
    render(<QueryClientProvider client={client}><MemoryRouter><ProjectPanel /><SaveProjectButton /></MemoryRouter></QueryClientProvider>);
    const buttons = screen.getAllByRole('button', { name: 'Save analysis project' });
    await userEvent.click(buttons[0]);
    expect(await screen.findByText('The native save dialog is unavailable.')).toBeInTheDocument();
    expect(await saveAnalysisProject()).toMatchObject({ status: 'failed', message: 'The native save dialog is unavailable.' });
    expect(workspaceSession().fields.draft).toBe('unsubmitted settings');
    expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: false });
    checkIdentity(reference, await backend.inspect(), 'a');
    client.clear();
  });
});
