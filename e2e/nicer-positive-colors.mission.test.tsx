import { existsSync } from 'node:fs';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { dataApi } from '@/api/dataApi';
import { savedAnalyses } from '@/api/projectResults';
import PowerColorsPage from '@/pages/QuickLook/PowerColors';
import capture from '@/test/nicerPositivePowerColors.json';
import { measuredStatisticsBackend } from './measuredStatisticsBackend';

const available = existsSync('/Volumes/data/StingrayExplorer/mission-observations/nicer/1200120106-zenodo-v1/ni1200120106_0mpu7_cl_bary.evt');
const backend = measuredStatisticsBackend('colors');
beforeAll(async () => { if (available) await backend.start(); });
afterAll(async () => { if (available) await backend.stop(); publishBackendEpoch(null, true); });

// The historical capture is from M1. Independent NICER science checks on
// Ubuntu binary128 and Windows ARM64 binary64 measured these exact field-wise
// JSON distances, also enforced by test_nicer_positive_power_colors.py.
const bands = ['A', 'B', 'C', 'D'] as const;
const bandBounds = {
  power_colors: { A: 1, B: 0, C: 1, D: 2 },
  band_variance_errors: { A: 1, B: 1, C: 1, D: 2 },
} as const;
const scalarBounds = [
  ['pc1', 2], ['pc1_err', 4], ['pc2', 2], ['pc2_err', 2],
  ['hue', 0], ['hue_err', 2], ['total_rms', 0], ['total_rms_err', 0],
] as const;

function expectHistoricalWire(field: string, actual: readonly (number | null)[], expected: readonly (number | null)[], maximum: number) {
  expect(actual, field).toHaveLength(expected.length);
  const view = new DataView(new ArrayBuffer(8));
  const bits = (value: number) => {
    view.setFloat64(0, value);
    return view.getBigUint64(0);
  };
  for (const [index, reference] of expected.entries()) {
    const value = actual[index];
    const item = `${field}[${index}]`;
    if (reference === null || value === null) {
      expect(value, item).toBe(reference);
      continue;
    }
    expect(Number.isFinite(reference) && Number.isFinite(value), item).toBe(true);
    expect(Math.sign(value), item).toBe(Math.sign(reference));
    if (maximum === 0 || reference === 0 || value === 0) {
      expect(value, item).toBe(reference);
      continue;
    }
    const left = bits(reference);
    const right = bits(value);
    const distance = left >= right ? left - right : right - left;
    expect(distance, `${item} binary64 ULP distance`).toBeLessThanOrEqual(BigInt(maximum));
  }
}

it.skipIf(!available)('runs actual NICER colour measurements and renders the signed bands, ratios and hue with real uncertainties', async () => {
  const source = (await dataApi.listEventLists()).data?.find(item => item.name === capture.request.event_list_name);
  expect(source?.n_events).toBe(capture.source.selection.n_photons);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const page = render(<QueryClientProvider client={client}><BackendStatusProvider source={backend.source}>
    <MemoryRouter><PowerColorsPage /></MemoryRouter>
  </BackendStatusProvider></QueryClientProvider>);
  const combo = await screen.findByLabelText('Event list');
  await waitFor(() => expect(combo).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(combo);
  await userEvent.click(await screen.findByRole('option', { name: /nicer-colours/ }));
  fireEvent.change(screen.getByLabelText('Segment size (s)'), { target: { value: String(capture.request.segment_size) } });
  for (const [i, bounds] of Object.values(capture.request.freq_ranges).entries()) {
    fireEvent.change(screen.getAllByLabelText('f min')[i], { target: { value: String(bounds[0]) } });
    fireEvent.change(screen.getAllByLabelText('f max')[i], { target: { value: String(bounds[1]) } });
  }
  fireEvent.change(screen.getByLabelText('Store as (optional)'), { target: { value: capture.request.output_name } });
  const run = screen.getByRole('button', { name: 'Compute' });
  await waitFor(() => expect(run).toBeEnabled());
  await userEvent.click(run);
  await waitFor(() => expect(savedAnalyses()['Power Colors']?.result).toBeTruthy(), { timeout: 45_000 });
  const record = savedAnalyses()['Power Colors'];
  const result = record.result as typeof capture.data;
  expect(result).toMatchObject({
    time: capture.data.time,
    valid_segments: [true, false, true, true],
    band_order: capture.data.band_order,
    freq_ranges: capture.data.freq_ranges,
    hue_center: capture.data.hue_center,
    warnings: capture.data.warnings,
  });
  for (const field of ['power_colors', 'band_variance_errors'] as const) {
    expect(Object.keys(result[field])).toEqual(Object.keys(capture.data[field]));
    for (const band of bands) {
      expectHistoricalWire(`${field}.${band}`, result[field][band], capture.data[field][band], bandBounds[field][band]);
    }
  }
  for (const [field, maximum] of scalarBounds) {
    expectHistoricalWire(field, result[field], capture.data[field], maximum);
  }
  expect(record.resultInputs).toEqual({ operation: 'power_colors', ...capture.request, expected_dataset_id: source?.dataset_id });
  expect(record.resultIdentity?.resultId).toBeTruthy();
  expect(record.resultIdentity?.resultId).not.toBe(capture.data.provenance.result_id);
  expect(result.provenance.result_id).toBe(record.resultIdentity?.resultId);
  expect(result.provenance.input_source.dataset_id).toBe(source?.dataset_id);
  type Plot = HTMLElement & { data: unknown[]; layout: unknown };
  await waitFor(() => {
    const plots = document.querySelectorAll<Plot>('.js-plotly-plot');
    expect(plots).toHaveLength(3);
    // The plots must still reproduce the live result exactly, including all
    // measured values, nulls and uncertainties; no ULP comparison at this step.
    expect(plots[0].data).toHaveLength(bands.length);
    for (const [index, band] of bands.entries()) {
      expect(plots[0].data[index]).toMatchObject({ x: result.time, y: result.power_colors[band],
        error_y: { array: result.band_variance_errors[band] } });
    }
    expect(plots[1].data[0]).toMatchObject({ x: result.pc1, y: result.pc2,
      error_x: { array: result.pc1_err }, error_y: { array: result.pc2_err } });
    expect(plots[2].data[0]).toMatchObject({ x: result.hue, y: result.total_rms,
      error_x: { array: result.hue_err }, error_y: { array: result.total_rms_err } });
    expect(plots[2].layout).toMatchObject({ xaxis: { range: [0, 360] } });
  });
  fireEvent.change(screen.getAllByLabelText('f min')[0], { target: { value: '0.08' } });
  expect(screen.getByText(/Inputs have changed since this result/)).toBeVisible();
  expect(screen.getByText(/^A: 0.0625–0.5 Hz; B:/)).toBeVisible();
  expect(savedAnalyses()['Power Colors']).toEqual(record);
  page.unmount(); client.clear();
}, 75_000);
