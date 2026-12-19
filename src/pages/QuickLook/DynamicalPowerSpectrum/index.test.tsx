import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '@/test/testUtils';

const { createDynamicalPowerSpectrum, startDynamicalPowerSpectrumJob, getJob, getJobPartials, getJobResult, cancelJob } =
  vi.hoisted(() => ({
    createDynamicalPowerSpectrum: vi.fn(),
    startDynamicalPowerSpectrumJob: vi.fn(),
    getJob: vi.fn(),
    getJobPartials: vi.fn(),
    getJobResult: vi.fn(),
    cancelJob: vi.fn(),
  }));
vi.mock('@/api/dataApi', () => ({
  dataApi: { listEventLists: async () => ({ success: true, data: [{ name: 'obs', n_events: 1000, time_range: [0, 10] }] }) },
}));
vi.mock('@/api/spectrumApi', () => ({
  spectrumApi: { createDynamicalPowerSpectrum, startDynamicalPowerSpectrumJob },
}));
vi.mock('@/api/jobApi', () => ({ jobApi: { getJob, getJobPartials, getJobResult, cancelJob } }));
vi.mock('@/components/plots/PlotlyChart', () => ({
  default: (props: { workspaceKey: string }) => <div data-testid={props.workspaceKey.endsWith('previewChart') ? 'preview' : 'chart'} />,
}));
import DynamicalPowerSpectrumPage from './index';

const final = {
  success: true,
  data: { name: null, freq: [1], time: [0], dyn_ps: [[2]], norm: 'leahy', segment_size: 8, shape: [1, 1] },
  message: 'done',
  error: null,
};

async function prepare() {
  renderWithProviders(<DynamicalPowerSpectrumPage />);
  await userEvent.click(await screen.findByLabelText('Event list'));
  await userEvent.click(await screen.findByRole('option', { name: /obs/ }));
  await userEvent.click(screen.getByLabelText('Run in background (cancellable)'));
}

// The remaining case covers the combined gap and nonfinite legacy view.
// Real worker progress, preview, publication, failure and both cancellation
// phases now run in e2e/dynamical-power.mission.test.tsx. Keep this final
// case pending replacement with a measured legacy capture.
describe('DynamicalPowerSpectrumPage gap display', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    startDynamicalPowerSpectrumJob.mockResolvedValue({ success: true, data: { job_id: 'job-1' }, message: '', error: null });
    getJobPartials.mockResolvedValue({
      success: true,
      data: [{ preview: true, n_segments: 2, freq: [1], time: [0, 8], dyn_ps: [[1, 2]] }],
    });
  });

  it('explains visual averaging, missing powers and observing gaps', async () => {
    getJob.mockResolvedValue({ success: true, data: { id: 'job-1', status: 'completed', partial_count: 0 } });
    getJobResult.mockResolvedValue({
      ...final,
      data: {
        ...final.data,
        display_projection: {
          method: 'finite_mean', full_shape: [1024, 1024], display_shape: [1, 1],
          time_gap_count: 1, time_groups_crossing_gaps: [0], omitted_nonfinite: 3,
        },
      },
    });
    await prepare();
    await userEvent.click(screen.getByRole('button', { name: 'Compute' }));
    expect(await screen.findByText(/Displaying 1 × 1 averaged cells/)).toBeInTheDocument();
    expect(screen.getByText(/not a rebinned spectrum or a basis for statistical calculations/)).toBeInTheDocument();
    expect(screen.getByText(/both sides of a gap/)).toBeInTheDocument();
    expect(screen.getByText(/3 nonfinite source powers were omitted/)).toBeInTheDocument();
    expect(screen.getByText('Leave blank to generate a name and retain the full matrix.')).toBeInTheDocument();
  });

});
