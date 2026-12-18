import { expect, it } from 'vitest';
import { plotSeries } from './plotSeries';

it('breaks lines across a gap without dropping counts or splitting strided data', () => {
  const time = [0, 0.1, 0.2, 0.4, 0.5].map(t => 580000000 + t);
  const input = { name: 'series', dt: 0.05, time, counts: [1, 2, 3, 4, 5], n_bins: 10, plot_stride: 2 };
  const display = plotSeries(input);
  expect(display.y).toEqual([1, 2, 3, null, 4, 5]);
  expect(display.x.filter((_, i) => display.y[i] !== null)).toEqual(time);
  expect(input.counts).toEqual([1, 2, 3, 4, 5]);
});
