import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BackendContext } from '@/context/BackendContext';
import type { BackendState } from '@/hooks/useBackendStatus';
import { restoreAnalyses } from '@/api/projectResults';

const {
  createAveragedPowerSpectrum, listSpectra, chartProps, bandRms, subtractWhiteNoise,
  modulationUpperLimit,
} = vi.hoisted(() => ({
  createAveragedPowerSpectrum: vi.fn(), listSpectra: vi.fn(), chartProps: vi.fn(),
  bandRms: vi.fn(), subtractWhiteNoise: vi.fn(), modulationUpperLimit: vi.fn(),
}));
vi.mock('@/api/dataApi', () => ({ dataApi: { listEventLists: async () => ({
  success: true, data: [{ name: 'obs1', n_events: 1000 }],
}) } }));
vi.mock('@/api/spectrumApi', () => ({ spectrumApi: {
  createAveragedPowerSpectrum, listSpectra, bandRms, subtractWhiteNoise, modulationUpperLimit,
} }));
vi.mock('@/api/lightcurveApi', () => ({ lightcurveApi: { listLightcurves: async () => ({
  success: true, data: [],
}) } }));
vi.mock('@/api/selectionApi', () => ({ selectionApi: { previewSelection: async () => ({
  success: false, message: 'preview unavailable in this test', error: null,
}) } }));
vi.mock('@/components/plots/PlotlyChart', () => ({ default: (props: unknown) => {
  chartProps(props); return <div data-testid="spectrum-chart" />;
} }));
import AvgPowerSpectrumPage from './index';

const firstId = '11111111-1111-4111-8111-111111111111';
const secondId = '22222222-2222-4222-8222-222222222222';
const ready: BackendState = { generation: 1, phase: 'ready', port: 54321, isReady: true, error: null };
const original = {
  name: 'saved_aps', result_id: firstId, backend_session_id: 'backend-1',
  freq: [1, 2, 3], power: [0.02, 0.01, 0.01], power_phase: null, n_freq: 3, norm: 'frac', df: 1,
  n_segments: 8, inputs: [{ name: 'obs1', dataset_id: 'events-1' }],
  parameters: { dt: 0.0625, segment_size: 16, norm: 'frac' },
};
let catalog: Array<{ name: string; result_id: string; type: string; n_freq: number }>;

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}><MemoryRouter>
      <BackendContext.Provider value={ready}><AvgPowerSpectrumPage /></BackendContext.Provider>
    </MemoryRouter></QueryClientProvider>
  );
}

async function computeStored() {
  await userEvent.click(await screen.findByLabelText('Event list'));
  await userEvent.click(await screen.findByRole('option', { name: /obs1/ }));
  await userEvent.type(screen.getByLabelText('Store as (optional)'), 'saved_aps');
  await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
  await screen.findByTestId('spectrum-chart');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Rebin' })).toBeEnabled());
}

describe('Averaged power spectrum toolkit', () => {
  afterEach(() => restoreAnalyses({}));

  beforeEach(() => {
    restoreAnalyses({});
    catalog = [];
    chartProps.mockClear(); createAveragedPowerSpectrum.mockReset(); listSpectra.mockReset();
    bandRms.mockReset(); subtractWhiteNoise.mockReset(); modulationUpperLimit.mockReset();
    createAveragedPowerSpectrum.mockImplementation(async () => {
      catalog = [{ name: original.name, result_id: firstId, type: 'AveragedPowerspectrum', n_freq: 3 }];
      return { success: true, data: original, message: 'computed', error: null };
    });
    listSpectra.mockImplementation(async () => ({ success: true, data: catalog, message: '', error: null }));
  });

  it('shows recorded and response warnings once beside the averaged spectrum', async () => {
    const adjustedSegment = 'The segment size was rounded to complete time bins.';
    const shortExposure = 'A shorter good-time interval did not contribute a segment.';
    createAveragedPowerSpectrum.mockImplementationOnce(async () => {
      catalog = [{ name: original.name, result_id: firstId, type: 'AveragedPowerspectrum', n_freq: 3 }];
      return {
        success: true, data: { ...original, warnings: [adjustedSegment, adjustedSegment] },
        warnings: [adjustedSegment, shortExposure], message: 'computed', error: null,
      };
    });
    renderPage();
    await computeStored();
    expect(screen.getAllByText(adjustedSegment)).toHaveLength(1);
    expect(screen.getAllByText(shortExposure)).toHaveLength(1);
  });

  it('shows warnings restored with an averaged spectrum without recomputing', async () => {
    const recordedWarning = 'Only complete segments within the saved GTIs were averaged.';
    const responseWarning = 'The saved averaging count is small.';
    restoreAnalyses({ 'Averaged Power Spectrum': {
      result: { ...original, warnings: [recordedWarning] },
      resultInputs: { operation: 'averaged_power_spectrum', segment_size: 16 },
      resultIdentity: null,
      warnings: [recordedWarning, responseWarning],
      stale: false,
    } });
    renderPage();
    expect(await screen.findByTestId('spectrum-chart')).toBeInTheDocument();
    expect(screen.getAllByText(recordedWarning)).toHaveLength(1);
    expect(screen.getAllByText(responseWarning)).toHaveLength(1);
    expect(createAveragedPowerSpectrum).not.toHaveBeenCalled();
  });

  it('computes the band rms of the stored averaged spectrum', async () => {
    bandRms.mockResolvedValue({ success: true, message: '', error: null, data: {
      name: 'saved_aps', result_id: firstId, norm: 'frac', band: [1, 3], n_bins: 3, rms: 0.1,
      rms_err: 0.01, integrated_power: 0.01, integrated_power_err: 0.001, noise: 'poisson',
      white_noise_level: 0.005, white_noise_subtracted: false, stingray_version: '2.3.2',
    } });
    renderPage();
    await computeStored();
    await userEvent.type(screen.getByLabelText('From (Hz)'), '1');
    await userEvent.type(screen.getByLabelText('To (Hz)'), '3');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Compute rms' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: 'Compute rms' }));
    expect(bandRms).toHaveBeenCalledWith(expect.objectContaining({
      name: 'saved_aps', expected_result_id: firstId, min_freq: 1, max_freq: 3,
    }));
    expect(await screen.findByText('rms 1–3 Hz: 10.0 ± 1.0 %')).toBeInTheDocument();
  });

  it('computes a modulation upper limit from the stored averaged spectrum', async () => {
    modulationUpperLimit.mockResolvedValue({ success: true, message: '', error: null, data: {
      name: 'saved_aps', result_id: firstId, norm: 'frac', band: [null, null], confidence: 0.95,
      peak_frequency: 2, peak_power: 0.01, peak_leahy_power: 3.1, m: 8, n_photons_per_segment: 125,
      nyq_ratio: 0.67, signal_power_upper_limit: 1.2, amplitude_upper_limit: 0.21,
      pulsed_fraction_upper_limit: 0.347, stingray_version: '2.3.2',
    } });
    renderPage();
    await computeStored();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Compute upper limit' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: 'Compute upper limit' }));
    expect(modulationUpperLimit).toHaveBeenCalledWith({
      name: 'saved_aps', expected_result_id: firstId, confidence: 0.95,
    });
    expect(await screen.findByText(/Amplitude < 0\.210, pulsed fraction < 34\.7 %/)).toBeInTheDocument();
    expect(screen.getByText(/frac powers were converted to Leahy/)).toBeInTheDocument();
  });

  it('keeps the segment count on a noise-subtracted derivative', async () => {
    subtractWhiteNoise.mockImplementation(async (params) => {
      const data = { ...original, name: params.output_name, result_id: secondId,
        power: [0.015, 0.005, -0.001], white_noise_subtracted: true };
      catalog = [...catalog, { name: data.name, result_id: secondId, type: 'AveragedPowerspectrum', n_freq: 3 }];
      return { success: true, data, message: 'subtracted', error: null };
    });
    renderPage();
    await computeStored();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Subtract white noise' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: 'Subtract white noise' }));
    expect(await screen.findByText('Stored result: saved_aps_nsub')).toBeInTheDocument();
    expect(screen.getByText('8 segments')).toBeInTheDocument();
    expect(screen.getByText(/power axis is linear/)).toBeInTheDocument();
    expect(chartProps.mock.lastCall?.[0]).toMatchObject({ layout: { yaxis: { type: 'linear' } } });
  });
});
