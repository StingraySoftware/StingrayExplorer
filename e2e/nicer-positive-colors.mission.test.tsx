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
  await waitFor(() => expect(savedAnalyses()['Power Colors']?.result).toMatchObject({
    time: capture.data.time,
    valid_segments: [true, false, true, true],
    power_colors: capture.data.power_colors,
    band_variance_errors: capture.data.band_variance_errors,
    pc1: capture.data.pc1, pc1_err: capture.data.pc1_err,
    pc2: capture.data.pc2, pc2_err: capture.data.pc2_err,
    hue: capture.data.hue, hue_err: capture.data.hue_err,
    total_rms: capture.data.total_rms, total_rms_err: capture.data.total_rms_err,
  }), { timeout: 45_000 });
  const record = savedAnalyses()['Power Colors'];
  expect(record.resultInputs).toEqual({ operation: 'power_colors', ...capture.request, expected_dataset_id: source?.dataset_id });
  expect(record.resultIdentity?.resultId).toBeTruthy();
  expect(record.resultIdentity?.resultId).not.toBe(capture.data.provenance.result_id);
  type Plot = HTMLElement & { data: unknown[]; layout: unknown };
  await waitFor(() => {
    const plots = document.querySelectorAll<Plot>('.js-plotly-plot');
    expect(plots).toHaveLength(3);
    expect(plots[1].data[0]).toMatchObject({ x: capture.data.pc1, y: capture.data.pc2,
      error_x: { array: capture.data.pc1_err }, error_y: { array: capture.data.pc2_err } });
    expect(plots[2].data[0]).toMatchObject({ x: capture.data.hue, y: capture.data.total_rms,
      error_x: { array: capture.data.hue_err }, error_y: { array: capture.data.total_rms_err } });
    expect(plots[2].layout).toMatchObject({ xaxis: { range: [0, 360] } });
  });
  fireEvent.change(screen.getAllByLabelText('f min')[0], { target: { value: '0.08' } });
  expect(screen.getByText(/Inputs have changed since this result/)).toBeVisible();
  expect(screen.getByText(/^A: 0.0625–0.5 Hz; B:/)).toBeVisible();
  expect(savedAnalyses()['Power Colors']).toEqual(record);
  page.unmount(); client.clear();
}, 75_000);
