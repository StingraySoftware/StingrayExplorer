import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import type { ApiResponse } from '@/api/client';
import type { PSDFitRequest, PSDSource } from '@/api/modelingApi';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import PSDModelingWorkbench from './PSDModelingWorkbench';

const workspaceKey = 'Modeling/PSD Fitting';
const source: PSDSource = {
  name: 'original-averaged-psd', result_id: '11111111-1111-4111-8111-111111111111',
  backend_session_id: 'scientific-parent-session', kind: 'averaged_power_spectrum', norm: 'leahy',
  n_bins: 128, frequency_range: [0.25, 32], averages: 8, eligible: true, reason: null, warnings: [],
};
const clients: QueryClient[] = [];
let catalog: PSDSource[];
let submitted: PSDFitRequest[];

function response<T>(data: T): ApiResponse<T> {
  return { success: true, data, message: 'Done', error: null, warnings: [] };
}

function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } });
}

function renderWorkbench() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}>
        <MemoryRouter><PSDModelingWorkbench /></MemoryRouter>
      </BackendContext.Provider>
    </QueryClientProvider>,
  );
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function chooseSource() {
  await userEvent.click(await screen.findByRole('combobox', { name: 'Stored power spectrum' }));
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
  beforeEach(() => {
    publishBackendEpoch(1, true);
    catalog = [source];
    submitted = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === '/api/modeling/spectra') return jsonResponse(response(catalog));
      if (path === '/api/modeling/fit') {
        submitted.push(JSON.parse(String(options?.body)) as PSDFitRequest);
        // The request controls are under test. Stop at the HTTP submission
        // boundary without inventing a fitted scientific result.
        return jsonResponse({ success: false, data: null, message: 'Controlled submission received', error: null, warnings: [] });
      }
      throw new Error(`Unexpected request: ${path}`);
    }));
  });

  afterEach(() => {
    cleanup();
    for (const client of clients.splice(0)) client.clear();
    vi.unstubAllGlobals();
    publishBackendEpoch(null, true);
  });

  it('explains ineligible spectra, disables their options, and prevents fitting without an eligible source', async () => {
    catalog = [
      { ...source, name: 'rebinned-psd', kind: 'rebinned_power_spectrum', eligible: false,
        reason: 'Rebinned powers do not have the supported independent Gamma likelihood.' },
      { ...source, name: 'complex-spectrum', result_id: null, kind: 'cross_spectrum', eligible: false,
        reason: 'Cross spectra are not supported by this PSD likelihood.' },
    ];
    renderWorkbench();
    expect(await screen.findByText('rebinned-psd: Rebinned powers do not have the supported independent Gamma likelihood.')).toBeInTheDocument();
    expect(screen.getByText('complex-spectrum: Cross spectra are not supported by this PSD likelihood.')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('combobox', { name: 'Stored power spectrum' }));
    expect(screen.getByRole('option', { name: /rebinned-psd/ })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('option', { name: /complex-spectrum/ })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    change('Minimum frequency (Hz)', '1');
    change('Maximum frequency (Hz)', '4');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeDisabled();
    expect(submitted).toHaveLength(0);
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
    await waitFor(() => expect(submitted).toHaveLength(1));
    expect(submitted[0]).toEqual({
      name: 'original-averaged-psd', expected_result_id: '11111111-1111-4111-8111-111111111111',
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
    await screen.findByText('Controlled submission received');
  });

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
      expect(submitted).toHaveLength(0);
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
      expect(submitted).toHaveLength(0);
    }
  });

  it('renders malformed restored parameters safely and preserves an unknown preset until explicitly corrected', async () => {
    const malformed = { noise: { value: 7, lower: null, upper: '10', fixed: false } };
    restoreWorkspaceSession({ version: 1, fields: {
      [`${workspaceKey}:selected`]: JSON.stringify([source.name, source.result_id, source.backend_session_id]),
      [`${workspaceKey}:model`]: 'unknown', [`${workspaceKey}:parameters`]: malformed,
      [`${workspaceKey}:minFreq`]: '1', [`${workspaceKey}:maxFreq`]: '4',
    } });
    renderWorkbench();
    await screen.findByText(/128 bins; 8 averaged powers per bin/);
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
    expect(submitted).toHaveLength(0);
  });

  it('leaves missing restored parameter fields blank and prevents a fit until the draft is repaired', async () => {
    restoreWorkspaceSession({ version: 1, fields: {
      [`${workspaceKey}:selected`]: JSON.stringify([source.name, source.result_id, source.backend_session_id]),
      [`${workspaceKey}:model`]: 'constant', [`${workspaceKey}:parameters`]: {},
      [`${workspaceKey}:minFreq`]: '1', [`${workspaceKey}:maxFreq`]: '4',
    } });
    renderWorkbench();
    await screen.findByText(/128 bins; 8 averaged powers per bin/);
    expect(screen.getByLabelText('Noise level starting value')).toHaveValue('');
    expect(screen.getByLabelText('Noise level lower bound')).toHaveValue('');
    expect(screen.getByLabelText('Noise level upper bound')).toHaveValue('');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeDisabled();
    expect(workspaceSession().fields[`${workspaceKey}:parameters`]).toEqual({});
    setParameter('Noise level', '2', '0.1', '10');
    expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeEnabled();
    expect(submitted).toHaveLength(0);
  });
});
