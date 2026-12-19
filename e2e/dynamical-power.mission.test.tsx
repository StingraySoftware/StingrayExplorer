import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { savedAnalyses } from '@/api/projectResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import { selectM82 } from '@/test/rxteEnergyForms';
import DynamicalPowerSpectrumPage from '@/pages/QuickLook/DynamicalPowerSpectrum';
import capture from '@/test/rxteDynamical.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend();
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
    dyn_ps: capture.data.dyn_ps, shape: capture.data.shape, norm: 'leahy', segment_size: 8,
  });
  for (const warning of capture.warnings) expect.soft(screen.queryAllByText(warning)).toHaveLength(1);
  await userEvent.click(screen.getByLabelText('log color'));
  await waitFor(() => {
    const chart = document.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(chart?.data[0]).toMatchObject({ x: capture.data.time, y: capture.data.freq, z: capture.data.dyn_ps });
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
  expect(unnamed.result).toMatchObject({ dyn_ps: capture.data.dyn_ps });
  expect(unnamed.resultInputs?.output_name).toBeUndefined();
  expect(unnamed.result).toHaveProperty('name', expect.any(String));
});
