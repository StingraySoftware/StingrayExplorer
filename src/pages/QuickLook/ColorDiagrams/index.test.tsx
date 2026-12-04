import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import { useUIStore } from '@/store/uiStore';

const listEventLists = vi.fn();
vi.mock('@/api/dataApi', () => ({
  dataApi: { listEventLists: (...a: unknown[]) => listEventLists(...a) },
}));

const colorEvolution = vi.fn();
vi.mock('@/api/varenergyApi', () => ({
  varenergyApi: { colorEvolution: (...a: unknown[]) => colorEvolution(...a) },
}));

const listStoredResults = vi.fn();
vi.mock('@/api/resultsApi', () => ({
  resultsApi: { listStoredResults: (...a: unknown[]) => listStoredResults(...a) },
}));

const charts: Array<{ workspaceKey: string; data: Array<Record<string, unknown>>; layout: Record<string, unknown> }> = [];
vi.mock('@/components/plots/PlotlyChart', () => ({
  default: (props: { workspaceKey: string; data: Array<Record<string, unknown>>; layout: Record<string, unknown> }) => {
    charts.push(props);
    return <div data-testid={props.workspaceKey} />;
  },
}));

import ColorDiagramsPage from './index';

const RESULT = {
  time: [8, 24],
  start: [0, 16],
  stop: [16, 32],
  color1: [1.2, null],
  color1_error: [0.1, null],
  color2: [2.0, 2.2],
  color2_error: [0.2, 0.25],
  intensity: [300, 310],
  intensity_error: [4.3, 4.4],
  color1_soft_band: [0.5, 2],
  color1_hard_band: [2, 4],
  color2_soft_band: [4, 6],
  color2_hard_band: [6, 10],
  intensity_band: [0.5, 10],
  band_unit: 'keV',
  use_pi: false,
  hid_color: 'color2',
  segment_size: 16,
  n_segments: 2,
  n_skipped_segments: 0,
  exposure_total: 32,
  exposure_used: 32,
  color_error_method: 'linear sum of relative Poisson errors',
  intensity_error_method: 'sqrt(N) / T',
  warnings: ['Some segments have no photons in a colour band'],
};

const lastChart = (key: string) =>
  [...charts].reverse().find((chart) => chart.workspaceKey === `QuickLook/ColorDiagrams/index.tsx:${key}`);

describe('ColorDiagramsPage', () => {
  beforeEach(() => {
    charts.length = 0;
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
    listEventLists.mockResolvedValue({
      success: true,
      data: [{ name: 'obs1', n_events: 5000, time_range: [0, 100] }],
      message: '',
      error: null,
    });
    colorEvolution.mockResolvedValue({ success: true, data: RESULT, message: 'done', error: null });
  });

  it('sends both colours, the intensity band and the segment size', async () => {
    renderWithProviders(<ColorDiagramsPage />);
    const button = await screen.findByRole('button', { name: /Compute/ });
    expect(button).toBeDisabled();
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    await userEvent.click(button);

    await waitFor(() =>
      expect(colorEvolution).toHaveBeenCalledWith({
        event_list_name: 'obs1',
        color1_soft: [0.5, 2],
        color1_hard: [2, 4],
        color2_soft: [4, 6],
        color2_hard: [6, 10],
        intensity_band: [0.5, 10],
        segment_size: 16,
        hid_color: 'color2',
        use_pi: false,
      })
    );
    expect(await screen.findByText(/Some segments have no photons/)).toBeInTheDocument();
  });

  it('plots colour 2 against colour 1 and intensity against the chosen colour, with errors', async () => {
    renderWithProviders(<ColorDiagramsPage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));
    await screen.findByTestId('QuickLook/ColorDiagrams/index.tsx:chart:1');

    const ccd = lastChart('chart:1');
    expect(ccd?.data[0]).toMatchObject({
      x: RESULT.color1,
      y: RESULT.color2,
      error_x: { array: RESULT.color1_error },
      error_y: { array: RESULT.color2_error },
    });
    expect(ccd?.layout).toMatchObject({
      xaxis: { title: { text: 'Colour 1 (2–4 keV)/(0.5–2 keV)' } },
      yaxis: { title: { text: 'Colour 2 (6–10 keV)/(4–6 keV)' } },
    });
    const hid = lastChart('chart:2');
    expect(hid?.data[0]).toMatchObject({
      x: RESULT.color2,
      y: RESULT.intensity,
      error_x: { array: RESULT.color2_error },
      error_y: { array: RESULT.intensity_error },
    });
    const intensity = lastChart('chart:4');
    expect(intensity?.data[0]).toMatchObject({
      x: RESULT.time,
      error_x: { array: [8, 8] },
    });
    expect(lastChart('chart:3')?.data).toHaveLength(2);
    expect(screen.getByRole('button', { name: /Send to/ })).toBeInTheDocument();
  });

  it('uses whole GTIs and colour 1 alone when asked, and says why there is no colour-colour diagram', async () => {
    colorEvolution.mockResolvedValue({
      success: true,
      data: {
        ...RESULT,
        color2: null,
        color2_error: null,
        color2_soft_band: null,
        color2_hard_band: null,
        hid_color: 'color1',
        segment_size: null,
      },
      message: 'done',
      error: null,
    });
    renderWithProviders(<ColorDiagramsPage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    await userEvent.click(screen.getByLabelText(/Colour 2 \(hard colour\)/));
    await userEvent.click(screen.getByLabelText('One segment per good-time interval'));
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));

    await waitFor(() => expect(colorEvolution).toHaveBeenCalled());
    const request = colorEvolution.mock.lastCall?.[0];
    expect(request).toMatchObject({ segment_size: null, hid_color: 'color1' });
    expect(request).not.toHaveProperty('color2_soft');
    expect(await screen.findByText(/This result has no colour 2/)).toBeInTheDocument();
    expect(lastChart('chart:2')?.data[0]).toMatchObject({ x: RESULT.color1 });
  });

  it('refuses inverted bands before sending anything', async () => {
    renderWithProviders(<ColorDiagramsPage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    const [softFrom] = screen.getAllByLabelText('From (keV)');
    await userEvent.clear(softFrom);
    await userEvent.type(softFrom, '3');
    expect(screen.getByText(/Colour 1 soft band: the lower edge must be below/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Compute/ })).toBeDisabled();
    expect(colorEvolution).not.toHaveBeenCalled();
  });

  it('stores the result under a valid output name and confirms it is stored', async () => {
    const stored = {
      name: 'ccd run', kind: 'color_evolution', result_id: 'ccd-id',
      backend_session_id: 'session', created_at: '2026-12-04T00:00:00+00:00',
    };
    colorEvolution.mockResolvedValue({ success: true, data: RESULT, message: 'done', error: null, stored_result: stored });
    listStoredResults.mockResolvedValue({ success: true, data: [stored], message: '', error: null });
    renderWithProviders(<ColorDiagramsPage />);
    await userEvent.click(await screen.findByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/obs1/));
    await userEvent.type(screen.getByLabelText('Store as (optional)'), 'ccd run');
    await userEvent.click(screen.getByRole('button', { name: /Compute/ }));

    await waitFor(() =>
      expect(colorEvolution).toHaveBeenLastCalledWith(expect.objectContaining({ output_name: 'ccd run' }))
    );
    expect(await screen.findByText(/Stored as 'ccd run'/)).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText('Store as (optional)'));
  });
});
