import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import { useUIStore } from '@/store/uiStore';
import { BackendContext } from '@/context/BackendContext';
import type { BackendState } from '@/hooks/useBackendStatus';
import { restoreAnalyses } from '@/api/projectResults';

const listEventLists = vi.fn();
vi.mock('@/api/dataApi', () => ({
  dataApi: { listEventLists: (...a: unknown[]) => listEventLists(...a) },
}));

const createFromEventList = vi.fn();
const listLightcurves = vi.fn();
const getLightcurveData = vi.fn();
const rebin = vi.fn();
const deleteLightcurve = vi.fn();
vi.mock('@/api/lightcurveApi', () => ({
  lightcurveApi: {
    createFromEventList: (...a: unknown[]) => createFromEventList(...a),
    listLightcurves: (...a: unknown[]) => listLightcurves(...a),
    getLightcurveData: (...a: unknown[]) => getLightcurveData(...a),
    rebin: (...a: unknown[]) => rebin(...a),
    deleteLightcurve: (...a: unknown[]) => deleteLightcurve(...a),
  },
}));
vi.mock('@/components/plots/PlotlyChart', () => ({
  default: () => <div data-testid="chart" />,
}));

import LightCurvePage from './index';

const originalLightcurve = {
  name: 'obs1_lc',
  time: [0.5, 1.5, 2.5],
  counts: [10, 12, 9],
  dt: 1,
  n_bins: 3,
  plot_stride: 1,
  count_rate_mean: 10.3,
};

describe('LightCurvePage', () => {
  afterEach(() => restoreAnalyses({}));

  beforeEach(() => {
    vi.clearAllMocks();
    restoreAnalyses({});
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
    listEventLists.mockResolvedValue({
      success: true,
      data: [{ name: 'obs1', n_events: 5000, time_range: [0, 100] }],
      message: '',
      error: null,
    });
    listLightcurves.mockResolvedValue({ success: true, data: [], message: '', error: null });
    createFromEventList.mockResolvedValue({
      success: true,
      data: originalLightcurve,
      message: 'created',
      error: null,
    });
  });

  it('creates a light curve with parsed parameters and plots it', async () => {
    renderWithProviders(<LightCurvePage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    const dtField = screen.getByLabelText(/Time bin/);
    await userEvent.clear(dtField);
    await userEvent.type(dtField, '1.0');
    await userEvent.click(screen.getByRole('button', { name: /Generate/ }));
    await waitFor(() =>
      expect(createFromEventList).toHaveBeenCalledWith(
        expect.objectContaining({ event_list_name: 'obs1', dt: 1, output_name: 'obs1_lc' })
      )
    );
    expect(await screen.findByTestId('chart')).toBeInTheDocument();
  });

  it('disables Generate until inputs are valid', async () => {
    renderWithProviders(<LightCurvePage />);
    const button = await screen.findByRole('button', { name: /Generate/ });
    expect(button).toBeDisabled();
  });

  it('shows recorded and response warnings once and keeps them with a retained result', async () => {
    const adjustedBin = 'The requested time bin was adjusted to the instrument resolution.';
    const partialExposure = 'Only complete bins within the selected GTIs were used.';
    createFromEventList.mockResolvedValueOnce({
      success: true,
      data: { ...originalLightcurve, warnings: [adjustedBin, adjustedBin] },
      warnings: [adjustedBin, partialExposure],
      message: 'created',
      error: null,
    });
    renderWithProviders(<LightCurvePage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByRole('option', { name: /obs1/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(await screen.findByText(adjustedBin)).toBeInTheDocument();
    expect(screen.getAllByText(adjustedBin)).toHaveLength(1);
    expect(screen.getAllByText(partialExposure)).toHaveLength(1);

    createFromEventList.mockResolvedValueOnce({
      success: false, data: null, message: 'Invalid replacement calculation', error: null,
    });
    await userEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(await screen.findByText(/latest request failed/)).toBeInTheDocument();
    expect(screen.getByTestId('chart')).toBeInTheDocument();
    expect(screen.getAllByText(adjustedBin)).toHaveLength(1);
    expect(screen.getAllByText(partialExposure)).toHaveLength(1);
  });

  it('shows scientific warnings restored with a saved light curve', async () => {
    const recordedWarning = 'The saved light curve uses an adjusted time resolution.';
    const responseWarning = 'A partial terminal bin was excluded.';
    restoreAnalyses({ 'Light Curve': {
      result: {
        name: 'saved_lc', time: [0.3, 0.9], counts: [8, 11], dt: 0.6, n_bins: 2,
        warnings: [recordedWarning],
      },
      resultInputs: { operation: 'lightcurve_from_event_list', dt: 0.5 },
      resultIdentity: null,
      warnings: [recordedWarning, responseWarning],
      stale: false,
    } });
    renderWithProviders(<LightCurvePage />);
    expect(await screen.findByTestId('chart')).toBeInTheDocument();
    expect(screen.getAllByText(recordedWarning)).toHaveLength(1);
    expect(screen.getAllByText(responseWarning)).toHaveLength(1);
    expect(createFromEventList).not.toHaveBeenCalled();
  });

  it('retains a deleted curve as a read-only snapshot and disables rebinning', async () => {
    listLightcurves.mockResolvedValue({
      success: true,
      data: [{ name: 'obs1_lc', n_bins: 3, dt: 1, time_range: [0.5, 2.5] }],
    });
    deleteLightcurve.mockImplementation(async () => {
      listLightcurves.mockResolvedValue({ success: true, data: [] });
      return { success: true, data: { name: 'obs1_lc' }, message: 'deleted', error: null };
    });
    renderWithProviders(<LightCurvePage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByRole('option', { name: /obs1/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Generate' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Rebin' })).toBeEnabled());
    await userEvent.click(screen.getByLabelText('Light curve'));
    await userEvent.click(screen.getByRole('option', { name: /obs1_lc/ }));
    await userEvent.click(screen.getByLabelText('Delete selected light curve'));
    expect(await screen.findByText(/stored light curve was deleted or replaced/)).toBeInTheDocument();
    expect(screen.getByTestId('chart')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Rebin' })).toBeDisabled();
  });

  it('keeps its original plot and inputs read-only after a backend restart', async () => {
    const ready = (generation: number): BackendState => ({
      generation, phase: 'ready', port: 54321, isReady: true, error: null,
    });
    listLightcurves.mockResolvedValue({
      success: true,
      data: [{ name: 'obs1_lc', n_bins: 3, dt: 1, time_range: [0.5, 2.5] }],
    });
    const page = (generation: number) => (
      <BackendContext.Provider value={ready(generation)}><LightCurvePage /></BackendContext.Provider>
    );
    const view = renderWithProviders(page(1));
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByRole('option', { name: /obs1/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Generate' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Rebin' })).toBeEnabled());
    // During the closing transition the listbox shares the selector's label.
    const curveSelector = () => screen.getByRole('combobox', { name: 'Light curve' });
    await userEvent.click(curveSelector());
    await userEvent.click(screen.getByRole('option', { name: /obs1_lc/ }));
    expect(curveSelector()).toHaveTextContent('obs1_lc');
    view.rerender(page(2));
    expect(await screen.findByText(/previous backend session and is read-only/)).toBeInTheDocument();
    expect(screen.getByTestId('chart')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Rebin' })).toBeDisabled();
    expect(curveSelector()).not.toHaveTextContent('obs1_lc');
    expect(rebin).not.toHaveBeenCalled();
  });
});
