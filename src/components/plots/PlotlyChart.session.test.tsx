import { act, render, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { Data, Layout } from 'plotly.js';
import { workspaceSession, restoreWorkspaceSession } from '@/api/workspaceSession';
import power from '@/test/rxtePower.json';
import corner from '@/test/rxteCornerSamples.json';
import { renderedPlot } from '@/test/plotlyGraph';
import PlotlyChart from './PlotlyChart';
import CornerPlot from './kit/CornerPlot';

it('restores real measured plot zoom and reset-to-autorange through the project workspace', async () => {
  const spectrum = power.averaged;
  const data: Data[] = [
    { x: spectrum.freq, y: spectrum.power, type: 'scatter', name: 'Measured power' },
    { x: spectrum.freq, y: power.errors, type: 'scatter', yaxis: 'y2', name: 'Power uncertainty' },
  ];
  const layout: Partial<Layout> = {
    xaxis: { title: { text: 'Frequency (Hz)' } },
    yaxis2: { title: { text: 'Power uncertainty' }, side: 'right', overlaying: 'y' },
  };
  const graphKey = 'power-plot';
  const first = render(<PlotlyChart workspaceKey={graphKey} layout={layout} data={data} />);
  const graph = await renderedPlot(first.container);
  const { default: Plotly } = await import('plotly.js/dist/plotly');
  const x = [spectrum.freq[4], spectrum.freq[15]];
  const y = [Math.min(...power.errors), Math.max(...power.errors)];
  await act(async () => {
    await Plotly.relayout(graph, { 'xaxis.range[0]': x[0], 'xaxis.range[1]': x[1],
      'yaxis2.range[0]': y[0], 'yaxis2.range[1]': y[1] });
  });
  const key = `${graphKey}:view`;
  await waitFor(() => expect(workspaceSession().fields[key]).toMatchObject({
    xaxis: { range: x, autorange: false }, yaxis2: { range: y, autorange: false },
  }));
  const updatedX = [spectrum.freq[8], spectrum.freq[20]];
  const updatedY = [power.errors[0], power.errors[1]].sort((a, b) => a - b);
  await act(async () => {
    await Plotly.relayout(graph, { 'xaxis.range': updatedX, 'yaxis2.range': updatedY });
  });
  await waitFor(() => expect(workspaceSession().fields[key]).toMatchObject({
    xaxis: { range: updatedX, autorange: false }, yaxis2: { range: updatedY, autorange: false },
  }));
  const saved = workspaceSession();
  first.unmount();
  restoreWorkspaceSession();
  restoreWorkspaceSession(saved);
  const second = render(<PlotlyChart workspaceKey={graphKey} layout={layout} data={data} />);
  const restored = await renderedPlot(second.container);
  expect(restored.layout.xaxis?.range).toEqual(updatedX);
  expect(restored.layout.yaxis2).toMatchObject({ side: 'right', range: updatedY });
  expect(restored._context.modeBarButtonsToRemove).not.toContain('toImage');
  expect(restored._context.modeBarButtonsToAdd).toContainEqual(expect.objectContaining({ name: 'downloadSvg' }));
  await act(async () => { await Plotly.relayout(restored, { 'xaxis.autorange': true }); });
  await waitFor(() => expect(workspaceSession().fields[key]).toMatchObject({ xaxis: { autorange: true } }));
  const view = workspaceSession().fields[key] as { xaxis: { autorange: boolean; range?: number[] } };
  expect(view.xaxis.range).toBeUndefined();
  expect(restored.layout.xaxis?.autorange).toBe(true);
  expect(restored.layout.yaxis2?.range).toEqual(updatedY);
}, 20_000);

it('persists and restores declared higher axes of the genuine six-panel posterior corner plot', async () => {
  const graphKey = 'posterior-corner';
  const key = `${graphKey}:view`;
  const first = render(<CornerPlot workspaceKey={graphKey} samples={corner.samples} labels={corner.labels} />);
  const graph = await renderedPlot(first.container);
  const { default: Plotly } = await import('plotly.js/dist/plotly');
  const amplitudes = corner.samples.map(row => row[2]).sort((a, b) => a - b);
  const x = [amplitudes[10], amplitudes[39]];
  const y = [amplitudes[5], amplitudes[45]];
  expect(graph.layout.xaxis6).toBeDefined();
  expect(graph.layout.yaxis5).toBeDefined();
  await act(async () => {
    await Plotly.relayout(graph, { 'xaxis6.range': x, 'yaxis5.range[0]': y[0], 'yaxis5.range[1]': y[1] });
  });
  await waitFor(() => expect(workspaceSession().fields[key]).toMatchObject({
    xaxis6: { range: x, autorange: false }, yaxis5: { range: y, autorange: false },
  }));
  const saved = workspaceSession();
  first.unmount();
  restoreWorkspaceSession();
  restoreWorkspaceSession(saved);
  const second = render(<CornerPlot workspaceKey={graphKey} samples={corner.samples} labels={corner.labels} />);
  const restored = await renderedPlot(second.container);
  expect(restored.layout.xaxis6?.range).toEqual(x);
  expect(restored.layout.yaxis5?.range).toEqual(y);
  await act(async () => { await Plotly.relayout(restored, { 'xaxis6.autorange': true }); });
  await waitFor(() => expect(workspaceSession().fields[key]).toMatchObject({
    xaxis6: { autorange: true }, yaxis5: { range: y, autorange: false },
  }));
  expect(restored.layout.xaxis6?.autorange).toBe(true);
  expect(restored.layout.yaxis5?.range).toEqual(y);
  second.unmount();
  const smaller = render(<CornerPlot workspaceKey={graphKey} samples={corner.samples.map(row => row.slice(0, 1))} labels={corner.labels.slice(0, 1)} />);
  const onePanel = await renderedPlot(smaller.container);
  expect(onePanel.layout.xaxis6).toBeUndefined();
  expect(onePanel.layout.yaxis5).toBeUndefined();
  expect(workspaceSession().fields[key]).toMatchObject({ yaxis5: { range: y, autorange: false } });
}, 20_000);
