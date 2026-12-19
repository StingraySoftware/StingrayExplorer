import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { posteriorApi, type PosteriorFitSource, type PSDSamplingRequest } from '@/api/posteriorApi';
import { PSD_POSTERIOR_WORKSPACE_KEY } from '@/api/posteriorSession';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { BackendStatusProvider } from '@/context/BackendContext';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import PSDMCMCWorkbench from '@/components/modeling/PSDMCMCWorkbench';
import { modelingBackend } from './modelingBackend';

type BoundSource = PosteriorFitSource & { parent: NonNullable<PosteriorFitSource['parent']> };
const backend = modelingBackend('tests.serve_modeling_forms');
const clients: QueryClient[] = [];
let sourceA: BoundSource;
let complexSource: BoundSource;
let wideSource: BoundSource;
let catalog: PosteriorFitSource[];
let baseline: number;

async function submitted() {
  const requests = JSON.parse(await backend.command('submissions')) as { sample: PSDSamplingRequest[] };
  return requests.sample.slice(baseline);
}
beforeAll(async () => {
  await backend.start();
  const response = await posteriorApi.listFits();
  catalog = response.data ?? [];
  const get = (name: string): BoundSource => {
    const source = catalog.find(item => item.name === name);
    if (!source?.parent || !source.eligible) throw new Error(JSON.stringify(source));
    return source as BoundSource;
  };
  sourceA = get('stored-fit-a');
  complexSource = get('complex-stored-fit');
  wideSource = get('wide-fit');
  expect(wideSource.n_bins).toBe(20_000);
});
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

function renderWorkbench() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><PSDMCMCWorkbench /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function fitSelect() {
  const select = await screen.findByRole('combobox', { name: 'Stored fit' });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  return select;
}

async function chooseFit(name = sourceA.name) {
  await userEvent.click(await fitSelect());
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(name) }));
}

async function initializePriors() {
  await userEvent.click(screen.getByRole('button', { name: 'Use fit bounds as uniform priors' }));
  await waitFor(() => expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeEnabled());
}

async function choosePrior(parameter: string, label: string) {
  await userEvent.click(screen.getByRole('combobox', { name: `${parameter} prior` }));
  await userEvent.click(await screen.findByRole('option', { name: label }));
}

function setPrior(parameter: string, lower: string, upper: string) {
  change(`${parameter} lower prior bound`, lower);
  change(`${parameter} upper prior bound`, upper);
}

describe('PSD MCMC prior and sampler controls', () => {
  beforeEach(async () => {
    baseline = (JSON.parse(await backend.command('submissions')).sample as PSDSamplingRequest[]).length;
  });
  afterEach(() => {
    cleanup();
    for (const client of clients.splice(0)) client.clear();
  });

  it('explains ineligible fits and cannot submit without an eligible immutable fit', async () => {
    const fixed = catalog.find(item => item.name === 'all-fixed-fit');
    const removed = catalog.find(item => item.name === 'legacy-fit');
    if (!fixed?.reason || !removed?.reason) throw new Error('Missing actual ineligible fits');
    expect(fixed.eligible).toBe(false);
    expect(removed.eligible).toBe(false);
    renderWorkbench();
    expect(await screen.findByText(`${fixed.name}: ${fixed.reason}`)).toBeInTheDocument();
    expect(screen.getByText(`${removed.name}: ${removed.reason}`)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('combobox', { name: 'Stored fit' }));
    expect(screen.getByRole('option', { name: /all-fixed-fit/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('option', { name: /legacy-fit/ })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeDisabled();
    expect(await submitted()).toHaveLength(0);
  });

  it('requires an explicit prior choice instead of silently treating optimizer bounds as priors', async () => {
    renderWorkbench();
    await chooseFit();
    expect(screen.getByLabelText('Noise level lower prior bound')).toHaveValue('');
    expect(screen.getByLabelText('Noise level upper prior bound')).toHaveValue('');
    expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeDisabled();
    expect(sourceA.warnings.some(warning => warning.includes('resolution'))).toBe(true);
    expect(screen.getByText(`Parent fit: ${sourceA.warnings.find(warning => warning.includes('resolution'))!}`)).toBeInTheDocument();
    await initializePriors();
    expect(screen.getByLabelText('Noise level lower prior bound')).toHaveValue('0.01');
    expect(screen.getByLabelText('Noise level upper prior bound')).toHaveValue('10');
    expect(await submitted()).toHaveLength(0);
  });

  it('submits exact explicit priors and sampler settings while keeping fixed parameters in the stored fit', async () => {
    renderWorkbench();
    await chooseFit(complexSource.name);
    await initializePriors();
    change('Walkers', '4');
    expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeDisabled();
    change('Walkers', '8');
    expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeEnabled();
    expect(screen.queryByLabelText('Continuum amplitude lower prior bound')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Lorentzian centroid (Hz) lower prior bound')).not.toBeInTheDocument();
    await choosePrior('Noise level', 'Log-uniform');
    setPrior('Noise level', '0.5', '7');
    setPrior('Continuum index', '-1', '3');
    await choosePrior('Lorentzian peak height', 'Log-uniform');
    setPrior('Lorentzian peak height', '0.001', '40');
    setPrior('Lorentzian FWHM (Hz)', '0.01', '3');
    change('Walkers', '16');
    change('Warmup steps', '50');
    change('Retained steps', '100');
    change('Random seed', '43');
    change('Predictive draws', '64');
    change('Store posterior as', '  sampled-complex-fit  ');
    await userEvent.click(screen.getByRole('button', { name: /^Sample posterior$/ }));
    await waitFor(async () => expect(await submitted()).toHaveLength(1), { timeout: 20_000 });
    expect((await submitted())[0]).toEqual({
      fit_name: complexSource.name, expected_fit_id: complexSource.result_id, output_name: 'sampled-complex-fit',
      priors: {
        noise: { kind: 'log_uniform', lower: 0.5, upper: 7 },
        continuum_index: { kind: 'uniform', lower: -1, upper: 3 },
        lorentzian_amplitude: { kind: 'log_uniform', lower: 0.001, upper: 40 },
        lorentzian_fwhm: { kind: 'uniform', lower: 0.01, upper: 3 },
      },
      walkers: 16, warmup_steps: 50, sample_steps: 100, seed: 43, predictive_draws: 64, background: true,
    });
    await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false), { timeout: 60_000 });
  }, 90_000);

  it('rejects malformed or improper priors and starts outside the selected prior support', async () => {
    renderWorkbench();
    await chooseFit();
    await initializePriors();
    const sample = screen.getByRole('button', { name: /^Sample posterior$/ });
    for (const [lower, upper] of [['', '10'], ['NaN', '10'], ['0.01', 'Infinity'], ['2', '2'], ['3', '2'], ['0', '10'], ['3', '10'], ['0.01', '1']]) {
      setPrior('Noise level', '0.01', '10');
      expect(sample).toBeEnabled();
      setPrior('Noise level', lower, upper);
      expect(sample).toBeDisabled();
      fireEvent.click(sample);
      expect(await submitted()).toHaveLength(0);
    }
    await userEvent.click(screen.getByRole('button', { name: 'Refresh fits' }));
    await chooseFit(complexSource.name);
    await initializePriors();
    await choosePrior('Continuum index', 'Log-uniform');
    setPrior('Continuum index', '-1', '3');
    expect(sample).toBeDisabled();
    setPrior('Continuum index', '0.1', '3');
    expect(sample).toBeEnabled();
  });

  it('rejects nonfinite, fractional or out-of-range sampler settings without issuing a job', async () => {
    renderWorkbench();
    await chooseFit();
    await initializePriors();
    const sample = screen.getByRole('button', { name: /^Sample posterior$/ });
    const invalid = [
      ['Walkers', ''], ['Walkers', '3'], ['Walkers', '5'], ['Walkers', '129'], ['Walkers', '8.5'],
      ['Warmup steps', '19'], ['Warmup steps', '10001'], ['Warmup steps', 'NaN'],
      ['Retained steps', '19'], ['Retained steps', '20001'], ['Retained steps', '100.5'],
      ['Random seed', '-1'], ['Random seed', '4294967296'], ['Random seed', '1.5'],
      ['Predictive draws', '31'], ['Predictive draws', '513'], ['Predictive draws', 'Infinity'],
      ['Store posterior as', '   '], ['Store posterior as', '/tmp/not-a-result-name'],
      ['Store posterior as', 'x'.repeat(65)],
    ];
    for (const [label, value] of invalid) {
      change('Walkers', '8'); change('Warmup steps', '20'); change('Retained steps', '100');
      change('Random seed', '42'); change('Predictive draws', '64'); change('Store posterior as', 'valid-posterior');
      expect(sample).toBeEnabled();
      change(label, value);
      expect(sample).toBeDisabled();
      fireEvent.click(sample);
      expect(await submitted()).toHaveLength(0);
    }
  });

  it('checks actual draw and likelihood-work budgets without changing the stored fitted bin set', async () => {
    renderWorkbench();
    await chooseFit(wideSource.name);
    await userEvent.click(screen.getByRole('button', { name: 'Use fit bounds as uniform priors' }));
    const sample = screen.getByRole('button', { name: /^Sample posterior$/ });
    expect(sample).toBeDisabled();
    change('Walkers', '8'); change('Warmup steps', '20'); change('Retained steps', '100');
    expect(sample).toBeEnabled();
    change('Walkers', '128'); change('Retained steps', '1600');
    expect(sample).toBeDisabled();
    change('Walkers', '8'); change('Retained steps', '100');
    expect(sample).toBeEnabled();
    await userEvent.click(sample);
    await waitFor(async () => expect(await submitted()).toHaveLength(1), { timeout: 20_000 });
    expect((await submitted())[0].fit_name).toBe(wideSource.name);
    expect((await submitted())[0].expected_fit_id).toBe(wideSource.result_id);
    expect((await submitted())[0]).not.toHaveProperty('frequency_indices');
    expect((await submitted())[0]).not.toHaveProperty('rebin');
    await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false), { timeout: 60_000 });
  }, 90_000);

  it('preserves malformed restored prior fields and requires their explicit repair before sampling', async () => {
    const malformed = { noise: { kind: 'unknown', lower: 0.5, upper: '10' } };
    renderWorkbench();
    await fitSelect();
    act(() => restoreWorkspaceSession({ version: 1, fields: {
      [`${PSD_POSTERIOR_WORKSPACE_KEY}:selected`]: JSON.stringify([sourceA.name, sourceA.result_id, sourceA.backend_session_id, sourceA.parent.result_id, sourceA.parent.backend_session_id]),
      [`${PSD_POSTERIOR_WORKSPACE_KEY}:priors`]: malformed,
    } }));
    await waitFor(() => expect(screen.getByLabelText('Noise level lower prior bound')).toBeInTheDocument());
    expect(screen.getByLabelText('Noise level lower prior bound')).toHaveValue('');
    expect(screen.getByLabelText('Noise level upper prior bound')).toHaveValue('10');
    expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeDisabled();
    expect(workspaceSession().fields[`${PSD_POSTERIOR_WORKSPACE_KEY}:priors`]).toEqual(malformed);
    await initializePriors();
    expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeEnabled();
  });
});
