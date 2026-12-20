import { existsSync } from 'node:fs';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { dataApi } from '@/api/dataApi';
import { savedAnalyses, restoreAnalyses } from '@/api/projectResults';
import { PULSAR_LABELS, type PulsarOperation } from '@/api/pulsarSession';
import { PULSAR_DEFAULTS, PULSAR_DRAFT_KEYS, usePulsarDraft } from '@/api/pulsarDraft';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { jobApi } from '@/api/jobApi';
import { apiClient } from '@/api/client';
import type { PulsarView } from '@/types/pulsar';
import PulsarWorkbench from '@/pages/Pulsar/PulsarWorkbench';
import { pulsarInputs } from '@/pages/Pulsar/validation';
import capture from '@/test/nustarPulsar.json';
import { nustarPulsarBackend } from './nustarPulsarBackend';

const available = existsSync('/Volumes/data/StingrayExplorer/mission-observations/nustar/30001023002/nu30001023002A01_cl.evt.gz')
  || existsSync('python-backend/tests/fixtures/nu30001023002A01_cl.evt.gz');
const backend = nustarPulsarBackend();
const routes = { search: '/pulsar/search', fold: '/pulsar/folding', phaseogram: '/pulsar/phaseogram' };
const runs = { search: 'Search periods', fold: 'Fold events', phaseogram: 'Create phaseogram' };
const operations = ['search', 'fold', 'phaseogram'] as const;
const clients: QueryClient[] = [];

beforeAll(async () => { if (available) await backend.start(); });
afterAll(async () => {
  for (const client of clients) client.clear();
  if (available) await backend.stop();
  publishBackendEpoch(null, true);
});

function mount(operation: PulsarOperation) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter initialEntries={[routes[operation]]}>
        <Routes>{operations.map(key =>
          <Route key={key} path={routes[key]} element={<PulsarWorkbench key={key} operation={key} />} />
        )}</Routes>
      </MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function selectSource(name: RegExp) {
  const selector = await screen.findByRole('combobox', { name: 'Event list' });
  await waitFor(() => expect(selector).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(selector);
  await userEvent.click(await screen.findByRole('option', { name }));
}

async function result(operation: PulsarOperation, name?: string) {
  let view: PulsarView | undefined;
  await waitFor(() => {
    view = savedAnalyses()[PULSAR_LABELS[operation]]?.result as PulsarView | undefined;
    expect(view?.kind).toBe(`pulsar_${operation}`);
    if (name) expect(view?.name).toBe(name);
  }, { timeout: 25_000 });
  if (!view) throw new Error('Missing saved pulsar view');
  return view;
}

function seed(operation: PulsarOperation, selectedSource: string, extra: Record<string, unknown> = {}) {
  restoreWorkspaceSession({ version: 1, fields: {
    [PULSAR_DRAFT_KEYS[operation]]: { ...PULSAR_DEFAULTS[operation], selectedSource, ...extra },
  } });
}

async function checkPlot(name: string, data: unknown, layout: unknown) {
  const image = await screen.findByRole('img', { name });
  await waitFor(() => {
    const graph = image.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(graph?.data[0]).toMatchObject(data as object);
    expect(graph?.layout).toMatchObject(layout as object);
  });
}

it.skipIf(!available)('preserves actual source ID, rejects invalid forms and restores malformed drafts', async () => {
  const list = (await dataApi.listEventLists()).data ?? [];
  const source = list.find(entry => entry.name === 'magnetar');
  const nicer = list.find(entry => entry.name === 'nicer');
  if (!source?.dataset_id || !nicer?.dataset_id) throw new Error('Missing measured sources');
  expect(source.n_events).toBe(capture.provenance.photons);
  for (const operation of operations) {
    restoreWorkspaceSession({ version: 1, fields: {} });
    const page = mount(operation);
    const run = screen.getByRole('button', { name: runs[operation] });
    expect(run).toBeDisabled();
    await selectSource(/^magnetar/);
    await waitFor(() => expect(run).toBeEnabled());
    for (const [label, invalid, valid] of [
      ['Store result as', ['', '../escape', 'x'.repeat(65), ' padded '], 'valid-name'],
      ['Reference epoch (s)', ['NaN', 'Infinity', '1,2', '0x10', '1e309'], capture.request.reference_time],
      ['Phase bins', ['', '3', '257', '16.5', 'NaN'], '32'],
    ] as const) {
      for (const value of invalid) {
        change(label, value);
        expect(screen.getByLabelText(label)).toHaveValue(value);
        expect(run, `${label}=${value}`).toBeDisabled();
      }
      change(label, valid);
      expect(run).toBeEnabled();
    }
    if (operation === 'phaseogram') {
      for (const value of ['', '0', '513', '2.5', 'Infinity']) {
        change('Time bins', value);
        expect(run).toBeDisabled();
      }
      change('Time bins', '64');
      expect(run).toBeEnabled();
    }
    if (operation === 'fold') {
      resetWorkspaceChanges();
      expect(workspaceSession().fields).not.toHaveProperty('Pulsar/Bands:expanded');
      await userEvent.click(screen.getByRole('button', { name: /Pulsed fraction by band/ }));
      expect(workspaceSession().fields['Pulsar/Bands:expanded']).toBe(true);
      expect(getWorkspaceChanges().dirty).toBe(false);
      await userEvent.click(screen.getByRole('button', { name: /Pulsed fraction by band/ }));
      expect(workspaceSession().fields['Pulsar/Bands:expanded']).toBe(false);
      expect(getWorkspaceChanges().dirty).toBe(false);
      expect(workspaceSession().fields).not.toHaveProperty('Pulsar/Ephemeris:fold');
      await userEvent.click(screen.getByRole('button', { name: 'Spin ephemeris' }));
      const unsent = `PEPOCH 55197.00076601852\nF0 ${capture.search.refinement.frequency}`;
      change('Spin parameters', unsent);
      expect(workspaceSession().fields['Pulsar/Ephemeris:fold']).toBe(unsent);
      expect(getWorkspaceChanges().dirty).toBe(true);
    }
    page.unmount();
    seed(operation, JSON.stringify([source.name, source.dataset_id]), {
      frequency: null, referenceTime: 133623621, extension: { retain: true },
    });
    const before = workspaceSession();
    const restored = mount(operation);
    expect(screen.getByRole('button', { name: runs[operation] })).toBeDisabled();
    expect(workspaceSession()).toEqual(before);
    restored.unmount();
    seed(operation, JSON.stringify([source.name, 'unavailable-old-id']));
    const stale = mount(operation);
    expect(await screen.findByText(/selected source is unavailable or its immutable identity changed/i)).toBeVisible();
    expect(screen.getByRole('button', { name: runs[operation] })).toBeDisabled();
    stale.unmount();
    seed(operation, JSON.stringify([source.name, source.dataset_id]), { referenceTime: '' });
    const controls = renderHook(() => pulsarInputs(operation, usePulsarDraft(operation), source));
    expect(controls.result.current.request).toMatchObject({
      event_list_name: source.name, expected_event_list_id: source.dataset_id,
      reference_time: null, nbin: 32,
    });
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS[operation]]).toMatchObject({ referenceTime: '' });
    controls.unmount();
  }
  seed('search', JSON.stringify([source.name, source.dataset_id]), {
    method: 'z2_n', frequencyMin: '7', frequencyMax: '7.25', frequencyCount: '513', nharm: '3', nbin: '64',
  });
  const harmonicControls = renderHook(() => pulsarInputs('search', usePulsarDraft('search'), source));
  expect(harmonicControls.result.current.request).toMatchObject({
    method: 'z2_n', frequency_min: 7, frequency_max: 7.25, frequency_count: 513, nharm: 3, nbin: 64,
  });
  harmonicControls.unmount();
  seed('search', JSON.stringify([nicer.name, nicer.dataset_id]), { method: 'z2_n', frequencyCount: '565' });
  const bounded = mount('search');
  const run = screen.getByRole('button', { name: runs.search });
  await waitFor(() => expect(run).toBeEnabled());
  change('Frequency samples', '566');
  expect(run).toBeDisabled();
  expect(screen.getByText(/event-frequency work budget/i)).toBeVisible();
  change('Frequency samples', '101');
  for (const [label, invalid, valid] of [
    ['Minimum frequency (Hz)', '1.1', '0.9'], ['Minimum frequency (Hz)', '0', '0.9'],
    ['Maximum frequency (Hz)', '1e7', '1.1'],
    ['Frequency samples', '1', '101'], ['Frequency samples', '8193', '101'],
    ['Frequency samples', '17.5', '101'], ['Harmonics', '0', '2'],
    ['Harmonics', '17', '2'], ['Harmonics', '1.5', '2'],
  ]) {
    change(label, invalid);
    expect(run, `${label}=${invalid}`).toBeDisabled();
    change(label, valid);
    expect(run).toBeEnabled();
  }
  resetWorkspaceChanges();
  for (const [button, key] of [
    [/Phase dispersion minimization/, 'Pulsar/Dispersion:expanded'],
    [/Acceleration and transient searches/, 'Pulsar/Scan:expanded'],
  ] as const) {
    expect(workspaceSession().fields).not.toHaveProperty(key);
    await userEvent.click(screen.getByRole('button', { name: button }));
    expect(workspaceSession().fields[key]).toBe(true);
    expect(getWorkspaceChanges().dirty).toBe(false);
    await userEvent.click(screen.getByRole('button', { name: button }));
    expect(workspaceSession().fields[key]).toBe(false);
    expect(getWorkspaceChanges().dirty).toBe(false);
  }
  bounded.unmount();
  seed('search', JSON.stringify([source.name, source.dataset_id]), { method: 'future-search' });
  const unsupported = mount('search');
  expect(screen.getByText('Unsupported saved method')).toBeVisible();
  expect(screen.getByRole('button', { name: runs.search })).toBeDisabled();
  expect(workspaceSession().fields[PULSAR_DRAFT_KEYS.search]).toMatchObject({ method: 'future-search' });
  await waitFor(() => expect(screen.getByRole('combobox', { name: 'Event list' })).not.toHaveAttribute('aria-disabled', 'true'));
  const jobs = await jobApi.listJobs();
  expect(jobs.success, jobs.message).toBe(true);
  expect(jobs.data).toEqual([]);
  unsupported.unmount();
}, 60_000);

it.skipIf(!available)('runs genuine NuSTAR search, refined fold and phaseogram through the actual workers', async () => {
  restoreWorkspaceSession({ version: 1, fields: {} });
  restoreAnalyses({});
  const workflow = mount('search');
  await selectSource(/^magnetar/);
  change('Store result as', capture.request.output_name);
  change('Reference epoch (s)', capture.request.reference_time);
  change('Minimum frequency (Hz)', String(capture.request.frequency_min));
  change('Maximum frequency (Hz)', String(capture.request.frequency_max));
  change('Frequency samples', String(capture.request.frequency_count));
  await userEvent.click(screen.getByLabelText('Search method'));
  await userEvent.click(await screen.findByRole('option', { name: /unbinned/i }));
  await userEvent.click(screen.getByLabelText('Refine strongest peak'));
  await userEvent.click(screen.getByRole('button', { name: runs.search }));
  const search = await result('search');
  if (search.kind !== 'pulsar_search') throw new Error('Expected measured pulsar search');
  const { statistics: referenceStatistics, ...exactSearchArrays } = capture.search.arrays;
  expect(search).toMatchObject({
    source_event_list: { name: 'magnetar' },
    input_snapshot: { event_count: capture.provenance.photons },
    settings: { effective: { reference_time: capture.request.reference_time } },
    arrays: exactSearchArrays,
    refinement: capture.search.refinement,
  });
  // The direct measured Stingray reference allows native differences in
  // floating-point summation; the frequency grid and flags remain exact.
  expect(search.arrays.statistics).toHaveLength(referenceStatistics.length);
  referenceStatistics.forEach((expected, index) => {
    expect(Math.abs(search.arrays.statistics[index] - expected), `Z² statistic ${index}`)
      .toBeLessThanOrEqual(2e-10 + 2e-12 * Math.abs(expected));
  });
  const candidateTable = within(await screen.findByRole('table', { name: 'Period search candidates' }));
  expect(candidateTable.getByRole('columnheader', { name: 'Local ln(p)' })).toBeVisible();
  const candidate = within(candidateTable.getAllByRole('row')[1]);
  expect(candidate.getByText(String(capture.search.candidate.index))).toBeVisible();
  expect(candidate.getAllByText('Unavailable')).toHaveLength(2);
  expect(candidate.getByText('unavailable_nonuniform_phase_exposure')).toBeVisible();
  await checkPlot('Pulsar search statistic', {
    x: capture.search.arrays.frequencies, y: search.arrays.statistics,
  }, {
    xaxis: { title: { text: 'Trial frequency (Hz)' } },
    yaxis: { title: { text: 'Unbinned Z²ₙ statistic' } },
  });
  expect(screen.getAllByText(/TIMEREF places times at the observer/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/TIMESYS differs from TDB and TCB/).length).toBeGreaterThan(0);
  await userEvent.click(screen.getByRole('button', { name: 'Fold refined peak' }));
  expect(screen.getByLabelText('Reference epoch (s)')).toHaveValue(capture.request.reference_time);
  expect(screen.getByLabelText('Frequency (Hz)')).toHaveValue(String(capture.search.refinement.frequency));
  change('Store result as', 'nustar_fold');
  await userEvent.click(screen.getByRole('button', { name: runs.fold }));
  const fold = await result('fold');
  expect(fold).toMatchObject({ arrays: capture.fold.arrays, statistic: capture.fold.statistic, source_event_list: search.source_event_list });
  expect(await screen.findByRole('img', { name: 'Folded pulse profile' })).toBeVisible();
  await checkPlot('Folded pulse profile', {
    x: capture.fold.arrays.phase_centers,
    y: capture.fold.arrays.rate.map((value, index) => capture.fold.arrays.valid_exposure[index] ? value : null),
    error_y: { array: capture.fold.arrays.rate_error.map(value => value ?? 0) },
  }, { xaxis: { title: { text: 'Pulse phase (cycles)' } }, yaxis: { title: { text: 'Count rate (counts/s)' } } });
  expect(screen.getByText(/Local probability: Unavailable/)).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: /phaseogram/i }));
  change('Store result as', 'nustar_phaseogram');
  change('Time bins', '20');
  await userEvent.click(screen.getByRole('button', { name: runs.phaseogram }));
  const phaseogram = await result('phaseogram');
  expect(phaseogram).toMatchObject({ arrays: capture.phaseogram.arrays, source_event_list: search.source_event_list });
  expect(await screen.findByRole('img', { name: 'Pulse phaseogram' })).toBeVisible();
  await checkPlot('Pulse phaseogram', {
    x: capture.phaseogram.arrays.phase_centers, y: capture.phaseogram.arrays.time_centers,
    z: capture.phaseogram.arrays.rate_matrix.map((row, i) => row.map(
      (value, j) => capture.phaseogram.arrays.valid_exposure_matrix[i][j] ? value : null,
    )),
  }, {
    xaxis: { title: { text: 'Pulse phase (cycles)' } },
    yaxis: { title: { text: 'Time relative to reference epoch (s)' } },
  });
  expect(screen.getByText(/20 × 32 cells/)).toBeVisible();
  expect((await jobApi.listJobs()).data?.filter(job => job.status === 'completed')).toHaveLength(3);
  // Reopen folding from the same real workspace, then run with the recorded
  // GTI start explicitly chosen by the backend's blank-epoch default.
  workflow.unmount();
  const page = mount('fold');
  await waitFor(() => expect(screen.getByRole('button', { name: runs.fold })).toBeEnabled());
  change('Store result as', 'nustar_default');
  change('Reference epoch (s)', '');
  await userEvent.click(screen.getByRole('button', { name: runs.fold }));
  const folded = await result('fold', 'nustar_default');
  expect(folded.settings.requested.reference_time).toBeNull();
  expect(folded.settings.effective.reference_time).toBe('133623621');
  expect(workspaceSession().fields[PULSAR_DRAFT_KEYS.fold]).toMatchObject({ referenceTime: '' });
  const originalId = folded.source_event_list.result_id;
  const originalPort = await apiClient.getPort();
  await backend.restart();
  expect(await apiClient.getPort()).toBe(originalPort);
  await waitFor(() => expect(screen.getByRole('button', { name: runs.fold })).toBeDisabled());
  expect(await screen.findByText(/Read-only Pulsar snapshot/)).toBeVisible();
  expect(savedAnalyses()[PULSAR_LABELS.fold]?.result).toEqual(folded);
  const source = (await dataApi.listEventLists()).data?.find(entry => entry.name === 'magnetar');
  expect(source?.dataset_id).not.toBe(originalId);
  expect((await jobApi.listJobs()).data).toEqual([]);
  page.unmount();
}, 120_000);
