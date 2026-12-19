import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { modelingApi, type PSDFitResult } from '@/api/modelingApi';
import { posteriorApi, type PSDPosteriorView } from '@/api/posteriorApi';
import { PSD_FIT_ANALYSIS_LABEL } from '@/api/modelingSession';
import { PSD_POSTERIOR_ANALYSIS_LABEL } from '@/api/posteriorSession';
import { savedAnalyses } from '@/api/projectResults';
import { BackendStatusProvider } from '@/context/BackendContext';
import FitComparison from '@/components/modeling/FitComparison';
import PSDModelingWorkbench from '@/components/modeling/PSDModelingWorkbench';
import PSDMCMCWorkbench from '@/components/modeling/PSDMCMCWorkbench';
import { modelingBackend } from './modelingBackend';

// RXTE M82 full measured 24 x 4 s spectrum, dt=1/64 s, Leahy.
// serve_modeling_forms checks its parent against direct Stingray and independent FFTs.
const backend = modelingBackend('tests.serve_modeling_forms');
const clients: QueryClient[] = [];
const spectrumName = 'original-averaged-psd';
const compareLabel = 'PSD fit comparison';

beforeAll(async () => { await backend.start(); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });
afterEach(() => {
  cleanup();
  for (const client of clients.splice(0)) client.clear();
});

function renderWorkflow() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter>
        <nav><Link to="/">Builder</Link> <Link to="/compare">Comparison</Link> <Link to="/mcmc">Posterior</Link></nav>
        <Routes>
          <Route path="/" element={<PSDModelingWorkbench />} />
          <Route path="/compare" element={<FitComparison />} />
          <Route path="/mcmc" element={<PSDMCMCWorkbench />} />
        </Routes>
      </MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

const field = (name: string) => screen.getByLabelText(name, { exact: true });
const button = (name: string) => screen.getByRole('button', { name });
function change(label: string, value: string) { fireEvent.change(field(label), { target: { value } }); }
async function choose(label: string, option: string | RegExp) {
  const select = await screen.findByRole('combobox', { name: label });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(select);
  await userEvent.click(await screen.findByRole('option', { name: option }));
}
async function fit(name: string) {
  change('Store fit as', name);
  await userEvent.click(button('Fit PSD'));
  await waitFor(() => expect(savedAnalyses()[PSD_FIT_ANALYSIS_LABEL]?.result).toMatchObject({ name }), { timeout: 40_000 });
  const result = savedAnalyses()[PSD_FIT_ANALYSIS_LABEL].result as PSDFitResult;
  expect(await screen.findByText(`Result ID: ${result.result_id}`, { exact: true })).toBeVisible();
  expect(result.convergence.success).toBe(true);
  const stored = await modelingApi.getFit(name, result.result_id);
  expect(stored.success).toBe(true);
  expect(stored.data).toEqual(result);
  return result;
}

it('retains the component drafts and compares two measured fits on identical bins', async () => {
  const source = (await modelingApi.listSpectra()).data?.find(item => item.name === spectrumName);
  expect(source?.eligible).toBe(true);
  expect(source?.n_bins).toBe(127);
  renderWorkflow();
  await choose('Stored power spectrum', new RegExp(spectrumName));
  await waitFor(() => expect(button('Fit PSD')).toBeEnabled());
  const simple = await fit('builder-flat-noise');
  expect(simple.parent.result_id).toBe(source?.result_id);
  await choose('Model preset', 'Component builder');
  await choose('Continuum', 'Bending power law');
  await choose('Lorentzian peaks', /^3$/);
  change('Lorentzian 3 centroid (Hz) starting value', '6.5');
  await choose('Lorentzian peaks', /^2$/);
  change('Lorentzian 2 FWHM (Hz) lower bound', '0');
  expect(button('Fit PSD')).toBeDisabled();
  change('Lorentzian 2 FWHM (Hz) lower bound', '0.001');
  change('Noise level starting value', '2.5');
  change('Noise level upper bound', '20');
  for (const [label, value] of Object.entries({
    'Continuum amplitude': '0.2', 'Continuum index': '0.35',
    'Bend frequency (Hz)': '1.4', 'Index increase': '1.25',
    'Lorentzian 1 peak height': '0.4', 'Lorentzian 1 centroid (Hz)': '2.5', 'Lorentzian 1 FWHM (Hz)': '0.4',
    'Lorentzian 2 peak height': '0.8', 'Lorentzian 2 centroid (Hz)': '5', 'Lorentzian 2 FWHM (Hz)': '0.25',
  })) {
    change(label + ' starting value', value);
    await userEvent.click(screen.getByRole('checkbox', { name: 'Fix ' + label }));
  }
  await choose('Model preset', 'Constant noise');
  expect(field('Noise level starting value')).toHaveValue('2');
  await choose('Model preset', 'Component builder');
  expect(field('Noise level starting value')).toHaveValue('2.5');
  const built = await fit('builder-two-peaks');
  expect(built.parent).toEqual(simple.parent);
  expect(built.model).toBe('components_bend_2');
  expect(built.statistics.n_free).toBe(1);
  expect(built.freq).toEqual(simple.freq);
  expect(built.power).toEqual(simple.power);
  expect(built.m).toBe(24);
  expect(Object.keys(built.components).sort()).toEqual(['continuum', 'lorentzian', 'lorentzian_2', 'noise']);

  const mean = simple.power.reduce((sum, power) => sum + power, 0) / simple.power.length;
  expect(simple.parameters.find(row => row.name === 'noise')?.value).toBeCloseTo(mean, 7);
  const peak = (frequency: number, height: number, centroid: number, halfWidth: number) =>
    height * halfWidth ** 2 / ((frequency - centroid) ** 2 + halfWidth ** 2);
  const components = built.freq.map((frequency, index) => {
    const continuum = 0.2 * frequency ** -0.35 * (2.4 / (frequency + 1.4)) ** 1.25;
    const first = peak(frequency, 0.4, 2.5, 0.2);
    const second = peak(frequency, 0.8, 5, 0.125);
    expect(built.components.continuum[index]).toBeCloseTo(continuum, 12);
    expect(built.components.lorentzian[index]).toBeCloseTo(first, 12);
    expect(built.components.lorentzian_2[index]).toBeCloseTo(second, 12);
    return continuum + first + second;
  });
  let lower = 0.01;
  let upper = 20;
  for (let iteration = 0; iteration < 80; iteration++) {
    const midpoint = (lower + upper) / 2;
    const derivative = components.reduce((score, offset, index) =>
      score + (midpoint + offset - built.power[index]) / (midpoint + offset) ** 2, 0);
    if (derivative > 0) upper = midpoint;
    else lower = midpoint;
  }
  const fittedNoise = built.parameters.find(row => row.name === 'noise')!.value;
  expect(fittedNoise).toBeCloseTo((lower + upper) / 2, 6);
  const gain = components.reduce((sum, offset, index) => {
    const model = fittedNoise + offset;
    expect(built.model_power[index]).toBeCloseTo(model, 12);
    return sum + 24 * (Math.log(simple.model_power[index] / model) +
      built.power[index] / simple.model_power[index] - built.power[index] / model);
  }, 0);

  await choose('Lorentzian peaks', /^3$/);
  expect(field('Lorentzian 3 centroid (Hz) starting value')).toHaveValue('6.5');
  await userEvent.click(screen.getByRole('link', { name: 'Comparison' }));
  await userEvent.click(button('Compare fits on identical bins'));
  await choose('Reference fit', /builder-flat-noise/);
  await choose('Comparison fit', /builder-flat-noise/);
  expect(button('Compare fits')).toBeDisabled();
  await choose('Comparison fit', /builder-two-peaks/);
  const panel = screen.getByRole('region', { name: 'Descriptive comparison' });
  fireEvent.change(within(panel).getByLabelText('Store as (optional)'), { target: { value: 'builder-comparison' } });
  await userEvent.click(button('Compare fits'));
  await waitFor(() => expect(savedAnalyses()[compareLabel]?.result).toBeDefined(), { timeout: 40_000 });
  const snapshot = savedAnalyses()[compareLabel];
  const outcome = snapshot.result as { fits: Record<string, { result_id: string }>; nested: boolean;
    n_bins: number; delta_log_likelihood: number[]; delta_aic: number[]; delta_bic: number[] };
  expect(snapshot.resultIdentity?.resultId).toBeTruthy();
  expect(snapshot.resultInputs).toMatchObject({ fit_names: [simple.name, built.name], expected_fit_ids: [simple.result_id, built.result_id], output_name: 'builder-comparison' });
  expect(outcome.fits['1'].result_id).toBe(simple.result_id);
  expect(outcome.fits['2'].result_id).toBe(built.result_id);
  expect(outcome.nested).toBe(false);
  expect(outcome.n_bins).toBe(simple.freq.length);
  expect(outcome.delta_log_likelihood[1]).toBeCloseTo(gain, 9);
  expect(outcome.delta_aic[1]).toBeCloseTo(-2 * gain, 9);
  expect(outcome.delta_bic[1]).toBeCloseTo(-2 * gain, 9);
  const table = within(panel).getByRole('table', { name: 'Fit comparison statistics' });
  expect(within(table).getAllByText(outcome.delta_aic[1].toPrecision(8), { exact: true }).length).toBeGreaterThan(0);
  fireEvent.change(within(panel).getByLabelText('Store as (optional)'), { target: { value: 'next-comparison' } });
  expect(savedAnalyses()[compareLabel].resultInputs).toEqual(snapshot.resultInputs);
  await userEvent.click(screen.getByRole('link', { name: 'Builder' }));
  await userEvent.click(screen.getByRole('link', { name: 'Comparison' }));
  expect(within(screen.getByRole('region', { name: 'Descriptive comparison' })).getByLabelText('Store as (optional)')).toHaveValue('next-comparison');
  console.info(`RXTE M82 component builder: noise=${fittedNoise}, mean=${mean}, likelihood gain=${gain}, delta AIC=${outcome.delta_aic[1]}`);
}, 90_000);

it('validates explicit Cauchy prior controls and keeps the recorded measured posterior separate from its unsent draft', async () => {
  renderWorkflow();
  await choose('Stored power spectrum', new RegExp(spectrumName));
  await choose('Model preset', 'Constant noise');
  await waitFor(() => expect(button('Fit PSD')).toBeEnabled());
  const parent = await fit('cauchy-ui-fit');
  expect(parent.parent.name).toBe(spectrumName);
  await userEvent.click(screen.getByRole('link', { name: 'Posterior' }));
  await choose('Stored fit', /cauchy-ui-fit/);
  change('Store posterior as', 'cauchy-ui-posterior');
  await choose('Noise level prior', 'Truncated Cauchy');
  for (const [label, value] of Object.entries({
    'Noise level lower prior bound': '0.1', 'Noise level upper prior bound': '10',
    'Noise level prior location': '2', 'Noise level prior scale': '0',
    'Walkers': '8', 'Warmup steps': '20', 'Retained steps': '40',
    'Predictive draws': '32', 'Random seed': '114',
  })) change(label, value);
  expect(button('Sample posterior')).toBeDisabled();
  change('Noise level prior scale', '0.4');
  await choose('Noise level prior', /^Uniform$/);
  await choose('Noise level prior', 'Truncated Cauchy');
  expect(field('Noise level prior location')).toHaveValue('2');
  expect(field('Noise level prior scale')).toHaveValue('0.4');
  expect(button('Sample posterior')).toBeEnabled();
  await userEvent.click(button('Sample posterior'));
  await waitFor(() => expect(savedAnalyses()[PSD_POSTERIOR_ANALYSIS_LABEL]?.result).toMatchObject({ name: 'cauchy-ui-posterior' }), { timeout: 40_000 });
  const result = savedAnalyses()[PSD_POSTERIOR_ANALYSIS_LABEL].result as PSDPosteriorView;
  expect(await screen.findByText(`Result ID: ${result.result_id}`, { exact: true })).toBeVisible();
  expect(result.parent_fit.result_id).toBe(parent.result_id);
  expect(result.source_spectrum).toEqual(parent.parent);
  expect(result.priors.noise).toEqual({ kind: 'truncated_cauchy', lower: 0.1, upper: 10, location: 2, scale: 0.4 });
  expect(result.posterior_samples).toHaveLength(320);
  expect(result.posterior_samples.every(([sample]) => sample > 0.1 && sample < 10)).toBe(true);
  const table = screen.getByRole('table', { name: 'Recorded posterior priors' });
  expect(table).toHaveTextContent(/Truncated Cauchy .*location .*scale/);
  change('Noise level prior scale', '0.6');
  const recorded = savedAnalyses()[PSD_POSTERIOR_ANALYSIS_LABEL].result as PSDPosteriorView;
  expect(recorded).toEqual(result);
  const stored = await posteriorApi.getPosterior(result.name, result.result_id);
  expect(stored.success).toBe(true);
  expect(stored.data?.priors).toEqual(result.priors);
  await userEvent.click(screen.getByRole('link', { name: 'Builder' }));
  await userEvent.click(screen.getByRole('link', { name: 'Posterior' }));
  expect(await screen.findByLabelText('Noise level prior scale')).toHaveValue('0.6');
  expect(screen.getByRole('table', { name: 'Recorded posterior priors' })).toHaveTextContent(/Truncated Cauchy .*location .*scale/);
  expect((savedAnalyses()[PSD_POSTERIOR_ANALYSIS_LABEL].result as PSDPosteriorView).priors.noise).toEqual(result.priors.noise);
  console.info(`RXTE M82 measured Cauchy posterior: samples=${result.posterior_samples.length}, median=${result.summaries[0].q50}, diagnostics=${result.diagnostics.status}`);
}, 60_000);
