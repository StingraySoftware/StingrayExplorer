import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { spectrumApi, type PowerSpectrumData } from '@/api/spectrumApi';
import { savedAnalyses } from '@/api/projectResults';
import { quickLookFields } from '@/api/quickLookFields';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { selectionToDraft } from '@/utils/eventSelection';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import CrossSpectrum from '@/pages/QuickLook/CrossSpectrum';
import AvgCrossSpectrum from '@/pages/QuickLook/AvgCrossSpectrum';
import TimeLags from '@/pages/QuickLook/TimeLags';
import Coherence from '@/pages/QuickLook/Coherence';
import capture from '@/test/rxteCrossSpectrum.json';
import handoff from '@/test/rxteCrossHandoff.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend({ crossWorkflows: true, dynamicalJobs: true });
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

it('hands off the measured effective averaged window rather than its rounded-away request', async () => {
  const { request, parameters, freq, time_lags, coherence } = handoff.rounded;
  const observation = (await dataApi.listEventLists()).data?.find(item => item.name === 'm82');
  if (!observation?.dataset_id) throw new Error('Missing RXTE observation');
  const id = observation.dataset_id;
  const form = quickLookFields.AvgCrossSpectrum;
  const first = selectionToDraft({ pi_range: [0, 64] });
  const second = selectionToDraft({ pi_range: [64, 256] });
  restoreWorkspaceSession({ version: 1, fields: {
    [form.eventList1]: 'm82', 'QuickLook/AvgCrossSpectrum:sourceIds': [id, ''],
    [`${form.prefix}:twoBand`]: true, [`${form.prefix}:selection1`]: first, [`${form.prefix}:selection2`]: second,
    [form.dt]: String(request.dt), [form.segmentSize]: String(request.segment_size),
    [form.norm]: request.norm, [form.outputName]: request.output_name,
  } });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const route = '/quicklook/avg-cross-spectrum';
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter initialEntries={[route]}>
        <Link to={route}>Back to spectrum</Link>
        <Routes>
          <Route path={route} element={<AvgCrossSpectrum />} />
          <Route path="/quicklook/time-lags" element={<TimeLags />} />
          <Route path="/quicklook/coherence" element={<Coherence />} />
        </Routes>
      </MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  const selector = await screen.findByLabelText('Event list');
  await waitFor(() => expect(selector).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(selector);
  await userEvent.click(await screen.findByRole('option', { name: /^m82 \(3,518 events\)/ }));
  const compute = screen.getByRole('button', { name: 'Compute' });
  await waitFor(() => expect(compute).toBeEnabled());
  expect(screen.getByLabelText('Segment size (s)')).toHaveValue('8.01');
  await userEvent.click(compute);
  await waitFor(() => expect(savedAnalyses()['Averaged Cross Spectrum']?.result).toMatchObject({
    name: request.output_name, freq, segment_size: 8, parameters,
  }));
  expect(screen.getByText('segment 8 s')).toBeVisible();
  for (const [destination, page, axis, values] of [
    ['Time lags', 'TimeLags', 'Time lag (s)', time_lags],
    ['Coherence', 'Coherence', 'Coherence γ²', coherence],
  ] as const) {
    await userEvent.click(screen.getByRole('button', { name: 'Send to' }));
    await userEvent.click(screen.getByRole('menuitem', { name: destination }));
    expect(screen.getByLabelText('Segment size (s)')).toHaveValue('8');
    expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.0625');
    expect(workspaceSession().fields[`QuickLook/${page}:sourceIds`]).toEqual([id, id]);
    const target = screen.getByRole('button', { name: 'Compute' });
    await waitFor(() => expect(target).toBeEnabled());
    await userEvent.click(target);
    await waitFor(() => expect(chart()?.data[0]).toMatchObject({ x: freq }), { timeout: 10_000 });
    const ordinates = (chart()?.data[0] as { y: number[] }).y;
    ordinates.forEach((value, i) => expect(value).toBeCloseTo(values[i], 11));
    expect(chart()?.layout).toMatchObject({ yaxis: { title: { text: axis } } });
    await userEvent.click(screen.getByRole('link', { name: 'Back to spectrum' }));
  }
}, 60_000);

function chart(index = 0) {
  return document.querySelectorAll<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot')[index];
}

function expectMeasuredCross(result: unknown, data: typeof capture.single | typeof capture.averaged, name: string | null) {
  expect(result).toMatchObject({ name, freq: data.freq, metadata: data.metadata });
  const actual = result as PowerSpectrumData;
  // Match the independently verified historical magnitude and phase tolerance
  // in tests/test_rxte_cross_view.py. The live plot still matches its actual result exactly.
  for (const field of ['power', 'power_phase'] as const) {
    const values = actual[field];
    expect(values).toHaveLength(data[field].length);
    for (const [index, reference] of data[field].entries()) {
      const value = values?.[index];
      if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error(`Missing finite cross ${field} at bin ${index}`);
      expect(Math.abs(value - reference), `cross ${field} at bin ${index}`).toBeLessThanOrEqual(1e-12 + 2e-13 * Math.abs(reference));
    }
  }
  return actual;
}

async function expectLiveCrossPlots(result: PowerSpectrumData) {
  await waitFor(() => {
    expect(chart()?.data[0]).toMatchObject({ x: result.freq, y: result.power });
    expect(chart(1)?.data[0]).toMatchObject({ x: result.freq, y: result.power_phase });
  }, { timeout: 10_000 });
}

for (const kind of ['single', 'averaged'] as const) {
  it(`uses measured ${kind} cross powers and transfers pinned photon bands`, async () => {
    const averaged = kind === 'averaged';
    const data = capture[kind];
    const request = data.request;
    const page = averaged ? 'AvgCrossSpectrum' : 'CrossSpectrum';
    const form = quickLookFields[page];
    const label = averaged ? 'Averaged Cross Spectrum' : 'Cross Spectrum';
    const operation = averaged ? 'averaged_cross_spectrum' : 'cross_spectrum';
    const route = averaged ? '/quicklook/averaged-cross-spectrum' : '/quicklook/cross-spectrum';
    const observation = (await dataApi.listEventLists()).data?.find(item => item.name === 'm82');
    if (!observation?.dataset_id) throw new Error('Missing RXTE observation');
    const id = observation.dataset_id;
    const first = selectionToDraft({ pi_range: [0, 64] });
    const second = selectionToDraft({ pi_range: [64, 256] });
    restoreWorkspaceSession({ version: 1, fields: {
      [form.eventList1]: 'm82', [`QuickLook/${page}:sourceIds`]: [id, ''],
      [`${form.prefix}:twoBand`]: true, [`${form.prefix}:selection1`]: first, [`${form.prefix}:selection2`]: second,
      [form.dt]: String(request.dt), [form.norm]: request.norm,
      ...(averaged ? { [quickLookFields.AvgCrossSpectrum.segmentSize]: '8' } : {}),
    } });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}>
      <BackendStatusProvider source={backend.source}>
        <MemoryRouter initialEntries={[route]}>
          <Link to={route}>Back to spectrum</Link>
          <Routes>
            <Route path={route} element={averaged ? <AvgCrossSpectrum /> : <CrossSpectrum />} />
            <Route path="/quicklook/time-lags" element={<TimeLags />} />
            <Route path="/quicklook/coherence" element={<Coherence />} />
          </Routes>
        </MemoryRouter>
      </BackendStatusProvider>
    </QueryClientProvider>);
    const selector = await screen.findByLabelText('Event list');
    await waitFor(() => expect(selector).not.toHaveAttribute('aria-disabled', 'true'));
    await userEvent.click(selector);
    await userEvent.click(await screen.findByRole('option', { name: /^m82 \(3,518 events\)/ }));
    const compute = screen.getByRole('button', { name: 'Compute' });
    await waitFor(() => expect(compute).toBeEnabled());
    for (const invalid of [' ', ' m82_cross', 'm82_cross ', 'm82/cross']) {
      change('Store as (optional)', invalid);
      expect.soft(compute).toBeDisabled();
    }
    if (!averaged) {
      change('Store as (optional)', '');
      expect(compute).toBeEnabled();
      await userEvent.click(compute);
      await waitFor(() => expectMeasuredCross(savedAnalyses()[label]?.result, data, null));
      expect(screen.queryByRole('button', { name: 'Rebin' })).toBeNull();
    }
    change('Store as (optional)', request.output_name);
    await userEvent.click(compute);
    expect(await screen.findByText(`${data.n_freq.toLocaleString()} freqs`)).toBeVisible();
    await waitFor(() => expect(savedAnalyses()[label]?.result).toMatchObject({ name: request.output_name }));
    const record = savedAnalyses()[label];
    expect(record.resultInputs).toEqual({ operation, ...request, expected_dataset_ids: [id, id] });
    await expectLiveCrossPlots(expectMeasuredCross(record.result, data, request.output_name));
    expect.soft(chart()?.layout).toMatchObject({ yaxis: { title: { text: `|C(f)| (${data.metadata.units.power})` } } });
    expect(chart(1)?.layout).toMatchObject({ yaxis: { title: { text: 'Phase (rad)' } } });
    // Naming a derived result is subject to the same exact-name contract.
    const rebin = screen.getByRole('button', { name: 'Rebin' });
    await waitFor(() => expect(rebin).toBeEnabled());
    change('Store rebinned as', ' bad');
    expect.soft(rebin).toBeDisabled();
    await userEvent.click(compute);
    expect(await screen.findByText(/already exists/i)).toBeVisible();
    expect(savedAnalyses()[label].resultIdentity).toEqual(record.resultIdentity);
    if (averaged) {
      const release = await backend.reserveWorkerMemory();
      try {
        await userEvent.click(screen.getByLabelText('Run as a cancellable background job'));
        change('Store as (optional)', 'm82_cross_pending');
        await userEvent.click(compute);
        expect(await screen.findByText('Waiting for shared memory budget')).toBeVisible();
        await userEvent.click(screen.getByRole('button', { name: 'Cancel analysis' }));
        const notice = await screen.findByText('The background analysis was cancelled');
        expect(notice).toBeVisible();
        expect.soft(notice.closest('[role="alert"]')).toHaveClass('MuiAlert-colorInfo');
        expect(screen.queryByText(/The latest request failed/)).toBeNull();
        expect(savedAnalyses()[label].resultIdentity).toEqual(record.resultIdentity);
      } finally { release(); }
      expect((await spectrumApi.listSpectra()).data?.some(row => row.name === 'm82_cross_pending')).toBe(false);
      change('Store as (optional)', 'm82_cross_complete');
      await userEvent.click(compute);
      const completed = await waitFor(() => expectMeasuredCross(savedAnalyses()[label]?.result, data, 'm82_cross_complete'), { timeout: 30_000 });
      expect(savedAnalyses()[label].resultIdentity).not.toEqual(record.resultIdentity);
      await expectLiveCrossPlots(completed);
    }
    await userEvent.click(screen.getByRole('button', { name: 'Send to' }));
    await userEvent.click(screen.getByRole('menuitem', { name: 'Time lags' }));
    expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.125');
    const lagFields = workspaceSession().fields;
    expect(lagFields['QuickLook/TimeLags:sourceIds']).toEqual([id, id]);
    expect(lagFields[`${quickLookFields.TimeLags.prefix}:selection1`]).toEqual(first);
    expect(lagFields[`${quickLookFields.TimeLags.prefix}:selection2`]).toEqual(second);
    expect(lagFields[quickLookFields.TimeLags.spectrumType]).toBe(averaged ? 'averaged' : 'single');
    if (averaged) expect(screen.getByLabelText('Segment size (s)')).toHaveValue('8');
    const lagCompute = screen.getByRole('button', { name: 'Compute' });
    await waitFor(() => expect(lagCompute).toBeEnabled());
    await userEvent.click(lagCompute);
    await waitFor(() => expect(chart()?.data[0]).toMatchObject({ x: data.freq }), { timeout: 10_000 });
    const lags = (chart()?.data[0] as { y: number[] }).y;
    lags.forEach((value, index) => expect(value).toBeCloseTo(data.time_lags[index], 11));
    expect(chart()?.layout).toMatchObject({ yaxis: { title: { text: 'Time lag (s)' } } });
    if (averaged) {
      await userEvent.click(screen.getByRole('link', { name: 'Back to spectrum' }));
      expect(await screen.findByText(`${data.n_freq.toLocaleString()} freqs`)).toBeVisible();
      await userEvent.click(screen.getByRole('button', { name: 'Send to' }));
      await userEvent.click(screen.getByRole('menuitem', { name: 'Coherence' }));
      const fields = workspaceSession().fields;
      expect(fields['QuickLook/Coherence:sourceIds']).toEqual([id, id]);
      expect(fields[`${quickLookFields.Coherence.prefix}:selection1`]).toEqual(first);
      expect(fields[`${quickLookFields.Coherence.prefix}:selection2`]).toEqual(second);
      expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.125');
      expect(screen.getByLabelText('Segment size (s)')).toHaveValue('8');
      const coherenceCompute = screen.getByRole('button', { name: 'Compute' });
      await waitFor(() => expect(coherenceCompute).toBeEnabled());
      await userEvent.click(coherenceCompute);
      await waitFor(() => expect(chart()?.data[0]).toMatchObject({ x: data.freq, name: 'Raw (bias-corrected)' }), { timeout: 10_000 });
      const raw = (chart()?.data[0] as { y: number[] }).y;
      raw.forEach((value, index) => expect(value).toBeCloseTo(capture.averaged.coherence[index], 11));
    }
  }, 60_000);
}
