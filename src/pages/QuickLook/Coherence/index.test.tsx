import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import { useUIStore } from '@/store/uiStore';

const listEventLists = vi.fn();
vi.mock('@/api/dataApi', () => ({
  dataApi: { listEventLists: (...a: unknown[]) => listEventLists(...a) },
}));

const calculateCoherence = vi.fn();
vi.mock('@/api/timingApi', () => ({
  timingApi: {
    calculateCoherence: (...a: unknown[]) => calculateCoherence(...a),
  },
}));

vi.mock('@/api/selectionApi', () => ({
  selectionApi: { previewSelection: vi.fn() },
}));

interface ChartProps {
  data: Array<{ name?: string; y: unknown; error_y?: { array: unknown } }>;
}
vi.mock('@/components/plots/PlotlyChart', () => ({
  default: ({ data }: ChartProps) => (
    <div
      data-testid="chart"
      data-traces={JSON.stringify(
        data.map((trace) => ({ name: trace.name, y: trace.y, err: trace.error_y?.array ?? null })),
      )}
    />
  ),
}));

import CoherencePage from './index';

async function selectEventList(label: string, name: string): Promise<void> {
  await userEvent.click(await screen.findByLabelText(label));
  await userEvent.click(await screen.findAllByText(new RegExp(name)).then((els) => els[els.length - 1]));
}

function chartTraces(): Array<{ name: string; y: unknown; err: unknown }> {
  return JSON.parse(screen.getByTestId('chart').getAttribute('data-traces') ?? '[]');
}

const base = {
  name: null,
  freq: [0.5, 1.0, 8.0],
  coherence: [0.45, 0.5, 0.01],
  coherence_err: [0.05, 0.05, 0.1],
  segment_size: 16,
  n_segments: 64,
};

async function compute(): Promise<void> {
  renderWithProviders(<CoherencePage />);
  await selectEventList('Event list 1', 'obs1');
  await selectEventList('Event list 2', 'obs2');
}

describe('CoherencePage', () => {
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
    calculateCoherence.mockReset();
  });

  it('plots intrinsic coherence with its errors beside the raw estimate', async () => {
    calculateCoherence.mockResolvedValue({
      success: true,
      data: {
        ...base,
        intrinsic_coherence: [0.98, 1.01, null],
        intrinsic_coherence_err: [0.06, 0.07, null],
        intrinsic_coherence_unavailable: null,
        intrinsic_adjust_bias: false,
      },
      message: 'done',
      error: null,
    });
    await compute();
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));
    await screen.findByTestId('chart');
    expect(calculateCoherence.mock.calls[0][0]).not.toHaveProperty('intrinsic_adjust_bias');
    const [raw, intrinsic] = chartTraces();
    expect(raw).toMatchObject({ name: 'Raw (bias-corrected)', y: [0.45, 0.5, 0.01] });
    expect(intrinsic).toMatchObject({
      name: 'Intrinsic (noise-subtracted)',
      y: [0.98, 1.01, null],
      err: [0.06, 0.07, null],
    });
    expect(screen.getByText('intrinsic defined in 2/3 bins')).toBeInTheDocument();
  });

  it('sends the bias-iteration option when it is chosen', async () => {
    calculateCoherence.mockResolvedValue({
      success: true,
      data: { ...base, intrinsic_coherence: [1, 1, null], intrinsic_coherence_err: [0.1, 0.1, null] },
      message: 'done',
      error: null,
    });
    await compute();
    await userEvent.click(screen.getByLabelText(/Iterate the intrinsic-coherence bias/));
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));
    await waitFor(() =>
      expect(calculateCoherence).toHaveBeenCalledWith(
        expect.objectContaining({ intrinsic_adjust_bias: true }),
      ),
    );
  });

  it('says why intrinsic coherence is unavailable and plots only the raw estimate', async () => {
    const reason = 'Intrinsic coherence needs Stingray 2.3.0 or newer.';
    calculateCoherence.mockResolvedValue({
      success: true,
      data: {
        ...base,
        intrinsic_coherence: null,
        intrinsic_coherence_err: null,
        intrinsic_coherence_unavailable: reason,
      },
      message: 'done',
      error: null,
    });
    await compute();
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));
    await screen.findByTestId('chart');
    expect(screen.getAllByText(reason).length).toBeGreaterThan(0);
    expect(chartTraces()).toHaveLength(1);
  });
});
