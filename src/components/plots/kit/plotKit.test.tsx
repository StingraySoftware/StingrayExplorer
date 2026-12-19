import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderedPlot } from '@/test/plotlyGraph';
import timing from '@/test/rxteTiming.json';
import dynamical from '@/test/rxteDynamicalGaps.json';
import pulsar from '@/test/nustarPulsar.json';
import corner from '@/test/rxteCornerSamples.json';
import SpectrumPlot from './SpectrumPlot';
import Image2DPlot from './Image2DPlot';
import PulseProfilePlot from './PulseProfilePlot';
import CornerPlot from './CornerPlot';

describe('plot kit with measured observations', () => {
  it('draws the measured intrinsic and raw coherence spectra on log axes with unavailable errors', async () => {
    const measured = timing.intrinsic.data;
    expect(measured.intrinsic_coherence).toContain(null);
    expect(measured.intrinsic_coherence_err).toContain(null);
    const { container } = render(<SpectrumPlot series={[
      { name: 'Intrinsic coherence', freq: measured.freq, power: measured.intrinsic_coherence, error: measured.intrinsic_coherence_err },
      { name: 'Raw coherence', freq: measured.freq, power: measured.coherence },
    ]} yTitle="Coherence" />);
    const graph = await renderedPlot(container);
    expect(graph.layout.xaxis?.type).toBe('log');
    expect(graph.layout.yaxis?.type).toBe('log');
    expect(graph.data[0]).toMatchObject({ x: measured.freq, y: measured.intrinsic_coherence,
      error_y: { array: measured.intrinsic_coherence_err.map(value => value ?? 0) } });
    expect(graph.data[1]).not.toHaveProperty('error_y');
    expect(graph.layout.showlegend).toBe(true);
  }, 20_000);

  it('draws actual signed RXTE time lags on linear axes', async () => {
    const lag = timing.lags.data;
    const { container } = render(<SpectrumPlot series={[{ freq: lag.freq, power: lag.time_lags, error: lag.time_lags_err }]}
      logX={false} logY={false} yTitle="Lag (s)" />);
    const graph = await renderedPlot(container);
    expect(graph.layout.xaxis?.type).toBe('linear');
    expect(graph.layout.yaxis?.title).toMatchObject({ text: 'Lag (s)' });
    expect(graph.data[0]).toMatchObject({ x: lag.freq, y: lag.time_lags,
      error_y: { array: lag.time_lags_err.map(value => value ?? 0) } });
  }, 20_000);

  it('draws a measured RXTE dynamical spectrum with real gaps and a log colour scale', async () => {
    const measured = dynamical.legacy;
    expect(measured.dyn_ps.flat()).toContain(0);
    expect(measured.dyn_ps.flat()).toContain(null);
    const { container } = render(<Image2DPlot x={measured.time} y={measured.freq} z={measured.dyn_ps}
      logZ xTitle="Time (s)" yTitle="Frequency (Hz)" zTitle="Power" />);
    const graph = await renderedPlot(container);
    expect(graph.data[0]).toMatchObject({ type: 'heatmap', x: measured.time, y: measured.freq,
      z: measured.dyn_ps.map(row => row.map(value => value !== null && value > 0 ? Math.log10(value) : null)),
      colorbar: { title: { text: 'log10 Power' } } });
  }, 20_000);

  it('repeats the actual NuSTAR folded photon-count profile over two cycles with Poisson errors', async () => {
    const { phase_centers, counts } = pulsar.fold.arrays;
    const { container } = render(<PulseProfilePlot phase={phase_centers} counts={counts} />);
    const graph = await renderedPlot(container);
    expect(graph.data[0]).toMatchObject({ x: [...phase_centers, ...phase_centers.map(value => value + 1)],
      y: [...counts, ...counts], error_y: { array: [...counts, ...counts].map(value => Math.sqrt(value)) } });
    expect(graph.layout.xaxis?.range).toEqual([0, 2]);
  }, 20_000);

  it('lays out the three selected parameters of the measured RXTE posterior with diagonal histograms', async () => {
    expect(corner.samples).toHaveLength(50);
    expect(corner.labels).toHaveLength(3);
    const { container } = render(<CornerPlot samples={corner.samples} labels={corner.labels} />);
    const graph = await renderedPlot(container);
    expect(graph.data).toHaveLength(6);
    expect(graph.data.filter(trace => trace.type === 'histogram')).toHaveLength(3);
    expect(graph.data[1]).toMatchObject({ type: 'histogram2dcontour',
      x: corner.samples.map(row => row[0]), y: corner.samples.map(row => row[1]) });
    expect(graph.layout.xaxis6?.title).toMatchObject({ text: corner.labels[2] });
  }, 20_000);
});
