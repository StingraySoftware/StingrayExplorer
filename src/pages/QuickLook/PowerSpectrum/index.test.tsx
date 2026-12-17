import { PULSAR_DRAFT_KEYS } from '@/api/pulsarDraft';
import { readWorkspaceField } from '@/api/workspaceSession';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { BackendContext } from '@/context/BackendContext';
import type { BackendState } from '@/hooks/useBackendStatus';

const {
  createPowerSpectrum, rebinSpectrum, listSpectra, chartProps,
  renormalizeSpectrum, subtractWhiteNoise, whiteNoiseLevel, significantPowers,
} = vi.hoisted(() => ({
  createPowerSpectrum: vi.fn(), rebinSpectrum: vi.fn(), listSpectra: vi.fn(), chartProps: vi.fn(),
  renormalizeSpectrum: vi.fn(), subtractWhiteNoise: vi.fn(), whiteNoiseLevel: vi.fn(),
  significantPowers: vi.fn(),
}));
vi.mock('@/api/dataApi', () => ({ dataApi: { listEventLists: async () => ({
  success: true, data: [{ name: 'obs1', n_events: 1000 }, { name: 'obs2', n_events: 2000 }],
}) } }));
vi.mock('@/api/spectrumApi', () => ({ spectrumApi: {
  createPowerSpectrum, rebinSpectrum, listSpectra, renormalizeSpectrum, subtractWhiteNoise, whiteNoiseLevel,
  significantPowers,
} }));
vi.mock('@/api/lightcurveApi', () => ({ lightcurveApi: { listLightcurves: async () => ({
  success: true, data: [{ name: 'nicer lc', n_bins: 100, dt: 1, time_range: [0, 100] }],
}) } }));
vi.mock('@/api/selectionApi', () => ({ selectionApi: { previewSelection: async () => ({
  success: false, message: 'preview unavailable in this test', error: null,
}) } }));
vi.mock('@/components/plots/PlotlyChart', () => ({ default: (props: unknown) => {
  chartProps(props); return <div data-testid="spectrum-chart" />;
} }));
import PowerSpectrumPage from './index';

const firstId = '11111111-1111-4111-8111-111111111111';
const secondId = '22222222-2222-4222-8222-222222222222';
const ready = (generation = 1): BackendState => ({
  generation, phase: 'ready', port: 54321, isReady: true, error: null,
});
const original = {
  name: 'saved_psd', result_id: firstId, backend_session_id: 'backend-1',
  freq: [1, 2], power: [5, 7], power_phase: null, n_freq: 2, norm: 'leahy', df: 1,
  inputs: [{ name: 'obs1', dataset_id: 'events-1' }], parameters: { dt: 0.0625, norm: 'leahy' },
};
let catalog: Array<{ name: string; result_id: string; type: string; n_freq: number }>;

function renderPage(backend = ready()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const page = (value: BackendState) => (
    <QueryClientProvider client={client}><MemoryRouter>
      <BackendContext.Provider value={value}><PowerSpectrumPage /></BackendContext.Provider>
    </MemoryRouter></QueryClientProvider>
  );
  const view = render(page(backend));
  return { ...view, client, setBackend: (value: BackendState) => view.rerender(page(value)) };
}

async function computeStored() {
  await userEvent.click(await screen.findByLabelText('Event list'));
  await userEvent.click(await screen.findByRole('option', { name: /obs1/ }));
  await userEvent.type(screen.getByLabelText('Store as (optional)'), 'saved_psd');
  await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
  await screen.findByTestId('spectrum-chart');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Rebin' })).toBeEnabled());
}

describe('PowerSpectrum result identity', () => {
  beforeEach(() => {
    catalog = [];
    chartProps.mockClear(); createPowerSpectrum.mockReset(); rebinSpectrum.mockReset(); listSpectra.mockReset();
    renormalizeSpectrum.mockReset(); subtractWhiteNoise.mockReset(); whiteNoiseLevel.mockReset();
    significantPowers.mockReset();
    createPowerSpectrum.mockImplementation(async () => {
      catalog = [{ name: original.name, result_id: firstId, type: 'Powerspectrum', n_freq: 2 }];
      return { success: true, data: original, message: 'computed', error: null };
    });
    listSpectra.mockImplementation(async () => ({ success: true, data: catalog, message: '', error: null }));
    rebinSpectrum.mockImplementation(async (params) => {
      const data = { ...original, name: params.output_name, result_id: secondId, freq: [1.5], power: [6], n_freq: 1, df: 2 };
      catalog = [...catalog, { name: data.name, result_id: secondId, type: 'Powerspectrum', n_freq: 1 }];
      return { success: true, data, message: 'rebinned', error: null };
    });
  });

  it('retains original inputs, normalization, and science warnings after a failed rerun', async () => {
    const recordedWarning = 'The effective time bin was adjusted to the instrument clock.';
    const responseWarning = 'The selected exposure contains a partial terminal bin.';
    createPowerSpectrum.mockImplementationOnce(async () => {
      catalog = [{ name: original.name, result_id: firstId, type: 'Powerspectrum', n_freq: 2 }];
      return {
        success: true, data: { ...original, warnings: [recordedWarning, recordedWarning] },
        warnings: [recordedWarning, responseWarning], message: 'computed', error: null,
      };
    });
    renderPage();
    await computeStored();
    expect(screen.getAllByText(recordedWarning)).toHaveLength(1);
    expect(screen.getAllByText(responseWarning)).toHaveLength(1);
    await userEvent.click(screen.getByLabelText('Normalization'));
    await userEvent.click(screen.getByRole('option', { name: 'frac' }));
    expect(screen.getByText('Inputs have changed since this result.')).toBeInTheDocument();
    expect(screen.getByText('norm: leahy')).toBeInTheDocument();
    const panel = screen.getByRole('region', { name: 'Result identity' });
    await userEvent.click(within(panel).getByRole('button', { name: 'Original calculation inputs' }));
    expect(within(panel).getByText('leahy')).toBeVisible();
    createPowerSpectrum.mockResolvedValueOnce({ success: false, data: null, message: 'Calculation rejected', error: null });
    await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
    expect(await screen.findByText(/The latest request failed/)).toBeInTheDocument();
    expect(within(panel).getByText('Result ID: ' + firstId)).toBeInTheDocument();
    expect(screen.getByText('norm: leahy')).toBeInTheDocument();
    expect(screen.getAllByText(recordedWarning)).toHaveLength(1);
    expect(screen.getAllByText(responseWarning)).toHaveLength(1);
  });

  it('stores each rebinned derivative and uses the displayed source identity', async () => {
    renderPage();
    await computeStored();
    await userEvent.clear(screen.getByLabelText('Store rebinned as'));
    await userEvent.type(screen.getByLabelText('Store rebinned as'), 'rebinned_psd');
    await userEvent.click(screen.getByRole('button', { name: 'Rebin' }));
    await waitFor(() => expect(rebinSpectrum).toHaveBeenCalledWith({
      name: 'saved_psd', expected_result_id: firstId, rebin_factor: 0.02, log: true, output_name: 'rebinned_psd',
    }));
    expect(await screen.findByText('Stored result: rebinned_psd')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Rebin' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: 'Rebin' }));
    await waitFor(() => expect(rebinSpectrum.mock.calls[1][0]).toMatchObject({ name: 'rebinned_psd', expected_result_id: secondId }));
  });

  it('stores a renormalised derivative and rebins it by its own identity', async () => {
    renormalizeSpectrum.mockImplementation(async (params) => {
      const data = { ...original, name: params.output_name, result_id: secondId, norm: params.norm, power: [0.01, 0.02] };
      catalog = [...catalog, { name: data.name, result_id: secondId, type: 'Powerspectrum', n_freq: 2 }];
      return { success: true, data, message: 'renormalised', error: null };
    });
    renderPage();
    await computeStored();
    await userEvent.click(screen.getByRole('button', { name: 'Renormalise' }));
    await waitFor(() => expect(renormalizeSpectrum).toHaveBeenCalledWith({
      name: 'saved_psd', expected_result_id: firstId, norm: 'frac', output_name: 'saved_psd_frac',
    }));
    expect(await screen.findByText('Stored result: saved_psd_frac')).toBeInTheDocument();
    expect(screen.getByText('norm: frac')).toBeInTheDocument();
    expect(screen.queryByText('Inputs have changed since this result.')).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Rebin' })).toBeEnabled());
    await userEvent.click(screen.getByText('×4'));
    expect(screen.getByLabelText('Linear rebin factor (× df)')).toHaveValue('4');
    await userEvent.click(screen.getByRole('button', { name: 'Rebin' }));
    await waitFor(() => expect(rebinSpectrum).toHaveBeenCalledWith(expect.objectContaining({
      name: 'saved_psd_frac', expected_result_id: secondId, rebin_factor: 4, log: false,
    })));
  });

  it('draws a noise-subtracted spectrum on a linear power axis', async () => {
    subtractWhiteNoise.mockImplementation(async (params) => {
      const data = {
        ...original, name: params.output_name, result_id: secondId, power: [-0.5, 1.5],
        white_noise_subtracted: true,
      };
      catalog = [...catalog, { name: data.name, result_id: secondId, type: 'Powerspectrum', n_freq: 2 }];
      return { success: true, data, message: 'subtracted', error: null };
    });
    renderPage();
    await computeStored();
    expect(chartProps.mock.lastCall?.[0]).toMatchObject({ layout: { yaxis: { type: 'log' } } });
    await userEvent.click(screen.getByRole('button', { name: 'Subtract white noise' }));
    expect(await screen.findByText('Stored result: saved_psd_nsub')).toBeInTheDocument();
    expect(screen.getByText(/power axis is linear/)).toBeInTheDocument();
    expect(screen.getByLabelText('log P')).toBeDisabled();
    expect(chartProps.mock.lastCall?.[0]).toMatchObject({ layout: { yaxis: { type: 'linear' } } });
    expect(screen.getByText(/already been subtracted/)).toBeInTheDocument();
  });

  it('overlays the white-noise level on the plot', async () => {
    whiteNoiseLevel.mockResolvedValue({ success: true, message: '', error: null, data: {
      name: 'saved_psd', result_id: firstId, norm: 'leahy', level: 2, mean_rate: 100, n_photons: 6400,
      white_noise_subtracted: false, assumption: 'Ideal Poisson noise.',
    } });
    renderPage();
    await computeStored();
    await userEvent.click(screen.getByRole('button', { name: 'Show white-noise level' }));
    await waitFor(() => expect(chartProps.mock.lastCall?.[0]).toMatchObject({
      data: [{ name: 'Power' }, { name: 'White-noise level', x: [1, 2], y: [2, 2] }],
    }));
  });

  it('marks significant powers and the detection level on the plot', async () => {
    significantPowers.mockResolvedValue({ success: true, message: '', error: null, data: {
      name: 'saved_psd', result_id: firstId, norm: 'leahy', converted_to_leahy: false,
      threshold: 0.01, trial_correction: true, n_trials: 2, p_value_scope: 'post-trial',
      n_bins: 2, m: 1, n_significant: 1,
      rows: [{ index: 1, frequency: 2, power: 7, leahy_power: 7, m: 1, p_value: 0.004,
        log_p_value: -5.5, sigma: 2.65 }],
      detection_level: 6.2, detection_level_in_norm: 6.2, assumption: 'White noise.',
      stingray_version: '2.3.2',
    } });
    renderPage();
    await computeStored();
    await userEvent.click(screen.getByRole('button', { name: 'Find significant powers' }));
    expect(significantPowers).toHaveBeenCalledWith(expect.objectContaining({
      name: 'saved_psd', expected_result_id: firstId,
    }));
    await waitFor(() => expect(chartProps.mock.lastCall?.[0]).toMatchObject({
      data: [
        { name: 'Power' },
        { name: 'Significant powers', x: [2], y: [7], mode: 'markers' },
        { name: 'Detection level (p = 0.01)', x: [1, 2], y: [6.2, 6.2] },
      ],
    }));
    await userEvent.click(screen.getByRole('button', { name: 'Search around 2 Hz' }));
    expect(readWorkspaceField(PULSAR_DRAFT_KEYS.search)).toMatchObject({
      selectedSource: JSON.stringify(['obs1', 'events-1']),
      frequency: '2', frequencyMin: '1.5', frequencyMax: '2.5', frequencyCount: '101',
    });
  });

  it('keeps the plot read-only after a same-port backend restart', async () => {
    const view = renderPage();
    await computeStored();
    view.setBackend({ generation: 2, phase: 'starting', port: null, isReady: false, error: null });
    expect(await screen.findByText(/previous backend session and is read-only/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Rebin' })).toBeDisabled();
    view.setBackend(ready(2));
    expect(screen.getByRole('button', { name: 'Rebin' })).toBeDisabled();
    expect(screen.getByTestId('spectrum-chart')).toBeInTheDocument();
    expect(rebinSpectrum).not.toHaveBeenCalled();
  });

  it.each([
    { label: 'per-bin widths', df: [0.5, 1.5] },
    { label: 'no scalar width', df: undefined },
  ])('renders a logarithmic rebin with $label without scalar formatting', async ({ df }) => {
    rebinSpectrum.mockImplementationOnce(async (params) => {
      const data = { ...original, name: params.output_name, result_id: secondId, df };
      catalog = [...catalog, { name: data.name, result_id: secondId, type: 'Powerspectrum', n_freq: 2 }];
      return { success: true, data, message: 'rebinned', error: null };
    });
    renderPage();
    await computeStored();
    await userEvent.click(screen.getByRole('button', { name: 'Rebin' }));
    expect(await screen.findByText('Variable frequency bin widths')).toBeInTheDocument();
    expect(screen.getByTestId('spectrum-chart')).toBeInTheDocument();
  });

  it('refuses follow-up operations after the stored name is reused for another result', async () => {
    const view = renderPage();
    await computeStored();
    catalog = [{ name: original.name, result_id: secondId, type: 'Powerspectrum', n_freq: 2 }];
    await act(async () => { await view.client.invalidateQueries({ queryKey: ['spectra'] }); });
    expect(await screen.findByText(/stored spectrum was deleted or replaced/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Rebin' })).toBeDisabled();
    expect(rebinSpectrum).not.toHaveBeenCalled();
  });
});

it('reopens the selected input, unsent edits and axes without relabelling the saved spectrum', async () => {
  const { publishBackendEpoch } = await import('@/api/backendEpoch');
  const { workspaceSession, restoreWorkspaceSession } = await import('@/api/workspaceSession');
  const { savedAnalyses, restoreAnalyses } = await import('@/api/projectResults');
  publishBackendEpoch(1, true);
  catalog = [];
  const recordedWarning = 'The stored spectrum excludes bins outside the good-time intervals.';
  const responseWarning = 'The requested time resolution was rounded.';
  createPowerSpectrum.mockResolvedValue({
    success: true, data: { ...original, warnings: [recordedWarning] },
    warnings: [recordedWarning, responseWarning], message: '', error: null,
  });
  listSpectra.mockImplementation(async () => ({ success: true, data: [{ name: original.name, result_id: firstId }], message: '', error: null }));
  const view = renderPage();
  await computeStored();
  const dt = screen.getByLabelText(/Time bin/);
  await userEvent.clear(dt);
  await userEvent.type(dt, '0.125');
  await userEvent.click(screen.getByLabelText('log f'));
  const rebinName = screen.getByLabelText('Store rebinned as');
  await userEvent.clear(rebinName);
  await userEvent.type(rebinName, 'unsent_derived');
  const workspace = workspaceSession(), renderer = savedAnalyses();
  view.unmount();
  restoreWorkspaceSession();
  restoreAnalyses(renderer);
  restoreWorkspaceSession(workspace);
  renderPage();
  expect(await screen.findByTestId('spectrum-chart')).toBeInTheDocument();
  expect(screen.getByLabelText(/Time bin/)).toHaveValue('0.125');
  expect(screen.getByLabelText('log f')).not.toBeChecked();
  expect(screen.getByLabelText('Store rebinned as')).toHaveValue('unsent_derived');
  expect(screen.getByText('norm: leahy')).toBeInTheDocument();
  expect(screen.getByText('Inputs have changed since this result.')).toBeInTheDocument();
  expect(screen.getAllByText(recordedWarning)).toHaveLength(1);
  expect(screen.getAllByText(responseWarning)).toHaveLength(1);
  restoreAnalyses({});
  publishBackendEpoch(null, true);
});

it('sends the chosen energy band with the power spectrum request', async () => {
  createPowerSpectrum.mockResolvedValue({ success: true, data: original, message: 'computed', error: null });
  listSpectra.mockResolvedValue({ success: true, data: [] });
  renderPage();
  await userEvent.click(await screen.findByLabelText('Event list'));
  await userEvent.click(await screen.findByRole('option', { name: /obs1/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Energy' }));
  await userEvent.type(screen.getByLabelText('From (keV)'), '2');
  const compute = screen.getByRole('button', { name: 'Compute' });
  expect(compute).toBeDisabled();
  await userEvent.type(screen.getByLabelText('To (keV)'), '10');
  await userEvent.click(compute);
  await waitFor(() => expect(createPowerSpectrum).toHaveBeenCalledWith(
    expect.objectContaining({ event_list_name: 'obs1', selection: { energy_range: [2, 10] } })
  ));
});

it('computes from a stored light curve using its own bins', async () => {
  createPowerSpectrum.mockResolvedValue({ success: true, data: original, message: 'computed', error: null });
  listSpectra.mockResolvedValue({ success: true, data: [] });
  renderPage();
  await userEvent.click(screen.getByRole('button', { name: 'Light curve' }));
  expect(screen.queryByLabelText('Time bin dt (s)')).not.toBeInTheDocument();
  await userEvent.click(await screen.findByLabelText('Light curve'));
  await userEvent.click(await screen.findByRole('option', { name: /nicer lc/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
  await waitFor(() => expect(createPowerSpectrum).toHaveBeenCalledWith(
    { lightcurve_name: 'nicer lc', norm: 'leahy', output_name: undefined }
  ));
});

it('opens with a light curve sent from another page', async () => {
  const { setWorkspaceFields } = await import('@/api/workspaceSession');
  const { lightcurveToSpectra } = await import('@/utils/sendTo');
  setWorkspaceFields(lightcurveToSpectra('nicer lc')[0].fields);
  renderPage();
  const picker = await screen.findByRole('combobox', { name: 'Light curve' });
  await waitFor(() => expect(picker).toHaveTextContent(/nicer lc/));
  expect(screen.queryByLabelText('Time bin dt (s)')).not.toBeInTheDocument();
});
