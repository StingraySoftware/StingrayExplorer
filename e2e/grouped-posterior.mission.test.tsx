import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { posteriorApi, type PSDPosteriorView } from '@/api/posteriorApi';
import { PSD_POSTERIOR_ANALYSIS_LABEL } from '@/api/posteriorSession';
import { savedAnalyses } from '@/api/projectResults';
import PSDMCMCWorkbench from '@/components/modeling/PSDMCMCWorkbench';
import { modelingBackend } from './modelingBackend';

const backend = modelingBackend('tests.serve_grouped_posterior');
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

it('samples measured RXTE grouped powers through the real worker and displays the same geometry and prediction as direct sampling', async () => {
  const catalog = await posteriorApi.listFits();
  const fit = catalog.data?.find(entry => entry.name === 'fit');
  if (!fit?.group_range || !fit.eligible) throw new Error(catalog.message);
  const references = await posteriorApi.listPosteriors();
  const reference = references.data?.find(entry => entry.name === 'reference');
  if (!reference?.result_id) throw new Error(references.message);
  const direct = (await posteriorApi.getPosterior(reference.name, reference.result_id)).data;
  if (!direct?.grouping) throw new Error('Missing direct grouped posterior');
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><PSDMCMCWorkbench /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  const selection = await screen.findByRole('combobox', { name: 'Stored fit' });
  await waitFor(() => expect(selection).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(selection);
  await userEvent.click(await screen.findByRole('option', { name: /^fit \(constant\)/ }));
  expect(screen.getByText(/Grouped Gamma sampling uses the temporal averaging count/)).toBeVisible();
  await userEvent.click(screen.getByRole('combobox', { name: 'Noise level prior' }));
  await userEvent.click(screen.getByRole('option', { name: 'Log-uniform' }));
  change('Noise level lower prior bound', '0.1');
  change('Noise level upper prior bound', '10');
  change('Walkers', '4');
  change('Warmup steps', '20');
  change('Retained steps', '40');
  change('Predictive draws', '32');
  change('Random seed', '1932');
  change('Store posterior as', 'grouped-ui');
  const sample = screen.getByRole('button', { name: 'Sample posterior' });
  expect(sample).toBeEnabled();
  await userEvent.click(sample);
  expect(await screen.findByText('Recorded posterior: grouped-ui', {}, { timeout: 60_000 })).toBeVisible();
  await waitFor(() => expect(savedAnalyses()[PSD_POSTERIOR_ANALYSIS_LABEL]?.result).toBeDefined());
  const view = savedAnalyses()[PSD_POSTERIOR_ANALYSIS_LABEL].result as PSDPosteriorView;
  expect(view.parent_fit.result_id).toBe(fit.result_id);
  expect(view.result_id).not.toBe(direct.result_id);
  expect(view.grouping).toEqual(direct.grouping);
  expect(view.freq).toEqual(direct.freq);
  expect(view.power).toEqual(direct.power);
  expect(view.predictive).toEqual(direct.predictive);
  expect(view.posterior_samples).toEqual(direct.posterior_samples);
  expect(view.summaries).toEqual(direct.summaries);
  expect(screen.getByText(/Grouped-bin posterior with 12 temporal averages/)).toBeVisible();
  const predictive = screen.getByRole('img', { name: 'Posterior predictive spectrum' });
  await waitFor(() => {
    const graph = predictive.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(graph?.data).toEqual(expect.arrayContaining([
      expect.objectContaining({ name: 'Observed powers', x: direct.freq, y: direct.power }),
      expect.objectContaining({ name: 'Observed-power predictive interval', x: direct.freq, y: direct.predictive.observed_power_quantiles.at(-1) }),
    ]));
    expect(graph?.layout).toMatchObject({
      xaxis: { title: { text: 'Frequency (Hz)' } }, yaxis: { title: { text: 'Power (leahy)' } },
    });
  }, { timeout: 20_000 });
}, 90_000);
