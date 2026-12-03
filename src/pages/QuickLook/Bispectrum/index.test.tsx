import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import { restoreAnalyses } from '@/api/projectResults';
import { useUIStore } from '@/store/uiStore';

const { createBispectrum, chartProps } = vi.hoisted(() => ({
  createBispectrum: vi.fn(),
  chartProps: vi.fn(),
}));

vi.mock('@/api/dataApi', () => ({ dataApi: { listEventLists: async () => ({
  success: true,
  data: [{ name: 'continuous', n_events: 5000 }, { name: 'gapped', n_events: 4000 }],
  message: '',
  error: null,
}) } }));
vi.mock('@/api/timingApi', () => ({ timingApi: { createBispectrum } }));
vi.mock('@/api/selectionApi', () => ({ selectionApi: { previewSelection: async () => ({
  success: false, message: 'preview unavailable in this test', error: null,
}) } }));
vi.mock('@/components/plots/PlotlyChart', () => ({ default: (props: unknown) => {
  chartProps(props);
  return <div data-testid="bispectrum-chart" />;
} }));

import BispectrumPage from './index';

const adjustedBin = 'The requested time bin was adjusted to the instrument resolution.';
const completeBins = 'Only complete bins within the good-time interval were used.';
const original = {
  name: 'saved_bispectrum',
  freq: [-1, 0, 1],
  lags: [-1, 0, 1],
  bispec_mag: [[1, 2, 1], [2, 8, 2], [1, 2, 1]],
  bispec_phase: [[0, 0, 0], [0, 0, 0], [0, 0, 0]],
  maxlag: 1,
  scale: 'unbiased',
  window: 'uniform',
  dt: 0.6,
  requested_dt: 0.5,
  warnings: [adjustedBin, adjustedBin],
};

async function computeContinuous() {
  await userEvent.click(await screen.findByLabelText('Event list'));
  await userEvent.click(await screen.findByRole('option', { name: /continuous/ }));
  await userEvent.clear(screen.getByLabelText('Time bin dt (s)'));
  await userEvent.type(screen.getByLabelText('Time bin dt (s)'), '0.5');
  await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
  await screen.findByTestId('bispectrum-chart');
}

describe('Bispectrum scientific warnings', () => {
  beforeEach(() => {
    restoreAnalyses({});
    createBispectrum.mockReset();
    chartProps.mockClear();
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
    createBispectrum.mockResolvedValue({
      success: true, data: original, warnings: [adjustedBin, completeBins],
      message: 'Bispectrum created', error: null,
    });
  });

  afterEach(() => restoreAnalyses({}));

  it('shows recorded warnings once and labels the actual bin width', async () => {
    renderWithProviders(<BispectrumPage />);
    expect(screen.getByText(/Requires one continuous good-time interval/)).toBeInTheDocument();
    await computeContinuous();
    expect(createBispectrum).toHaveBeenCalledWith(expect.objectContaining({
      event_list_name: 'continuous', dt: 0.5,
    }));
    expect(screen.getAllByText(adjustedBin)).toHaveLength(1);
    expect(screen.getAllByText(completeBins)).toHaveLength(1);
    expect(screen.getByText('dt = 0.6 s')).toBeInTheDocument();
    expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.5');
  });

  it('keeps the previous plot, actual bin width, and warnings after a gap rejection', async () => {
    renderWithProviders(<BispectrumPage />);
    await computeContinuous();
    const previousPlot = chartProps.mock.lastCall?.[0];
    const rejection = 'Bispectrum requires a continuous GTI. Select one interval with the GTI tools.';
    createBispectrum.mockResolvedValueOnce({
      success: false, data: null, warnings: [], message: rejection, error: null,
    });
    await userEvent.click(screen.getByLabelText('Event list'));
    await userEvent.click(screen.getByRole('option', { name: /gapped/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
    expect(await screen.findByText(rejection)).toBeInTheDocument();
    expect(await screen.findByText(/latest request failed/)).toBeInTheDocument();
    await waitFor(() => expect(createBispectrum).toHaveBeenLastCalledWith(
      expect.objectContaining({ event_list_name: 'gapped' })
    ));
    expect(screen.getByTestId('bispectrum-chart')).toBeInTheDocument();
    expect(chartProps.mock.lastCall?.[0]).toEqual(previousPlot);
    expect(screen.getByText('dt = 0.6 s')).toBeInTheDocument();
    expect(screen.getAllByText(adjustedBin)).toHaveLength(1);
    expect(screen.getAllByText(completeBins)).toHaveLength(1);
  });

  it('shows warnings and the effective bin width restored with a saved result', async () => {
    restoreAnalyses({ Bispectrum: {
      result: original,
      resultInputs: { operation: 'bispectrum', dt: 0.5 },
      resultIdentity: null,
      warnings: [adjustedBin, completeBins],
      stale: false,
    } });
    renderWithProviders(<BispectrumPage />);
    expect(await screen.findByTestId('bispectrum-chart')).toBeInTheDocument();
    expect(screen.getByText('dt = 0.6 s')).toBeInTheDocument();
    expect(screen.getAllByText(adjustedBin)).toHaveLength(1);
    expect(screen.getAllByText(completeBins)).toHaveLength(1);
    expect(createBispectrum).not.toHaveBeenCalled();
  });
});
