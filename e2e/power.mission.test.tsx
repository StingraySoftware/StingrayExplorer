import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { diagnosticKey, type DiagnosticResult } from '@/api/diagnosticResults';
import { quickLookFields } from '@/api/quickLookFields';
import { spectrumApi, type BandRmsData, type PowerSpectrumData } from '@/api/spectrumApi';
import { savedAnalyses } from '@/api/projectResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import AvgPowerSpectrumPage from '@/pages/QuickLook/AvgPowerSpectrum';
import { selectM82 } from '@/test/rxteEnergyForms';
import capture from '@/test/rxtePower.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend();
const label = 'Averaged Power Spectrum';
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

const button = (name: string) => screen.getByRole('button', { name });
const change = (label: string, value: string | number) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value: String(value) } });

// tests.test_rxte_power_view compares each of these measured quantities
// with independent FFT and Stingray results using this same tolerance.
function expectMeasuredNumber(value: number | null, reference: number, description: string) {
  if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error(`Missing measured ${description}`);
  expect(Math.abs(value - reference), description)
    .toBeLessThanOrEqual(1e-14 + 2e-12 * Math.abs(reference));
}

async function verifyPlot(child: boolean) {
  const measured = child ? capture['subtract-white-noise'] : capture.averaged;
  const actual = savedAnalyses()[label].result as PowerSpectrumData;
  expect(actual).toMatchObject({
    name: measured.name, dt: measured.dt, segment_size: measured.segment_size,
    freq: measured.freq, metadata: measured.metadata,
    n_segments: 12, norm: 'frac', white_noise_subtracted: child,
  });
  // Match the independently measured Stingray/FFT reference within its
  // documented floating-point tolerance, retaining every signed power.
  expect(actual.power).toHaveLength(measured.power.length);
  measured.power.forEach((value, index) => expectMeasuredNumber(actual.power[index], value, `Power bin ${index}`));
  expect(actual.power.map(value => value === null ? null : Math.sign(value))).toEqual(measured.power.map(Math.sign));
  expect(screen.getByText('12 segments')).toBeVisible();
  for (const warning of measured.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & {
      data: unknown[]; layout: unknown;
    }>('.js-plotly-plot');
    expect(plot?.data[0]).toMatchObject({ x: measured.freq, y: actual.power });
    expect(plot?.layout).toMatchObject({
      xaxis: { title: { text: 'Frequency (Hz)' }, type: 'log' },
      yaxis: { title: { text: 'Power (1 / Hz)' }, type: child ? 'linear' : 'log' },
    });
    expect(plot?.querySelector('.scatterlayer .js-line')).toBeInTheDocument();
  });
}

it('measures RXTE averaged powers, rms and upper limit and keeps all signed powers after subtraction', async () => {
  const observation = (await dataApi.listEventLists()).data?.find(e => e.name === 'm82');
  expect(observation?.dataset_id).toBeTruthy();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><AvgPowerSpectrumPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await selectM82();
  change('Time bin dt (s)', capture.request.dt);
  change('Segment size (s)', capture.request.segment_size);
  await userEvent.click(screen.getByLabelText('Normalization'));
  await userEvent.click(await screen.findByRole('option', { name: 'frac' }));
  change('Store as (optional)', capture.request.output_name);
  await userEvent.click(button('Compute'));
  await waitFor(() => expect(button('Rebin')).toBeEnabled());
  const parent = savedAnalyses()[label];
  const id = parent.resultIdentity?.resultId;
  if (!id) throw new Error('Missing parent spectrum identity');
  expect(parent.resultInputs).toEqual({ operation: 'averaged_power_spectrum', ...capture.request,
    expected_dataset_id: observation?.dataset_id });
  await verifyPlot(false);
  for (const [field, action] of [
    ['Store rebinned as', 'Rebin'],
    ['Store renormalised as', 'Renormalise'],
    ['Store noise-subtracted as', 'Subtract white noise'],
  ]) {
    const proposed = (screen.getByLabelText(field) as HTMLInputElement).value;
    expect(button(action)).toBeEnabled();
    change(field, ' ' + proposed);
    expect(button(action)).toBeDisabled();
    change(field, proposed);
    expect(button(action)).toBeEnabled();
  }

  const source = { name: capture.request.output_name, expected_result_id: id };
  const diagnostic = (kind: 'band-rms' | 'modulation-upper-limit') =>
    savedAnalyses()[diagnosticKey(quickLookFields.AvgPowerSpectrum.prefix, kind, source.name, id)];
  for (const name of ['Fractional rms band', 'Modulation search band']) {
    const group = screen.getByRole('group', { name });
    const style = getComputedStyle(group);
    expect(style.display).toBe('grid');
    expect(style.gridTemplateColumns).toContain('auto-fit');
  }
  change('From (Hz)', 1);
  change('To (Hz)', 3);
  await userEvent.click(button('Compute rms'));
  expect(await screen.findByText('rms 1–3 Hz: 11.1 ± 4.4 %')).toBeVisible();
  const rms = diagnostic('band-rms');
  expect(rms.resultInputs).toEqual({ ...source, min_freq: 1, max_freq: 3, noise: 'poisson' });
  const expected = capture['band-rms'];
  expect(rms.result).toMatchObject({ data: { result_id: id, n_bins: 17 } });
  const actualRms = (rms.result as DiagnosticResult<BandRmsData>).data;
  for (const key of ['rms', 'rms_err', 'integrated_power', 'integrated_power_err'] as const) {
    expectMeasuredNumber(actualRms[key], expected[key], key);
  }
  change('Search from (Hz)', 3);
  change('Search to (Hz)', 1);
  expect(button('Compute upper limit')).toBeDisabled();
  change('Search from (Hz)', 1);
  change('Search to (Hz)', 3);
  expect(button('Compute upper limit')).toBeEnabled();
  change('Search from (Hz)', '');
  change('Search to (Hz)', '');
  await userEvent.click(button('Compute upper limit'));
  expect(await screen.findByText(/Amplitude < 0\.185, pulsed fraction < 31\.3 %/)).toBeVisible();
  expect(screen.getByText(/frac powers were converted to Leahy/)).toBeVisible();
  const limit = diagnostic('modulation-upper-limit');
  expect(limit.resultInputs).toEqual({ ...source, confidence: 0.95 });
  expect(limit.result).toMatchObject({ data: {
    result_id: id, peak_frequency: 0.375, m: 12,
    amplitude_upper_limit: expect.closeTo(capture['modulation-upper-limit'].amplitude_upper_limit, 8),
    pulsed_fraction_upper_limit: expect.closeTo(capture['modulation-upper-limit'].pulsed_fraction_upper_limit, 8),
  } });

  await userEvent.click(button('Subtract white noise'));
  expect(await screen.findByText('Stored result: m82_aps_nsub')).toBeVisible();
  expect(screen.getByText(/power axis is linear/)).toBeVisible();
  await verifyPlot(true);
  const child = savedAnalyses()[label];
  expect(child.resultInputs).toMatchObject({ ...source, operation: 'subtract_white_noise',
    output_name: 'm82_aps_nsub', creation_inputs: parent.resultInputs });
  expect(child.resultIdentity?.resultId).not.toBe(id);
  expect((await spectrumApi.listSpectra()).data).toEqual(expect.arrayContaining([
    expect.objectContaining({ name: source.name, result_id: id }),
    expect.objectContaining({ name: 'm82_aps_nsub', result_id: child.resultIdentity?.resultId }),
  ]));
  expect(diagnostic('band-rms')).toEqual(rms);
  expect(diagnostic('modulation-upper-limit')).toEqual(limit);
  expect(screen.queryByLabelText('Band rms result')).toBeNull();
});
