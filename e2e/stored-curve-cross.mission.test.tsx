import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { savedAnalyses } from '@/api/projectResults';
import { lightcurveApi } from '@/api/lightcurveApi';
import { spectrumApi } from '@/api/spectrumApi';
import { workspaceSession } from '@/api/workspaceSession';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import AvgCrossSpectrum from '@/pages/QuickLook/AvgCrossSpectrum';
import TimeLags from '@/pages/QuickLook/TimeLags';
import Coherence from '@/pages/QuickLook/Coherence';
import { crossMapGrid } from '@/pages/QuickLook/AvgCrossSpectrum/DynamicCross';
import capture from '@/test/rxteStoredCurveProducts.json';
import products from '@/test/rxteCrossProductViews.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend({ crossWorkflows: true, dynamicalJobs: true });
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

async function select(label: string, option: RegExp | string) {
  const control = await screen.findByLabelText(label);
  await userEvent.click(control);
  await userEvent.click(await screen.findByRole('option', { name: option }));
}
function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}
function verifyValues(measured: Array<number | null>, expected: Array<number | null>) {
  expect(measured).toHaveLength(expected.length);
  measured.forEach((value, i) => {
    if (expected[i] === null) expect(value).toBeNull();
    else expect(value).toBeCloseTo(expected[i]!, 10);
  });
}
function traceIn(name: string) {
  return screen.getByRole('region', { name }).querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
}

it('computes measured gapped curve products and retains the exact parent and full views', async () => {
  const list = (await lightcurveApi.listLightcurves()).data ?? [];
  const ids = ['soft', 'hard'].map(name => list.find(row => row.name === name)?.result_id);
  if (!ids.every(Boolean)) throw new Error('Missing RXTE light-curve pair');
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter initialEntries={['/quicklook/avg-cross-spectrum']}>
        <Link to="/quicklook/avg-cross-spectrum">Back to spectrum</Link>
        <Routes>
          <Route path="/quicklook/avg-cross-spectrum" element={<AvgCrossSpectrum />} />
          <Route path="/quicklook/time-lags" element={<TimeLags />} />
          <Route path="/quicklook/coherence" element={<Coherence />} />
        </Routes>
      </MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  await userEvent.click(screen.getByLabelText('Use stored light curves'));
  await select('Light curve 1', /^soft \(/);
  await select('Light curve 2', /^soft \(/);
  expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  await select('Light curve 2', /^hard \(/);
  change('Segment size (s)', '2');
  change('Store as (optional)', 'curve_pair_view');
  const compute = screen.getByRole('button', { name: 'Compute' });
  await waitFor(() => expect(compute).toBeEnabled());
  await userEvent.click(compute);
  await waitFor(() => expect(savedAnalyses()['Averaged Cross Spectrum']?.result).toMatchObject({ name: 'curve_pair_view', freq: capture.base.freq }), { timeout: 10_000 });
  const parent = savedAnalyses()['Averaged Cross Spectrum'];
  const result = parent.result as { power: number[]; power_phase: number[]; result_id: string };
  expect(parent.resultInputs).toMatchObject({ operation: 'averaged_cross_spectrum', lightcurve_names: ['soft', 'hard'], expected_lightcurve_ids: ids, segment_size: 2 });
  verifyValues(result.power, capture.base.power);
  verifyValues(result.power_phase, capture.base.phase);

  change('Store cross map as (optional)', 'curve-map-view');
  await userEvent.click(screen.getByRole('button', { name: 'Compute cross map' }));
  await waitFor(() => expect(savedAnalyses()['Dynamical cross spectrum']?.result).toMatchObject({
    n_segments: 7, n_freq: 7, freq: capture.dynamic.freq, time: capture.dynamic.time,
  }), { timeout: 30_000 });
  const dynamic = savedAnalyses()['Dynamical cross spectrum'].result as Parameters<typeof crossMapGrid>[0];
  verifyValues(dynamic.power_real, capture.dynamic.power_real);
  verifyValues(dynamic.power_imag, capture.dynamic.power_imag);
  verifyValues(dynamic.phase, capture.dynamic.phase);
  expect(savedAnalyses()['Dynamical cross spectrum'].resultInputs).toMatchObject({ expected_lightcurve_ids: ids });
  await select('Cross component', 'Magnitude');
  await waitFor(() => expect(traceIn('Dynamical cross spectrum')?.data[0]).toMatchObject(crossMapGrid(dynamic, 'magnitude')), { timeout: 10_000 });
  expect((traceIn('Dynamical cross spectrum')?.data[0] as {z: Array<Array<number | null>>}).z[0][3]).toBeNull();

  const conversion = screen.getByRole('button', { name: 'Convert cross spectrum' });
  change('Store conversion as (optional)', 'curve-frac-view');
  await waitFor(() => expect(conversion).toBeEnabled());
  await userEvent.click(conversion);
  await waitFor(() => expect(savedAnalyses()['AvgCrossSpectrum normalization']?.result).toMatchObject({ name: 'curve-frac-view', metadata: capture.conversion.metadata }), { timeout: 10_000 });
  const converted = savedAnalyses()['AvgCrossSpectrum normalization'].result as { power: number[]; power_phase: number[] };
  verifyValues(converted.power, capture.conversion.power);
  verifyValues(converted.power_phase, capture.conversion.phase);
  await waitFor(() => expect(traceIn('Cross normalization')?.data[0]).toMatchObject({ x: capture.base.freq }));
  expect.soft(traceIn('Cross normalization')?.layout).toMatchObject({ yaxis: { title: { text: 'Cross magnitude (frac, 1 / Hz)' } } });
  expect(savedAnalyses()['AvgCrossSpectrum normalization'].resultInputs).toMatchObject({ expected_result_id: result.result_id });

  // This conditional noise-model demonstration does not claim a detection.
  const peaks = screen.getByRole('button', { name: 'Test cospectral peaks' });
  expect(peaks).toBeDisabled();
  await userEvent.click(screen.getByLabelText('Both channels have independent white Poisson noise'));
  change('Family-wise probability', '0.05');
  change('Store probabilities as (optional)', 'curve-peaks-view');
  await userEvent.click(peaks);
  await waitFor(() => expect(savedAnalyses()['AvgCrossSpectrum cospectral significance']?.result).toMatchObject({ significant: products.significant.significant, parent_result_id: result.result_id }), { timeout: 30_000 });
  const significance = savedAnalyses()['AvgCrossSpectrum cospectral significance'].result as typeof products.significant;
  verifyValues(significance.cospectrum, products.significant.cospectrum);
  verifyValues(significance.log10_p_local, products.significant.log10_p_local);
  verifyValues(significance.log10_p_bonferroni, products.significant.log10_p_bonferroni);

  change('Store covariance as (optional)', 'curve-covariance-view');
  await userEvent.click(screen.getByRole('button', { name: 'Compute complex covariance' }));
  await waitFor(() => expect(savedAnalyses()['AvgCrossSpectrum complex covariance']?.result).toMatchObject({ parent_result_id: result.result_id }), { timeout: 10_000 });
  const covariance = savedAnalyses()['AvgCrossSpectrum complex covariance'].result as typeof products.covariance;
  for (const part of ['real', 'imag'] as const) {
    verifyValues(covariance[`covariance_${part}`], products.covariance[`covariance_${part}`]);
    verifyValues(covariance[`error_${part}`], products.covariance[`error_${part}`]);
  }
  await waitFor(() => expect(traceIn('Complex covariance')?.data).toHaveLength(2));
  for (const [index, part] of (['real', 'imag'] as const).entries()) {
    expect(traceIn('Complex covariance')?.data[index]).toMatchObject({ y: covariance[`covariance_${part}`], error_y: { array: covariance[`error_${part}`].map(value => value ?? NaN) } });
  }
  expect(savedAnalyses()['Averaged Cross Spectrum'].resultIdentity).toEqual(parent.resultIdentity);
  const stored = (await spectrumApi.listSpectra()).data ?? [];
  expect(stored.find(entry => entry.name === 'curve_pair_view')?.result_id).toBe(result.result_id);
  expect(stored.find(entry => entry.name === 'curve-frac-view')?.result_id).not.toBe(result.result_id);
  for (const [destination, page, axis, values] of [
    ['Time lags', 'TimeLags', 'Time lag (s)', capture.base.time_lags],
    ['Coherence', 'Coherence', 'Coherence γ²', capture.base.coherence],
  ] as const) {
    await userEvent.click(screen.getByRole('button', { name: 'Send to' }));
    await userEvent.click(screen.getByRole('menuitem', { name: destination }));
    const fields = workspaceSession().fields;
    expect(fields[`QuickLook/${page}:useCurves`]).toBe(true);
    expect(fields[`QuickLook/${page}:selected:curve1Id`]).toBe(ids[0]);
    expect(fields[`QuickLook/${page}:selected:curve2Id`]).toBe(ids[1]);
    expect(screen.getByLabelText('Segment size (s)')).toHaveValue('2');
    const target = screen.getByRole('button', { name: 'Compute' });
    await waitFor(() => expect(target).toBeEnabled());
    await userEvent.click(target);
    const chart = () => document.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    await waitFor(() => expect(chart()?.data[0]).toMatchObject({ x: capture.base.freq }), { timeout: 10_000 });
    verifyValues((chart()?.data[0] as { y: number[] }).y, values);
    expect(chart()?.layout).toMatchObject({ yaxis: { title: { text: axis } } });
    await userEvent.click(screen.getByRole('link', { name: 'Back to spectrum' }));
  }
}, 120_000);
