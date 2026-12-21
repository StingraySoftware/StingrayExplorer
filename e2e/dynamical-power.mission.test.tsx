import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { jobApi } from '@/api/jobApi';
import { spectrumApi } from '@/api/spectrumApi';
import { savedAnalyses } from '@/api/projectResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import { selectM82 } from '@/test/rxteEnergyForms';
import DynamicalPowerSpectrumPage from '@/pages/QuickLook/DynamicalPowerSpectrum';
import capture from '@/test/rxteDynamical.json';
import { missionBackend } from './missionBackend';
import { expectRxteDynamicalPower } from './rxteDynamicalOracle';

const backend = missionBackend({ dynamicalJobs: true });
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

it('retains the measured dynamical matrix, exact names and clock warnings', async () => {
  const observation = (await dataApi.listEventLists()).data?.find(item => item.name === 'm82');
  if (!observation?.dataset_id) throw new Error('Missing RXTE observation');
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><DynamicalPowerSpectrumPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await selectM82();
  const change = (field: string, value: string) =>
    fireEvent.change(screen.getByLabelText(field), { target: { value } });
  const compute = screen.getByRole('button', { name: 'Compute' });
  change('Time bin dt (s)', String(capture.request.dt));
  change('Segment size (s)', String(capture.request.segment_size));
  for (const invalid of [' ', ' m82_dynamic', 'm82_dynamic ', 'm82/dynamic']) {
    change('Store as (optional)', invalid);
    expect.soft(compute).toBeDisabled();
  }
  change('Store as (optional)', capture.request.output_name);
  expect(compute).toBeEnabled();
  await userEvent.click(compute);
  expect(await screen.findByText('63 freqs × 12 segments')).toBeVisible();
  const record = savedAnalyses()['Dynamical Power Spectrum'];
  expect(record.resultInputs).toEqual({ operation: 'dynamical_power_spectrum',
    ...capture.request, expected_dataset_id: observation.dataset_id });
  expect(record.result).toMatchObject({
    name: capture.data.name, freq: capture.data.freq, time: capture.data.time,
    shape: capture.data.shape, norm: 'leahy', segment_size: 8,
  });
  const livePower = expectRxteDynamicalPower(record.result);
  for (const warning of capture.warnings) expect.soft(screen.queryAllByText(warning)).toHaveLength(1);
  await userEvent.click(screen.getByLabelText('log color'));
  await waitFor(() => {
    const chart = document.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(chart?.data[0]).toMatchObject({ x: capture.data.time, y: capture.data.freq, z: livePower });
    expect(chart?.layout).toMatchObject({
      xaxis: { title: { text: 'Time (s)' } }, yaxis: { title: { text: 'Frequency (Hz)' } },
    });
  });
  await userEvent.click(compute);
  expect(await screen.findByText(/already exists/i)).toBeVisible();
  expect(savedAnalyses()['Dynamical Power Spectrum'].resultIdentity).toEqual(record.resultIdentity);
  for (const warning of capture.warnings) expect.soft(screen.queryAllByText(warning)).toHaveLength(1);
  change('Store as (optional)', '');
  await userEvent.click(compute);
  await waitFor(() => {
    expect(savedAnalyses()['Dynamical Power Spectrum'].resultIdentity?.resultId)
      .not.toBe(record.resultIdentity?.resultId);
  });
  const unnamed = savedAnalyses()['Dynamical Power Spectrum'];
  expect(unnamed.result).toMatchObject({ dyn_ps: livePower });
  expect(unnamed.resultInputs?.output_name).toBeUndefined();
  expect(unnamed.result).toHaveProperty('name', expect.any(String));
});


it('runs and cancels genuine dynamical workers while preserving the previous RXTE result', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><DynamicalPowerSpectrumPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await selectM82();
  const change = (field: string, value: string) =>
    fireEvent.change(screen.getByLabelText(field), { target: { value } });
  const button = (name: string) => screen.getByRole('button', { name });
  change('Time bin dt (s)', String(capture.request.dt));
  change('Segment size (s)', String(capture.request.segment_size));
  change('Store as (optional)', 'dynamic_background');
  await userEvent.click(screen.getByLabelText('Run in background (cancellable)'));
  await userEvent.click(button('Compute'));
  expect(await screen.findByTestId('background-job')).toBeVisible();
  expect(await screen.findByText('63 freqs × 12 segments', {}, { timeout: 20000 })).toBeVisible();
  const original = savedAnalyses()['Dynamical Power Spectrum'];
  expect(original.result).toMatchObject({ name: 'dynamic_background', freq: capture.data.freq,
    time: capture.data.time, shape: capture.data.shape, norm: 'leahy', segment_size: 8 });
  const livePower = expectRxteDynamicalPower(original.result);
  const latest = async () => {
    const response = await jobApi.listJobs();
    if (!response.success || !response.data?.length) throw new Error('No actual dynamical job');
    return response.data[0];
  };
  const completed = await latest();
  expect(completed.status).toBe('completed');
  expect(completed.result?.result_id).toBe(original.resultIdentity?.resultId);
  expect(completed.partial_count).toBeGreaterThan(0);
  const partials = await jobApi.getJobPartials(completed.id);
  expect(partials.data?.[0]).toMatchObject({
    preview: true, n_segments: 12, freq: capture.data.freq,
    time: capture.data.time, dyn_ps: livePower,
  });
  const release = await backend.reserveWorkerMemory();
  try {
    change('Store as (optional)', 'dynamic_pending');
    await userEvent.click(button('Compute'));
    expect(await screen.findByText('Waiting for shared memory budget')).toBeVisible();
    expect((await latest()).status).toBe('pending');
    await userEvent.click(button('Cancel'));
    expect(await screen.findByText('The background analysis was cancelled')).toBeVisible();
    expect((await latest()).status).toBe('cancelled');
  } finally {
    release();
  }
  expect(screen.getByText('The background analysis was cancelled').closest('[role="alert"]'))
    .toHaveClass('MuiAlert-colorInfo');
  expect(screen.queryByText(/The latest request failed/)).toBeNull();
  expect(savedAnalyses()['Dynamical Power Spectrum'].resultIdentity).toEqual(original.resultIdentity);
  expect(screen.getByText('63 freqs × 12 segments')).toBeVisible();
  expect((await spectrumApi.listSpectra()).data?.some(row => row.name === 'dynamic_pending')).toBe(false);

  change('Store as (optional)', 'dynamic_running');
  await userEvent.click(button('Compute'));
  await waitFor(async () => expect((await latest()).status).toBe('running'), { timeout: 10000 });
  await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
  expect(await screen.findByText('The background analysis was cancelled')).toBeVisible();
  expect((await latest()).status).toBe('cancelled');
  expect(savedAnalyses()['Dynamical Power Spectrum'].resultIdentity).toEqual(original.resultIdentity);

  change('Store as (optional)', 'dynamic_refused');
  change('Segment size (s)', '512');
  await userEvent.click(button('Compute'));
  expect(await screen.findByText(/The latest request failed/, {}, { timeout: 20000 })).toBeVisible();
  const failed = await latest();
  expect(failed.status).toBe('failed');
  expect(failed.error).toMatch(/segment|GTI|duration/i);
  expect(screen.getByText(failed.error!).closest('[role="alert"]')).toHaveClass('MuiAlert-colorError');
  expect(savedAnalyses()['Dynamical Power Spectrum'].resultIdentity).toEqual(original.resultIdentity);
  for (const warning of capture.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  const spectra = (await spectrumApi.listSpectra()).data ?? [];
  expect(spectra.some(row => ['dynamic_pending', 'dynamic_running', 'dynamic_refused'].includes(row.name))).toBe(false);
});


it('displays the real RXTE worker preview before a bounded full-matrix result', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><DynamicalPowerSpectrumPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await selectM82();
  const change = (field: string, value: string) =>
    fireEvent.change(screen.getByLabelText(field), { target: { value } });
  change('Time bin dt (s)', String(1 / 32768));
  change('Segment size (s)', '1');
  change('Store as (optional)', 'dynamic_preview');
  await userEvent.click(screen.getByLabelText('Normalization'));
  await userEvent.click(await screen.findByRole('option', { name: 'frac' }));
  await userEvent.click(screen.getByLabelText('Run in background (cancellable)'));
  await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
  expect(await screen.findByText(/Preview: first 16 segments/, {}, { timeout: 20000 })).toBeVisible();
  expect(await screen.findByText(/Displaying 512 × 99 averaged cells/, {}, { timeout: 30000 })).toBeVisible();
  expect(screen.queryByText(/Preview: first/)).toBeNull();
  expect(screen.getByText(/not a rebinned spectrum or a basis for statistical calculations/)).toBeVisible();
  const completed = (await jobApi.listJobs()).data?.[0];
  expect(completed?.status).toBe('completed');
  expect(completed?.result?.name).toBe('dynamic_preview');
  const record = savedAnalyses()['Dynamical Power Spectrum'];
  expect(record.result).toMatchObject({
    name: 'dynamic_preview', shape: [16383, 99], norm: 'frac',
    display_projection: {
      method: 'finite_mean', full_shape: [16383, 99], display_shape: [512, 99],
    },
  });
  const result = record.result as { freq: number[]; time: number[]; dyn_ps: number[][] };
  expect(result.freq).toHaveLength(512);
  expect(result.time).toHaveLength(99);
  expect(result.dyn_ps).toHaveLength(512);
  expect(result.dyn_ps.every(row => row.length === 99)).toBe(true);
  // Independent photon-count FFT, verified in test_rxte_dynamical_view.py.
  expect(result.dyn_ps[0][0]).toBeCloseTo(0.3223913583557738, 12);
  expect(result.dyn_ps[255][49]).toBeCloseTo(0.04770686592734475, 12);
  expect(result.dyn_ps[511][98]).toBeCloseTo(0.06850850929493492, 12);
  const partials = await jobApi.getJobPartials<{ dyn_ps: number[][] }>(completed!.id);
  const preview = partials.data?.[0].dyn_ps;
  expect(preview?.[0][0]).toBeCloseTo(0.26653669122374185, 12);
  expect(preview?.[255][8]).toBeCloseTo(0.03649365477902382, 12);
  expect(preview?.[511][15]).toBeCloseTo(0.05750049749433636, 12);
}, 60000);
