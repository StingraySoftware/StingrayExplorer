import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { apiClient } from '@/api/client';
import { dataApi } from '@/api/dataApi';
import { resultsApi } from '@/api/resultsApi';
import { spectrumApi } from '@/api/spectrumApi';
import { savedAnalyses } from '@/api/projectResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import CrossDelay from '@/components/analysis/CrossDelay';
import capture from '@/test/rxteCrossSpectrum.json';
import delay from '@/test/rxteCrossDelayView.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend({ crossWorkflows: true, dynamicalJobs: true });
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

it('fits and plots measured two-band complex components, with pinned identity and cancellation', async () => {
  const observation = (await dataApi.listEventLists()).data?.find(row => row.name === 'm82');
  if (!observation?.dataset_id) throw new Error('Missing RXTE observation');
  const source = await apiClient.post<{ result_id: string; name: string }>('/api/spectrum/cross-spectrum', {
    ...capture.single.request, expected_dataset_ids: [observation.dataset_id, observation.dataset_id],
  });
  if (!source.success || !source.data) throw new Error(source.message);
  const parent = source.data;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter>
        <CrossDelay page="CrossSpectrum" name={parent.name} id={parent.result_id} disabled={false} />
      </MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  const panel = within(screen.getByRole('region', { name: 'Cross-spectrum delay fit' }));
  const fit = panel.getByRole('button', { name: 'Fit complex delay' });
  const change = (label: string, value: string) => fireEvent.change(panel.getByLabelText(label), { target: { value } });
  change('Minimum frequency (Hz)', String(delay.params.minimum_frequency));
  change('Maximum frequency (Hz)', String(delay.params.maximum_frequency));
  change('Delay limit (s)', '-1');
  expect(fit).toBeDisabled();
  change('Delay limit (s)', String(delay.params.maximum_delay));
  change('Store delay fit as (optional)', ' m82_delay_single');
  expect(fit).toBeDisabled();
  change('Store delay fit as (optional)', 'm82_delay_single');
  await waitFor(() => expect(fit).toBeEnabled());
  await userEvent.click(fit);
  expect(await panel.findByText(/Descriptive only\. No uncertainty or detection significance is inferred/, {}, { timeout: 30_000 })).toBeVisible();
  const key = 'CrossSpectrum delay fit';
  const saved = savedAnalyses()[key];
  expect(saved.resultInputs).toMatchObject({ name: parent.name, expected_result_id: parent.result_id, ...delay.params });
  const record = saved.result as typeof delay;
  for (const field of ['delay', 'amplitude', 'relative_residual_power'] as const) {
    expect(record[field]).toBeCloseTo(delay[field], 11);
  }
  expect(await panel.findByRole('button', { name: 'Export result for m82_delay_single (analysis result)' }, { timeout: 10_000 })).toBeVisible();
  const trace = () => screen.getByRole('region', { name: 'Cross-spectrum delay fit' }).querySelectorAll<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
  await waitFor(() => expect(trace()).toHaveLength(2), { timeout: 10_000 });
  for (const [index, part] of (['real', 'imag'] as const).entries()) {
    const chart = trace()?.[index];
    expect.soft(chart?.layout).toMatchObject({
      xaxis: { title: { text: 'Frequency (Hz)' } },
      yaxis: { title: { text: `${index === 0 ? 'Real' : 'Imaginary'} cross power (frac, ${delay.unit})` } },
    });
    for (const [i, component] of (['cross', 'model', 'residual'] as const).entries()) {
      const field = `${component}_${part}` as const;
      const series = chart?.data[i] as { x: number[]; y: number[]; visible: boolean | string };
      expect(series.x).toEqual(delay.freq);
      expect(series.y).toHaveLength(delay.freq.length);
      series.y.forEach((value, j) => expect(value).toBeCloseTo(delay[field][j], 11));
      expect(series.visible).toEqual(i === 2 ? 'legendonly' : true);
    }
  }
  await userEvent.click(fit);
  expect(await panel.findByText(/already exists/)).toBeVisible();
  expect(savedAnalyses()[key].resultIdentity).toEqual(saved.resultIdentity);
  const release = await backend.reserveWorkerMemory();
  try {
    change('Store delay fit as (optional)', 'm82_delay_cancel');
    await userEvent.click(fit);
    expect(await panel.findByText('Waiting for shared memory budget')).toBeVisible();
    await userEvent.click(panel.getByRole('button', { name: 'Cancel delay fit' }));
    expect(await panel.findByText('The background analysis was cancelled')).toBeVisible();
    expect(savedAnalyses()[key].resultIdentity).toEqual(saved.resultIdentity);
  } finally { release(); }
  const results = (await resultsApi.listStoredResults()).data ?? [];
  expect(results.find(row => row.name === 'm82_delay_single')?.result_id).toBe(saved.resultIdentity?.resultId);
  expect(results.some(row => row.name === 'm82_delay_cancel')).toBe(false);
  expect((await spectrumApi.listSpectra()).data?.find(row => row.name === parent.name)?.result_id).toBe(parent.result_id);
}, 90_000);
