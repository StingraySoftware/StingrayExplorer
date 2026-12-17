import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import { useUIStore } from '@/store/uiStore';

const listEventLists = vi.fn();
vi.mock('@/api/dataApi', () => ({
  dataApi: { listEventLists: (...a: unknown[]) => listEventLists(...a) },
}));

const calculateTimeLags = vi.fn();
vi.mock('@/api/timingApi', () => ({
  timingApi: {
    calculateTimeLags: (...a: unknown[]) => calculateTimeLags(...a),
  },
}));

vi.mock('@/api/selectionApi', () => ({
  selectionApi: { previewSelection: vi.fn() },
}));

interface ChartProps {
  data: Array<{ name?: string; y: unknown; error_y?: { array: unknown } }>;
  layout: { yaxis: { title: { text: string } } };
}
vi.mock('@/components/plots/PlotlyChart', () => ({
  default: ({ data, layout }: ChartProps) => (
    <div
      data-testid="chart"
      data-y-title={layout.yaxis.title.text}
      data-traces={JSON.stringify(
        data.map((trace) => ({ name: trace.name, y: trace.y, err: trace.error_y?.array ?? null })),
      )}
    />
  ),
}));

import TimeLagsPage from './index';

async function selectEventList(label: string, name: string): Promise<void> {
  await userEvent.click(await screen.findByLabelText(label));
  await userEvent.click(await screen.findAllByText(new RegExp(name)).then((els) => els[els.length - 1]));
}

function chartTraces(): Array<{ name: string; y: unknown; err: unknown }> {
  return JSON.parse(screen.getByTestId('chart').getAttribute('data-traces') ?? '[]');
}

const averagedResult = {
  name: null,
  freq: [0.5, 1.0],
  time_lags: [0.01, 0.02],
  time_lags_err: [0.001, 0.002],
  phase_lags: [0.0314, 0.1257],
  phase_lags_err: [0.00314, 0.01257],
  spectrum_type: 'averaged',
  n_segments: 32,
  lag_error_method: 'Bendat & Piersol (2011)',
  freq_range: null,
};

describe('TimeLagsPage', () => {
  beforeEach(() => {
    window.localStorage.clear();
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
    listEventLists.mockResolvedValue({
      success: true,
      data: [
        { name: 'obs1', n_events: 5000, time_range: [0, 100] },
        { name: 'obs2', n_events: 4000, time_range: [0, 100] },
      ],
      message: '',
      error: null,
    });
    calculateTimeLags.mockReset();
    calculateTimeLags.mockResolvedValue({
      success: true,
      data: averagedResult,
      message: 'done',
      error: null,
    });
  });

  it('validates optional storage and sends the exact chosen name', async () => {
    renderWithProviders(<TimeLagsPage />);
    await selectEventList('Event list 1', 'obs1');
    await selectEventList('Event list 2', 'obs2');
    const background = screen.getByRole('checkbox', { name: /cancellable background job/ });
    expect(background).not.toBeChecked();
    await userEvent.click(background);
    expect(background).toBeChecked();
    await userEvent.click(background);
    const field = screen.getByLabelText('Store as (optional)');
    fireEvent.change(field, { target: { value: '../bad' } });
    const button = screen.getByRole('button', { name: /Compute/ });
    expect(button).toBeDisabled();
    fireEvent.change(field, { target: { value: 'Run 17' } });
    calculateTimeLags.mockResolvedValueOnce({ success: false, message: 'Name already exists' });
    await userEvent.click(button);
    expect(calculateTimeLags).toHaveBeenCalledWith(expect.objectContaining({ output_name: 'Run 17' }));
    expect(await screen.findByText(/Name already exists/)).toBeInTheDocument();
  });

  it('shows phase lags with their errors when the phase view is chosen', async () => {
    renderWithProviders(<TimeLagsPage />);
    await selectEventList('Event list 1', 'obs1');
    await selectEventList('Event list 2', 'obs2');
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));
    await waitFor(() =>
      expect(calculateTimeLags).toHaveBeenCalledWith(
        expect.objectContaining({ dt: 0.0625, segment_size: 16 }),
      ),
    );
    const request = calculateTimeLags.mock.calls[0][0];
    expect(request).not.toHaveProperty('spectrum_type');

    await screen.findByTestId('chart');
    expect(chartTraces()[0]).toMatchObject({ name: 'Time lag', y: [0.01, 0.02], err: [0.001, 0.002] });
    expect(screen.getByText('32 segments')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Phase lag' }));
    expect(screen.getByTestId('chart')).toHaveAttribute('data-y-title', 'Phase lag (rad)');
    expect(chartTraces()[0]).toMatchObject({
      name: 'Phase lag',
      y: [0.0314, 0.1257],
      err: [0.00314, 0.01257],
    });
  });

  it('computes a single cross spectrum without a segment size and shows no error bars', async () => {
    calculateTimeLags.mockResolvedValue({
      success: true,
      data: {
        ...averagedResult,
        time_lags_err: null,
        phase_lags_err: null,
        spectrum_type: 'single',
        n_segments: 1,
        lag_error_method: 'unavailable for a single cross spectrum',
        warnings: ['Lag uncertainties are unavailable for a single (non-averaged) cross spectrum'],
      },
      message: 'done',
      error: null,
    });
    renderWithProviders(<TimeLagsPage />);
    await selectEventList('Event list 1', 'obs1');
    await selectEventList('Event list 2', 'obs2');
    await userEvent.click(screen.getByLabelText('Cross spectrum'));
    await userEvent.click(within(await screen.findByRole('listbox')).getByText('Single (non-averaged)'));
    expect(screen.getByLabelText('Segment size (s)')).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));
    await waitFor(() => expect(calculateTimeLags).toHaveBeenCalled());
    const request = calculateTimeLags.mock.calls[0][0];
    expect(request.spectrum_type).toBe('single');
    expect(request.segment_size).toBeUndefined();

    await screen.findByTestId('chart');
    expect(screen.getByText('single spectrum: no errors')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Phase lag' }));
    expect(chartTraces()[0]).toMatchObject({ name: 'Phase lag', err: null });
  });

  it('falls back to time lags for a result stored before phase lags existed', async () => {
    calculateTimeLags.mockResolvedValue({
      success: true,
      data: {
        name: null,
        freq: [0.5, 1.0],
        time_lags: [0.01, 0.02],
        time_lags_err: [0.001, 0.002],
        freq_range: null,
      },
      message: 'done',
      error: null,
    });
    renderWithProviders(<TimeLagsPage />);
    await selectEventList('Event list 1', 'obs1');
    await selectEventList('Event list 2', 'obs2');
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));
    await screen.findByTestId('chart');
    await userEvent.click(screen.getByRole('button', { name: 'Phase lag' }));
    expect(screen.getByText(/computed before phase lags were recorded/)).toBeInTheDocument();
    expect(chartTraces()[0]).toMatchObject({ name: 'Time lag', y: [0.01, 0.02] });
  });
});
