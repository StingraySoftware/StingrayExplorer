import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import { useUIStore } from '@/store/uiStore';

const listEventLists = vi.fn();
vi.mock('@/api/dataApi', () => ({
  dataApi: { listEventLists: (...a: unknown[]) => listEventLists(...a) },
}));

const rmsSpectrum = vi.fn();
vi.mock('@/api/varenergyApi', () => ({
  varenergyApi: { rmsSpectrum: (...a: unknown[]) => rmsSpectrum(...a) },
}));

const listStoredResults = vi.fn();
vi.mock('@/api/resultsApi', () => ({
  resultsApi: { listStoredResults: (...a: unknown[]) => listStoredResults(...a) },
}));

vi.mock('@/components/plots/PlotlyChart', () => ({
  default: () => <div data-testid="chart" />,
}));

import RmsEnergySpectrumPage from './index';

describe('RmsEnergySpectrumPage', () => {
  beforeEach(() => {
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
    listEventLists.mockResolvedValue({
      success: true,
      data: [{ name: 'obs1', n_events: 5000, time_range: [0, 100] }],
      message: '',
      error: null,
    });
    rmsSpectrum.mockResolvedValue({
      success: true,
      data: {
        energy: [1, 2, 3, 4, 5],
        spectrum: [0.4, 0.35, 0.3, 0.28, 0.25],
        spectrum_error: [0.02, 0.02, 0.02, 0.03, 0.03],
        freq_range: [0.1, 1],
        norm: 'frac',
        n_segments_hint: 8,
        warnings: [],
      },
      message: 'done',
      error: null,
    });
  });

  it('computes the rms spectrum with the parsed default parameters', async () => {
    renderWithProviders(<RmsEnergySpectrumPage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));

    await waitFor(() =>
      expect(rmsSpectrum).toHaveBeenCalledWith(
        expect.objectContaining({
          event_list_name: 'obs1',
          bin_time: 0.1,
          segment_size: 8,
          freq_min: 0.1,
          freq_max: 1,
          energy_min: 0.5,
          energy_max: 10,
          n_bands: 5,
          log_bands: false,
          norm: 'frac',
        })
      )
    );
    expect(await screen.findByTestId('chart')).toBeInTheDocument();
  });

  it('disables Compute until an event list is selected', async () => {
    renderWithProviders(<RmsEnergySpectrumPage />);
    const button = await screen.findByRole('button', { name: /Compute/ });
    expect(button).toBeDisabled();
  });

  it('stores the result under a valid output name and confirms it is stored', async () => {
    const stored = {
      name: 'rms run', kind: 'rms_energy_spectrum', result_id: 'rms-id',
      backend_session_id: 'session', created_at: '2026-12-04T00:00:00+00:00',
    };
    const response = await rmsSpectrum.getMockImplementation()?.();
    rmsSpectrum.mockResolvedValue({ ...response, stored_result: stored });
    listStoredResults.mockResolvedValue({ success: true, data: [stored], message: '', error: null });
    renderWithProviders(<RmsEnergySpectrumPage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    const storeAs = screen.getByLabelText('Store as (optional)');
    const button = screen.getByRole('button', { name: /Compute/ });

    await userEvent.type(storeAs, ' bad');
    expect(button).toBeDisabled();
    expect(rmsSpectrum).not.toHaveBeenCalledWith(expect.objectContaining({ output_name: ' bad' }));

    await userEvent.clear(storeAs);
    await userEvent.type(storeAs, 'rms run');
    expect(button).toBeEnabled();
    await userEvent.click(button);

    await waitFor(() =>
      expect(rmsSpectrum).toHaveBeenLastCalledWith(
        expect.objectContaining({ event_list_name: 'obs1', output_name: 'rms run' })
      )
    );
    expect(await screen.findByText(/Stored as 'rms run'/)).toBeInTheDocument();
    await userEvent.clear(storeAs);
  });
});
