import { existsSync } from 'node:fs';
import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { dataApi } from '@/api/dataApi';
import { jobApi } from '@/api/jobApi';
import { isAwaitingAnalysisResult } from '@/api/backgroundJobs';
import { PULSAR_LABELS, pulsarSessions, type PulsarOperation } from '@/api/pulsarSession';
import { PULSAR_DRAFT_KEYS } from '@/api/pulsarDraft';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import type { PulsarAnalysisRequest, PulsarView } from '@/types/pulsar';
import PulsarWorkbench from '@/pages/Pulsar/PulsarWorkbench';
import { matchesReturnedPulsarProduct } from '@/pages/Pulsar/usePulsarAuthority';
import historical from '@/test/nustarPulsarUnderflow.json';
import { nustarPulsarBackend } from './nustarPulsarBackend';

const available = existsSync('/Volumes/data/StingrayExplorer/mission-observations/nustar/30001023002/nu30001023002A01_cl.evt.gz')
  || existsSync('python-backend/tests/fixtures/nu30001023002A01_cl.evt.gz');
const backend = nustarPulsarBackend(true);
const operations = ['search', 'fold', 'phaseogram'] as const;
const routes = { search: '/pulsar/search', fold: '/pulsar/folding', phaseogram: '/pulsar/phaseogram' };
const labels = {
  search: { run: 'Search periods', cancel: 'Cancel search', region: 'Pulsar search result' },
  fold: { run: 'Fold events', cancel: 'Cancel folding', region: 'Pulsar folding result' },
  phaseogram: { run: 'Create phaseogram', cancel: 'Cancel phaseogram', region: 'Pulsar phaseogram result' },
};
const clients: QueryClient[] = [];
let heldJobId: string | undefined;

beforeAll(async () => { if (available) await backend.start(); });
afterEach(async () => {
  if (available) await backend.command('release-result');
  cleanup();
  for (const client of clients.splice(0)) client.clear();
});
afterAll(async () => {
  if (available) await backend.stop();
  publishBackendEpoch(null, true);
});

function mount(operation: PulsarOperation) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter initialEntries={[routes[operation]]}><Routes>
        {operations.map(current => <Route key={current} path={routes[current]} element={<><Link to="/away">Leave Pulsar</Link><PulsarWorkbench key={current} operation={current} /></>} />)}
        <Route path="/away" element={<>{operations.map(current => <Link key={current} to={routes[current]}>Return to {current}</Link>)}</>} />
      </Routes></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}
const button = (operation: PulsarOperation) => screen.getByRole('button', { name: labels[operation].run });
const stored = (operation: PulsarOperation) => savedAnalyses()[PULSAR_LABELS[operation]];
const savedView = (operation: PulsarOperation) => historical[operation] as unknown as PulsarView;
const nameFor = (operation: PulsarOperation, index: number) => `authority-${operation}-${index}`;
function change(label: string, value: string) { fireEvent.change(screen.getByLabelText(label), { target: { value } }); }
async function select(name = 'magnetar-slice') {
  const selector = await screen.findByRole('combobox', { name: 'Event list' });
  await waitFor(() => expect(selector).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(selector);
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name}\\s`) }));
}
async function configure(operation: PulsarOperation, index: number) {
  await select();
  change('Store result as', nameFor(operation, index));
  await waitFor(() => expect(button(operation)).toBeEnabled());
}
async function jobs() { const response = await jobApi.listJobs(); expect(response.success, response.message).toBe(true); return response.data ?? []; }
async function reads() { return await backend.command('result-reads', /^result reads \d+$/); }
async function waitSettled() { await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false), { timeout: 45_000 }); }
function restore(operation: PulsarOperation, value = savedView(operation)) {
  restoreAnalyses({ [PULSAR_LABELS[operation]]: {
    result: value, resultInputs: value.settings.requested as unknown as Readonly<Record<string, unknown>>,
    resultIdentity: { resultId: value.result_id, backendSessionId: value.backend_session_id, backendGeneration: 1, completedAt: value.created_at },
    warnings: [], stale: true,
  } });
}
async function holdCompleted(operation: PulsarOperation) {
  await waitFor(() => expect(button(operation)).toBeEnabled());
  await backend.command('hold-result', 'result armed');
  const held = backend.waitForLine('result held');
  await userEvent.click(button(operation));
  try {
    await act(async () => { await held; });
  } catch (error) {
    const observed = pulsarSessions[operation].job();
    throw new Error(`Real ${operation} result did not reach the authority gate; job ${observed?.id}: ${observed?.status} (${observed?.progress_message})`, { cause: error });
  }
  heldJobId = pulsarSessions[operation].job()?.id;
  expect(heldJobId).toBeTruthy();
  expect(isAwaitingAnalysisResult(heldJobId!)).toBe(true);
  expect(getWorkspaceChanges().pending).toBe(true);
}
async function releaseCompleted() {
  await backend.command('release-result');
  await waitFor(() => expect(isAwaitingAnalysisResult(heldJobId!)).toBe(false), { timeout: 20_000 });
  heldJobId = undefined;
  await waitSettled();
}

it.skipIf(!available).each(operations)('fences stale %s DOM handlers and restored results without submitting', async operation => {
  const before = await jobs();
  const beforeReads = await reads();
  const page = mount(operation);
  await configure(operation, 0);
  const key = PULSAR_DRAFT_KEYS[operation];
  const previous = workspaceSession().fields[key] as Record<string, unknown>;
  const old = button(operation);
  act(() => {
    setWorkspaceFields({ [key]: { ...previous, nbin: '' } });
    expect(old).toBeEnabled(); fireEvent.click(old);
  });
  expect(screen.getByLabelText('Phase bins')).toHaveValue('');
  change('Phase bins', '32');
  const restoredButton = button(operation);
  act(() => { restore(operation); expect(restoredButton).toBeEnabled(); fireEvent.click(restoredButton); });
  const region = await screen.findByRole('region', { name: labels[operation].region });
  expect(within(region).getByText(/Read-only/)).toBeInTheDocument();
  if (operation === 'search') {
    expect(screen.getByRole('button', { name: 'Fold candidate 1' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Phaseogram candidate 1' })).toBeDisabled();
  }
  expect(stored(operation)?.resultIdentity?.resultId).toBe(savedView(operation).result_id);
  const restartButton = button(operation);
  act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); expect(restartButton).toBeEnabled(); fireEvent.click(restartButton); });
  page.unmount();
  mount(operation);
  expect(await screen.findByText(`Result ID: ${savedView(operation).result_id}`, { exact: true })).toBeVisible();
  expect(screen.getByText(/Read-only Pulsar snapshot/)).toBeVisible();
  expect(await jobs()).toEqual(before);
  expect(await reads()).toEqual(beforeReads);
  expect(getWorkspaceChanges().pending).toBe(false);
}, 40_000);

it.skipIf(!available).each(operations)('attaches only a still-authoritative real %s completion', async operation => {
  mount(operation);
  await configure(operation, 1);
  await holdCompleted(operation);
  change('Store result as', 'unsent-separate-analysis');
  change('Reference epoch (s)', '133623621.000000000000001');
  await userEvent.click(screen.getByRole('link', { name: 'Leave Pulsar' }));
  await releaseCompleted();
  const completed = stored(operation)?.result as PulsarView;
  expect(completed.name).toBe(nameFor(operation, 1));
  expect(completed.input_snapshot.event_count).toBe(212);
  expect(stored(operation)?.resultInputs).toMatchObject({ output_name: nameFor(operation, 1), reference_time: null });
  const submitted = completed.settings.requested as PulsarAnalysisRequest;
  expect(matchesReturnedPulsarProduct(completed, completed.kind, submitted)).toBe(true);
  const other = (await dataApi.listEventLists()).data!.find(item => item.name === 'nicer')!;
  // The actual measured product does not authorize either another catalogue
  // identity or an explicitly different user timing solution.
  expect(matchesReturnedPulsarProduct(completed, completed.kind, { ...submitted, expected_event_list_id: other.dataset_id! })).toBe(false);
  expect(matchesReturnedPulsarProduct(completed, completed.kind, { ...submitted, reference_time: completed.settings.effective.reference_time })).toBe(false);
  await userEvent.click(screen.getByRole('link', { name: `Return to ${operation}` }));
  expect(await screen.findByText(`Result ID: ${completed.result_id}`, { exact: true })).toBeInTheDocument();
  expect(screen.getByLabelText('Store result as')).toHaveValue('unsent-separate-analysis');
  expect(screen.getByLabelText('Reference epoch (s)')).toHaveValue('133623621.000000000000001');
  if (completed.kind === 'pulsar_search') {
    const candidate = completed.candidates[0];
    if (!candidate) throw new Error('Missing actual candidate');
    for (const destination of ['fold', 'phaseogram'] as const) {
      const handoff = () => screen.getByRole('button', { name: destination === 'fold' ? 'Fold candidate 1' : 'Phaseogram candidate 1' });
      await waitFor(() => expect(handoff()).toBeEnabled());
      await userEvent.click(handoff());
      await waitFor(() => expect(button(destination)).toBeEnabled());
      expect(screen.getByLabelText('Frequency (Hz)')).toHaveValue(String(candidate.frequency));
      expect(screen.getByLabelText('Reference epoch (s)')).toHaveValue(completed.settings.effective.reference_time);
      expect(workspaceSession().fields[PULSAR_DRAFT_KEYS[destination]]).toMatchObject({
        selectedSource: JSON.stringify([completed.source_event_list.name, completed.source_event_list.result_id]),
        referenceTime: completed.settings.effective.reference_time, frequency: String(candidate.frequency), nbin: '32',
      });
      await userEvent.click(screen.getByRole('link', { name: 'Leave Pulsar' }));
      await userEvent.click(screen.getByRole('link', { name: 'Return to search' }));
    }
  }
  change('Reference epoch (s)', '');
  change('Store result as', nameFor(operation, 2));
  await holdCompleted(operation);
  await select('nicer'); await select();
  await releaseCompleted();
  expect(stored(operation)?.resultIdentity?.resultId).toBe(completed.result_id);

  change('Store result as', nameFor(operation, 3));
  await holdCompleted(operation);
  await userEvent.click(screen.getByRole('link', { name: 'Leave Pulsar' }));
  const key = PULSAR_DRAFT_KEYS[operation];
  const old = workspaceSession().fields[key] as Record<string, unknown>;
  act(() => {
    setWorkspaceFields({ [key]: { ...old, selectedSource: JSON.stringify([other.name, other.dataset_id]) } });
    setWorkspaceFields({ [key]: old });
  });
  await releaseCompleted();
  expect(stored(operation)?.resultIdentity?.resultId).toBe(completed.result_id);
  await userEvent.click(screen.getByRole('link', { name: `Return to ${operation}` }));
  change('Store result as', nameFor(operation, 4));
  await holdCompleted(operation);
  await backend.command('replace-source', 'source replaced');
  await userEvent.click(screen.getByRole('button', { name: 'Refresh event lists' }));
  await screen.findByText(/selected source is unavailable or its immutable identity changed/);
  await releaseCompleted();
  expect(stored(operation)?.resultIdentity?.resultId).toBe(completed.result_id);
  await select();
  change('Store result as', nameFor(operation, 5));
  await holdCompleted(operation);
  act(() => restore(operation));
  await releaseCompleted();
  expect(stored(operation)?.resultIdentity?.resultId).toBe(savedView(operation).result_id);
  expect(await screen.findByText(`Result ID: ${savedView(operation).result_id}`, { exact: true })).toBeInTheDocument();
  change('Store result as', nameFor(operation, 9));
  await holdCompleted(operation);
  act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); });
  await releaseCompleted();
  expect(stored(operation)?.resultIdentity?.resultId).toBe(savedView(operation).result_id);
}, 210_000);

it.skipIf(!available).each(operations)('preserves the successful real %s product through refusal and targeted cancellation', async operation => {
  mount(operation);
  await configure(operation, 6);
  await userEvent.click(button(operation));
  await waitSettled();
  const completed = stored(operation)?.result as PulsarView;
  expect(completed.name).toBe(nameFor(operation, 6));
  const previous = structuredClone(stored(operation)?.resultInputs);
  // Reusing the actual completed output name exercises the backend's true
  // no-overwrite rejection and keeps the frozen result in the workspace.
  await userEvent.click(button(operation));
  await screen.findByText(/scientific product already uses/);
  expect(stored(operation)?.resultIdentity?.resultId).toBe(completed.result_id);
  expect(stored(operation)?.resultInputs).toEqual(previous);
  await backend.command('reserve-worker', 'worker reserved');
  try {
    change('Store result as', nameFor(operation, 7));
    await userEvent.click(button(operation));
    const cancel = await screen.findByRole('button', { name: labels[operation].cancel });
    const id = pulsarSessions[operation].job()!.id;
    await userEvent.click(cancel);
    await screen.findByText('The background analysis was cancelled');
    expect((await jobApi.getJob(id)).data?.status).toBe('cancelled');
    expect(stored(operation)?.resultIdentity?.resultId).toBe(completed.result_id);
    change('Store result as', nameFor(operation, 8));
    await userEvent.click(button(operation));
    const oldCancel = await screen.findByRole('button', { name: labels[operation].cancel });
    const oldID = pulsarSessions[operation].job()!.id;
    act(() => { restore(operation); fireEvent.click(oldCancel); });
    expect((await jobApi.getJob(oldID)).data?.status).not.toBe('cancelled');
    expect((await jobApi.cancelJob(oldID)).success).toBe(true);
    await waitSettled();
    expect(stored(operation)?.resultIdentity?.resultId).toBe(savedView(operation).result_id);
  } finally { await backend.command('release-worker'); }
}, 90_000);

it.skipIf(!available).each(['fold', 'phaseogram'] as const)('renders actual missing %s exposure without concealing measured zero counts', async operation => {
  mount(operation);
  await configure(operation, 23);
  change('Frequency (Hz)', '0.00001');
  await userEvent.click(button(operation));
  await waitFor(() => expect((stored(operation)?.result as PulsarView | undefined)?.name).toBe(nameFor(operation, 23)), { timeout: 45_000 });
  const view = stored(operation)!.result as PulsarView;
  if (view.kind === 'pulsar_search') throw new Error('Expected actual measured folded product');
  expect(view.arrays.valid_exposure.filter(Boolean)).toHaveLength(1);
  expect(view.arrays.counts[0]).toBe(212);
  expect(view.arrays.counts[1]).toBe(0);
  const profile = await screen.findByRole('img', { name: 'Folded pulse profile' });
  await waitFor(() => {
    const graph = profile.querySelector<HTMLElement & { data: { y: unknown[]; connectgaps: boolean }[] }>('.js-plotly-plot');
    expect(graph?.data[0].y).toEqual(view.arrays.rate.map((value, index) => view.arrays.valid_exposure[index] ? value : null));
    expect(graph?.data[0].connectgaps).toBe(false);
  });
  const row = within(screen.getByRole('table', { name: 'Pulse profile numerical values' })).getAllByRole('row')[2];
  const cells = within(row).getAllByRole('cell');
  expect(cells[1]).toHaveTextContent(/^0$/);
  expect(cells[2]).toHaveTextContent(/^0\.000000$/);
  expect(cells[3]).toHaveTextContent('Unavailable');
  expect(cells[4]).toHaveTextContent('Unavailable');
  if (view.kind === 'pulsar_phaseogram') {
    const arrays = view.arrays;
    const image = await screen.findByRole('img', { name: 'Pulse phaseogram' });
    const expected = arrays.rate_matrix.map((row, i) => row.map((rate, j) => arrays.valid_exposure_matrix[i][j] ? rate : null));
    expect(expected.flat().filter(rate => rate === 0)).toHaveLength(2);
    expect(expected.flat().filter(rate => rate === null)).toHaveLength(1002);
    await waitFor(() => {
      const graph = image.querySelector<HTMLElement & { data: { z: unknown; type: string }[] }>('.js-plotly-plot');
      expect(graph?.data[0].type).toBe('heatmap');
      expect(graph?.data[0].z).toEqual(expected);
    });
  }
}, 70_000);
