import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import type { PowerColorsData } from '@/api/timingApi';
import { savedAnalyses } from '@/api/projectResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import { selectM82 } from '@/test/rxteEnergyForms';
import PowerColorsPage from '@/pages/QuickLook/PowerColors';
import capture from '@/test/rxtePowerColors.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend();
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

const button = () => screen.getByRole('button', { name: 'Compute' });
const change = (field: string, value: string) =>
  fireEvent.change(screen.getByLabelText(field), { target: { value } });

// The independently checked RXTE capture permits 2e-13 relative + 2e-15
// absolute in its FFT/variance reference. The actual Windows comparison to
// the historical wire values established these per-band binary64 ULP maxima
// and a one-ULP maximum for total rms. Unchanged bands remain exact.
// Use only those narrower measured bounds for the historical comparison;
// the live result and plot are still compared exactly.
const signedBandUlps = { A: 1n, B: 4n, C: 0n, D: 2n };
const errorBandUlps = { A: 2n, B: 0n, C: 0n, D: 0n };

function expectHistoricalArray(actual: Array<number | null> | undefined,
  expected: Array<number | null>, maxUlps: bigint, field: string) {
  expect(actual, field).toHaveLength(expected.length);
  const view = new DataView(new ArrayBuffer(8));
  const bits = (value: number) => {
    view.setFloat64(0, value);
    return view.getBigUint64(0);
  };
  expected.forEach((reference, i) => {
    const value = actual![i];
    const label = `${field}[${i}]`;
    if (reference === null || value === null || reference === 0 || value === 0) {
      expect(value, label).toBe(reference);
    } else {
      expect(Number.isFinite(value), label).toBe(true);
      expect(Math.sign(value), label).toBe(Math.sign(reference));
      const a = bits(value), b = bits(reference);
      expect(a > b ? a - b : b - a, label).toBeLessThanOrEqual(maxUlps);
    }
  });
}

it('preserves actual RXTE band powers, units, warnings and identities through form edits and refusals', async () => {
  const observation = (await dataApi.listEventLists()).data?.find(item => item.name === 'm82');
  if (!observation?.dataset_id) throw new Error('Missing RXTE observation');
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><PowerColorsPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await selectM82();
  expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.015625');
  expect(screen.getByLabelText('Segment size (s)')).toHaveValue('512');
  expect(screen.getAllByLabelText('f min').map(el => (el as HTMLInputElement).value))
    .toEqual(['0.00390625', '0.03125', '0.25', '2']);
  expect(screen.getAllByLabelText('f max').map(el => (el as HTMLInputElement).value))
    .toEqual(['0.03125', '0.25', '2', '16']);
  // The actual short observation cannot support the canonical 512 s grid.
  await userEvent.click(button());
  expect(await screen.findByRole('alert')).toHaveTextContent(/segment|duration|GTI/i);
  expect(savedAnalyses()['Power Colors']).toBeUndefined();
  change('Time bin dt (s)', '0.03125');
  expect(button()).toBeDisabled();
  expect(screen.getByText(/available Fourier support/)).toBeVisible();
  change('Time bin dt (s)', '0.015625');
  change('Segment size (s)', '64');
  expect(button()).toBeDisabled();
  expect(screen.getByText(/Fourier resolution/)).toBeVisible();

  change('Segment size (s)', '16');
  for (const [i, bounds] of Object.values(capture.request.freq_ranges).entries()) {
    fireEvent.change(screen.getAllByLabelText('f min')[i], { target: { value: String(bounds[0]) } });
    fireEvent.change(screen.getAllByLabelText('f max')[i], { target: { value: String(bounds[1]) } });
  }
  await userEvent.click(screen.getByRole('button', { name: 'PI' }));
  change('From (PI channel)', '0');
  change('To (PI channel)', '64');
  change('Store as (optional)', '../bad');
  expect(button()).toBeDisabled();
  change('Store as (optional)', capture.request.output_name);
  expect(button()).toBeEnabled();
  await userEvent.click(button());
  expect(await screen.findByText(/No segment has a positive/)).toBeVisible();
  expect(screen.getByText(/No segment has valid power colours/)).toBeVisible();
  const record = savedAnalyses()['Power Colors'];
  expect(record.resultInputs).toEqual({ operation: 'power_colors', ...capture.request,
    expected_dataset_id: observation.dataset_id });
  const result = record.result as PowerColorsData;
  expect(result).toMatchObject({
    name: capture.data.name, time: capture.data.time,
    band_order: capture.data.band_order, freq_ranges: capture.data.freq_ranges,
    band_bin_counts: capture.data.band_bin_counts, normalization: capture.data.normalization,
    variance_unit: capture.data.variance_unit,
    pc1: capture.data.pc1, pc1_err: capture.data.pc1_err,
    pc2: capture.data.pc2, pc2_err: capture.data.pc2_err,
    hue: capture.data.hue, hue_err: capture.data.hue_err,
    valid_segments: capture.data.valid_segments,
  });
  expect(Object.keys(result.power_colors).sort()).toEqual(Object.keys(capture.data.power_colors).sort());
  expect(Object.keys(result.band_variance_errors).sort()).toEqual(Object.keys(capture.data.band_variance_errors).sort());
  for (const label of capture.data.band_order) {
    const key = label as keyof typeof capture.data.power_colors;
    expectHistoricalArray(result.power_colors[key], capture.data.power_colors[key], signedBandUlps[key], `power_colors.${key}`);
    expectHistoricalArray(result.band_variance_errors[key], capture.data.band_variance_errors[key], errorBandUlps[key], `band_variance_errors.${key}`);
  }
  expectHistoricalArray(result.total_rms, capture.data.total_rms, 1n, 'total_rms');
  for (const warning of capture.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  type Chart = HTMLElement & { data: unknown[]; layout: unknown };
  await waitFor(() => {
    const plots = document.querySelectorAll<Chart>('.js-plotly-plot');
    expect(plots).toHaveLength(1);
    expect(plots[0].layout).toMatchObject({
      xaxis: { title: { text: 'Time (s)' } },
      yaxis: { type: 'linear', title: { text: 'Fractional variance (rms/mean)²' } },
    });
    expect(plots[0].data).toHaveLength(4);
    for (const [i, label] of capture.data.band_order.entries()) {
      const key = label as keyof typeof capture.data.power_colors;
      expect(plots[0].data[i]).toMatchObject({
        x: result.time, y: result.power_colors[key],
        error_y: { array: result.band_variance_errors[key], visible: true },
      });
    }
  });
  expect(result.power_colors.A.some(value => value !== null && value < 0)).toBe(true);
  await userEvent.click(button());
  expect(await screen.findByText(/already exists/i)).toBeVisible();
  expect(savedAnalyses()['Power Colors'].resultIdentity).toEqual(record.resultIdentity);
  fireEvent.change(screen.getAllByLabelText('f min')[0], { target: { value: '0.08' } });
  expect(screen.getByText(/Inputs have changed since this result/)).toBeVisible();
  expect(screen.getByText(/^A: 0.0625–0.125 Hz; B:/)).toBeVisible();
  expect(savedAnalyses()['Power Colors'].result).toEqual(record.result);
  for (const warning of capture.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  fireEvent.change(screen.getAllByLabelText('f min')[0], { target: { value: '0.0625' } });
  change('Store as (optional)', '');
  await userEvent.click(button());
  await waitFor(() => {
    expect(savedAnalyses()['Power Colors'].result).toMatchObject({
      name: null, power_colors: result.power_colors,
    });
  });
  const unnamed = savedAnalyses()['Power Colors'];
  expect(unnamed.resultInputs).not.toHaveProperty('output_name');
  expect(unnamed.resultIdentity?.resultId).not.toBe(record.resultIdentity?.resultId);
});
