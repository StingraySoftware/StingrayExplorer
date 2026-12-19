import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Outlet, RouterProvider, createMemoryRouter } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { useLogStore } from '@/store/logStore';
import RouteErrorView, { withPageErrorBoundary } from '@/components/common/RouteErrorView';
import { openAnalysisProject, registerProjectOpenConfirmation } from '@/api/projectCommands';
import { restoreAnalyses, savedAnalyses, type SavedAnalysis } from '@/api/projectResults';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession, type WorkspaceSession } from '@/api/workspaceSession';
import { captureWorkspaceRevision, getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { refreshWorkspaceBackendState } from '@/api/workspaceBackendState';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { projectCommandsBackend } from './projectCommandsBackend';

const backend = projectCommandsBackend();
const Shell = () => <div><nav>Application shell</nav><Outlet /></div>;
const label = 'Power Spectrum';
let client: QueryClient;

beforeAll(async () => backend.start());
beforeEach(async () => {
  publishBackendEpoch(null, true);
  useLogStore.getState().clearLogs();
  restoreAnalyses({}); restoreWorkspaceSession(); resetWorkspaceChanges();
  await backend.reset(); await refreshWorkspaceBackendState();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});
afterEach(() => { cleanup(); client.clear(); });
afterAll(async () => backend.stop());

async function openMeasured() {
  const reference = await backend.source('a');
  expect(await openAnalysisProject(client, reference.source)).toMatchObject({ status: 'opened' });
  expect((await backend.inspect()).identities.a.id).toBe(reference.record.resultIdentity?.resultId);
  return reference;
}

function renderAt(path: string, record: SavedAnalysis) {
  function BrokenScientificPage() {
    // Deliberately corrupt only a real saved result's launch metadata. The
    // production restoration validator throws before changing the workspace.
    restoreAnalyses({ [label]: { ...record, resultIdentity: { ...record.resultIdentity!, backendGeneration: -1 } } });
    return <p>Invalid metadata accepted</p>;
  }
  const router = createMemoryRouter([{
    path: '/', element: <Shell />, errorElement: <RouteErrorView scope="app" />,
    children: [withPageErrorBoundary([
      { index: true, element: <p>Home page</p> },
      { path: 'broken', element: <BrokenScientificPage /> },
    ])],
  }], { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}

it('keeps the shell, measured analysis and original draft when real metadata validation throws during rendering', async () => {
  const reference = await openMeasured();
  const before = savedAnalyses();
  const draft = workspaceSession();
  renderAt('/broken', before[label]);
  expect(screen.getByText('Application shell')).toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('This page stopped working');
  expect(screen.getByRole('alert')).toHaveTextContent('Invalid saved analysis identity');
  expect(useLogStore.getState().logs).toEqual(expect.arrayContaining([
    expect.objectContaining({ level: 'error', source: 'frontend', message: expect.stringContaining('Invalid saved analysis identity') }),
  ]));
  expect(savedAnalyses()).toEqual(before);
  expect(workspaceSession()).toEqual(draft);
  const actual = await backend.inspect();
  expect(actual.identities.a.id).toBe(reference.record.resultIdentity?.resultId);
  expect(actual.identities.a.power).toEqual((reference.record.result as { power: number[] }).power);
});

it('recovers navigation to Home and retains the actual draft and loaded product after returning to the invalid page', async () => {
  await openMeasured();
  const before = savedAnalyses();
  setWorkspaceFields({ 'QuickLook/PowerSpectrum:dt': '0.25 unfinished' });
  const router = renderAt('/broken', before[label]);
  await userEvent.click(screen.getByRole('button', { name: /go to home/i }));
  expect(router.state.location.pathname).toBe('/');
  expect(screen.getByText('Home page')).toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  await act(() => router.navigate('/broken'));
  expect(screen.getByRole('alert')).toHaveTextContent('Invalid saved analysis identity');
  expect(savedAnalyses()).toEqual(before);
  expect(workspaceSession().fields['QuickLook/PowerSpectrum:dt']).toBe('0.25 unfinished');
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('guards real unsaved edits and an in-flight granted project operation when a layout metadata error removes the normal guard', async () => {
  const reference = await openMeasured();
  const original = workspaceSession();
  function BrokenLayout() {
    // Actual archive metadata with a deliberately unsupported version.
    restoreWorkspaceSession({ ...reference.workspace, version: 2 } as unknown as WorkspaceSession);
    return <p>Invalid workspace accepted</p>;
  }
  const router = createMemoryRouter([{ path: '/', element: <BrokenLayout />, errorElement: <RouteErrorView scope="app" /> }]);
  render(<RouterProvider router={router} />);
  expect(screen.getByRole('alert')).toHaveTextContent('Stingray Explorer stopped working');
  expect(screen.getByRole('alert')).toHaveTextContent('Unsupported workspace session');
  expect(workspaceSession()).toEqual(original);
  const unload = () => {
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  expect(getWorkspaceChanges().dirty).toBe(false);
  expect(unload()).toBe(false);
  setWorkspaceFields({ 'QuickLook/PowerSpectrum:dt': '0.5 unfinished' });
  expect(unload()).toBe(true);
  const confirm = registerProjectOpenConfirmation(async () => ({ allow: true, revision: captureWorkspaceRevision() }));
  const next = await backend.source('b');
  await backend.holdOpen();
  const opening = openAnalysisProject(client, next.source);
  try {
    await backend.waitOpen();
    expect(getWorkspaceChanges().busy).toBe(true);
    expect(unload()).toBe(true);
  } finally { await backend.releaseOpen(); await opening; confirm(); }
  expect((await backend.inspect()).identities.b.id).toBe(next.record.resultIdentity?.resultId);
  expect(getWorkspaceChanges().busy).toBe(false);
  cleanup();
  expect(unload()).toBe(false);
});
