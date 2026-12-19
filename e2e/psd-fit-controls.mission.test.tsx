import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { modelingApi, type PSDFitRequest, type PSDSource } from '@/api/modelingApi';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { BackendStatusProvider } from '@/context/BackendContext';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import PSDModelingWorkbench from '@/components/modeling/PSDModelingWorkbench';
import { modelingBackend } from './modelingBackend';

const workspaceKey = 'Modeling/PSD Fitting';
const backend = modelingBackend('tests.serve_modeling_forms');
const clients: QueryClient[] = [];
let source: PSDSource;
let catalog: PSDSource[];
let baseline: number;

async function submitted() {
  const requests = JSON.parse(await backend.command('submissions')) as { fit: PSDFitRequest[] };
  return requests.fit.slice(baseline);
}
beforeAll(async () => {
  await backend.start();
  const response = await modelingApi.listSpectra();
  catalog = response.data ?? [];
  const measured = catalog.find(item => item.name === 'original-averaged-psd');
  if (!measured?.result_id || !measured.eligible) throw new Error(response.message);
  source = measured;
  expect(source.n_bins).toBe(127);
  expect(source.averages).toBe(24);
});
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

function renderWorkbench() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <BackendStatusProvider source={backend.source}>
        <MemoryRouter><PSDModelingWorkbench /></MemoryRouter>
      </BackendStatusProvider>
    </QueryClientProvider>,
  );
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function sourceSelect() {
  const select = await screen.findByRole('combobox', { name: 'Stored power spectrum' });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  return select;
}

async function chooseSource() {
  await userEvent.click(await sourceSelect());
  await userEvent.click(await screen.findByRole('option', { name: /original-averaged-psd/ }));
  await waitFor(() => expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeEnabled());
}

async function chooseModel(label: string) {
  await userEvent.click(screen.getByRole('combobox', { name: 'Model preset' }));
  await userEvent.click(await screen.findByRole('option', { name: label }));
}

function setParameter(label: string, value: string, lower: string, upper: string) {
  change(`${label} starting value`, value);
  change(`${label} lower bound`, lower);
  change(`${label} upper bound`, upper);
}

describe('PSD fitting controls and submitted scientific configuration', () => {
  beforeEach(async () => {
    baseline = (JSON.parse(await backend.command('submissions')).fit as PSDFitRequest[]).length;
  });

  afterEach(() => {
    cleanup();
    for (const client of clients.splice(0)) client.clear();
  });

  it('explains ineligible spectra, disables their options, and prevents fitting without an eligible source', async () => {
    const fractional = catalog.find(item => item.name === 'fractional-rebin');
    const cross = catalog.find(item => item.name === 'complex-spectrum');
    if (!fractional?.reason || !cross?.reason) throw new Error('Missing actual unsupported spectrum records');
    expect(fractional.eligible).toBe(false);
    expect(cross.eligible).toBe(false);
    renderWorkbench();
    expect(await screen.findByText(`${fractional.name}: ${fractional.reason}`)).toBeInTheDocument();
    expect(screen.getByText(`${cross.name}: ${cross.reason}`)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('combobox', { name: 'Stored power spectrum' }));
    expect(screen.getByRole('option', { name: /fractional-rebin/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('option', { name: /complex-spectrum/ })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    change('Minimum frequency (Hz)', '1');
    change('Maximum frequency (Hz)', '4');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeDisabled();
    expect(await submitted()).toHaveLength(0);
  });

  it('offers all three presets with their own controls, explicit conventions, and retained parameter drafts', async () => {
    renderWorkbench();
    await chooseSource();
    expect(screen.getByRole('combobox', { name: 'Model preset' })).toHaveTextContent('Constant noise');
    expect(screen.getByLabelText('Noise level starting value')).toBeInTheDocument();
    expect(screen.queryByLabelText('Continuum amplitude starting value')).not.toBeInTheDocument();
    await chooseModel('Power law + constant');
    change('Continuum amplitude starting value', '3.25');
    expect(screen.getByLabelText('Continuum index starting value')).toBeInTheDocument();
    expect(screen.queryByLabelText('Lorentzian peak height starting value')).not.toBeInTheDocument();
    await chooseModel('Power law + Lorentzian + constant');
    expect(screen.getByLabelText('Lorentzian peak height starting value')).toBeInTheDocument();
    expect(screen.getByLabelText('Lorentzian centroid (Hz) starting value')).toBeInTheDocument();
    expect(screen.getByLabelText('Lorentzian FWHM (Hz) starting value')).toBeInTheDocument();
    expect(screen.getByText(/Power-law amplitude is defined at a fixed 1 Hz reference/)).toHaveTextContent('Lorentzian amplitude is peak height; width is FWHM.');
    expect(screen.getByText(/A fitted component does not establish QPO significance/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Reference frequency/i)).not.toBeInTheDocument();
    await chooseModel('Constant noise');
    expect(screen.queryByLabelText('Continuum amplitude starting value')).not.toBeInTheDocument();
    await chooseModel('Power law + constant');
    expect(screen.getByLabelText('Continuum amplitude starting value')).toHaveValue('3.25');
  });

  it('submits the complex preset with exact starts, bounds, fixed flags, band, optimizer settings and immutable parent', async () => {
    renderWorkbench();
    await chooseSource();
    await chooseModel('Power law + Lorentzian + constant');
    setParameter('Noise level', '2.5', '0.1', '7');
    setParameter('Continuum amplitude', '0', '0', '0');
    await userEvent.click(screen.getByRole('checkbox', { name: 'Fix Continuum amplitude' }));
    setParameter('Continuum index', '2.25', '-1', '4');
    setParameter('Lorentzian peak height', '15', '0', '40');
    setParameter('Lorentzian centroid (Hz)', '5', '3', '8');
    await userEvent.click(screen.getByRole('checkbox', { name: 'Fix Lorentzian centroid (Hz)' }));
    setParameter('Lorentzian FWHM (Hz)', '0.8', '0.05', '2');
    change('Minimum frequency (Hz)', '0.5');
    change('Maximum frequency (Hz)', '12.5');
    change('Optimizer starts', '5');
    change('Maximum iterations', '2500');
    change('Store fit as', '  fitted-source  ');
    await userEvent.click(screen.getByRole('button', { name: /^Fit PSD$/ }));
    await waitFor(async () => expect(await submitted()).toHaveLength(1), { timeout: 20_000 });
    expect((await submitted())[0]).toEqual({
      name: 'original-averaged-psd', expected_result_id: source.result_id,
      output_name: 'fitted-source', model: 'power_law_lorentzian_constant', background: true,
      min_freq: 0.5, max_freq: 12.5, max_iterations: 2500, starts: 5,
      parameters: {
        noise: { value: 2.5, lower: 0.1, upper: 7, fixed: false },
        continuum_amplitude: { value: 0, lower: 0, upper: 0, fixed: true },
        continuum_index: { value: 2.25, lower: -1, upper: 4, fixed: false },
        lorentzian_amplitude: { value: 15, lower: 0, upper: 40, fixed: false },
        lorentzian_frequency: { value: 5, lower: 3, upper: 8, fixed: true },
        lorentzian_fwhm: { value: 0.8, lower: 0.05, upper: 2, fixed: false },
      },
    });
    expect(screen.getByText(/fixed 1 Hz reference/)).toBeInTheDocument();
    await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false), { timeout: 60_000 });
  }, 90_000);

  it('rejects empty, nonfinite and inconsistent parameter values while allowing equal bounds only for fixed parameters', async () => {
    renderWorkbench();
    await chooseSource();
    const fit = screen.getByRole('button', { name: /^Fit PSD$/ });
    const invalidInputs = [
      ['Noise level starting value', ''], ['Noise level starting value', 'NaN'],
      ['Noise level starting value', 'Infinity'], ['Noise level starting value', '-1'],
      ['Noise level starting value', '11'], ['Noise level lower bound', 'NaN'],
      ['Noise level upper bound', 'Infinity'], ['Noise level lower bound', '3'],
      ['Noise level upper bound', '1'], ['Noise level lower bound', '0'],
    ];
    for (const [label, value] of invalidInputs) {
      setParameter('Noise level', '2', '0.1', '10');
      expect(fit).toBeEnabled();
      change(label, value);
      expect(fit).toBeDisabled();
      fireEvent.click(fit);
      expect(await submitted()).toHaveLength(0);
    }
    setParameter('Noise level', '2', '2', '2');
    expect(fit).toBeDisabled();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Fix Noise level' }));
    expect(fit).toBeEnabled();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Fix Noise level' }));
    expect(fit).toBeDisabled();
  });

  it('requires a positive increasing band, finite integer optimizer settings and an output name', async () => {
    renderWorkbench();
    await chooseSource();
    const fit = screen.getByRole('button', { name: /^Fit PSD$/ });
    const invalidInputs = [
      ['Minimum frequency (Hz)', ''], ['Minimum frequency (Hz)', '0'],
      ['Minimum frequency (Hz)', 'NaN'], ['Minimum frequency (Hz)', '4'],
      ['Maximum frequency (Hz)', 'Infinity'], ['Maximum frequency (Hz)', '0.5'],
      ['Optimizer starts', ''], ['Optimizer starts', '0'], ['Optimizer starts', '6'],
      ['Optimizer starts', '2.5'], ['Maximum iterations', '19'],
      ['Maximum iterations', '3001'], ['Maximum iterations', '20.5'], ['Store fit as', '   '],
    ];
    for (const [label, value] of invalidInputs) {
      change('Minimum frequency (Hz)', '1');
      change('Maximum frequency (Hz)', '4');
      change('Optimizer starts', '3');
      change('Maximum iterations', '1000');
      change('Store fit as', 'valid-fit');
      expect(fit).toBeEnabled();
      change(label, value);
      expect(fit).toBeDisabled();
      fireEvent.click(fit);
      expect(await submitted()).toHaveLength(0);
    }
  });

  it('renders malformed restored parameters safely and preserves an unknown preset until explicitly corrected', async () => {
    const malformed = { noise: { value: 7, lower: null, upper: '10', fixed: false } };
    renderWorkbench();
    await sourceSelect();
    act(() => restoreWorkspaceSession({ version: 1, fields: {
      [`${workspaceKey}:selected`]: JSON.stringify([source.name, source.result_id, source.backend_session_id]),
      [`${workspaceKey}:model`]: 'unknown', [`${workspaceKey}:parameters`]: malformed,
      [`${workspaceKey}:minFreq`]: '1', [`${workspaceKey}:maxFreq`]: '4',
    } }));
    await screen.findByText(/127 bins; 24 averaged powers per bin/);
    expect(screen.getByLabelText('Noise level starting value')).toHaveValue('');
    expect(screen.getByLabelText('Noise level lower bound')).toHaveValue('');
    expect(screen.getByLabelText('Noise level upper bound')).toHaveValue('10');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeDisabled();
    expect(workspaceSession().fields[`${workspaceKey}:parameters`]).toEqual(malformed);
    expect(workspaceSession().fields[`${workspaceKey}:model`]).toBe('unknown');
    change('Noise level starting value', '7');
    change('Noise level lower bound', '1');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeDisabled();
    await chooseModel('Constant noise');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeEnabled();
    expect(await submitted()).toHaveLength(0);
  });

  it('leaves missing restored parameter fields blank and prevents a fit until the draft is repaired', async () => {
    renderWorkbench();
    await sourceSelect();
    act(() => restoreWorkspaceSession({ version: 1, fields: {
      [`${workspaceKey}:selected`]: JSON.stringify([source.name, source.result_id, source.backend_session_id]),
      [`${workspaceKey}:model`]: 'constant', [`${workspaceKey}:parameters`]: {},
      [`${workspaceKey}:minFreq`]: '1', [`${workspaceKey}:maxFreq`]: '4',
    } }));
    await screen.findByText(/127 bins; 24 averaged powers per bin/);
    expect(screen.getByLabelText('Noise level starting value')).toHaveValue('');
    expect(screen.getByLabelText('Noise level lower bound')).toHaveValue('');
    expect(screen.getByLabelText('Noise level upper bound')).toHaveValue('');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeDisabled();
    expect(workspaceSession().fields[`${workspaceKey}:parameters`]).toEqual({});
    setParameter('Noise level', '2', '0.1', '10');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeEnabled();
    expect(await submitted()).toHaveLength(0);
  });
});
