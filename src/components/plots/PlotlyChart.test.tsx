import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import power from '@/test/rxtePower.json';
import dynamical from '@/test/rxteDynamical.json';
import { renderedPlot } from '@/test/plotlyGraph';
import PlotlyChart from './PlotlyChart';

describe('PlotlyChart', () => {
  it('renders the measured RXTE spectrum and merges page log axes with theme defaults', async () => {
    const spectrum = power.averaged;
    const { container } = render(
      <PlotlyChart
        data={[{ x: spectrum.freq, y: spectrum.power, type: 'scatter' }]}
        layout={{ xaxis: { type: 'log' }, yaxis: { type: 'log' } }}
      />
    );
    const graph = await renderedPlot(container);
    expect(graph.data).toHaveLength(1);
    expect(graph.data[0]).toMatchObject({ x: spectrum.freq, y: spectrum.power, type: 'scatter' });
    expect(graph.layout.xaxis).toMatchObject({ type: 'log', gridcolor: expect.any(String) });
    expect(graph.layout.yaxis?.type).toBe('log');
    expect(graph.layout.xaxis?.gridcolor).not.toBe('');
  }, 20_000);

  it('falls back from scattergl to scatter in the real renderer without WebGL', async () => {
    // Chromium's native GPU qualification is separate. jsdom has no WebGL
    // context, so this exercises the actual renderer's SVG fallback.
    const spectrum = power.averaged;
    const matrix = dynamical.data;
    const { container } = render(
      <PlotlyChart data={[
        { x: spectrum.freq, y: spectrum.power, type: 'scattergl', mode: 'lines' },
        { x: matrix.time, y: matrix.freq, z: matrix.dyn_ps, type: 'heatmap', xaxis: 'x2', yaxis: 'y2' },
      ]} layout={{ grid: { rows: 1, columns: 2, pattern: 'independent' } }} />
    );
    const graph = await renderedPlot(container);
    expect(graph.data.map(trace => trace.type)).toEqual(['scatter', 'heatmap']);
    expect(graph.data[0]).toMatchObject({ x: spectrum.freq, y: spectrum.power });
    expect(graph.data[1]).toMatchObject({ x: matrix.time, y: matrix.freq, z: matrix.dyn_ps });
  }, 20_000);
});
