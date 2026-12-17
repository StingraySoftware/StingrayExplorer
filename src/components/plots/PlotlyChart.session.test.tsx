import { act, render, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { workspaceSession, restoreWorkspaceSession } from '@/api/workspaceSession';
const plot = vi.hoisted(() => vi.fn());
vi.mock('react-plotly.js', () => ({ default: (props: unknown) => { plot(props); return <div />; } }));
import PlotlyChart from './PlotlyChart';
it('restores plot zoom and reset-to-autorange through the project workspace', async () => {
  const view = render(<PlotlyChart workspaceKey="power-plot" layout={{ yaxis2: { side: "right" } }} data={[]} />);
  await waitFor(() => expect(plot).toHaveBeenCalled());
  act(() => plot.mock.lastCall![0].onRelayout({ 'xaxis.range[0]': 2, 'xaxis.range[1]': 12,
    'yaxis2.range[0]': -1, 'yaxis2.range[1]': 8 }));
  const saved = workspaceSession();
  view.unmount();
  restoreWorkspaceSession();
  restoreWorkspaceSession(saved);
  render(<PlotlyChart workspaceKey="power-plot" layout={{ yaxis2: { side: "right" } }} data={[]} />);
  await waitFor(() => expect(plot.mock.lastCall![0].layout.xaxis.range).toEqual([2, 12]));
  expect(plot.mock.lastCall![0].layout.yaxis2).toMatchObject({ side: 'right', range: [-1, 8] });
  const config = plot.mock.lastCall![0].config;
  expect(config.modeBarButtonsToRemove).not.toContain('toImage');
  expect(config.modeBarButtonsToAdd).toContainEqual(expect.objectContaining({ name: 'downloadSvg' }));
  act(() => plot.mock.lastCall![0].onRelayout({ 'xaxis.autorange': true }));
  expect(plot.mock.lastCall![0].layout.xaxis.autorange).toBe(true);
  expect(plot.mock.lastCall![0].layout.xaxis.range).toBeUndefined();
});
