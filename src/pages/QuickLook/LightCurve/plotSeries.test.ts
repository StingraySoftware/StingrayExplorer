import { expect, it } from 'vitest';
import { cut, full, stride } from '@/test/rxtePlotSeries.json';
import { plotSeries } from './plotSeries';

it('breaks lines across a gap without dropping counts or splitting strided data', () => {
  const display = plotSeries(cut);
  expect(display.y).toEqual([5, 8, 5, null, 3, 1]);
  expect(display.x.filter((_, i) => display.y[i] !== null)).toEqual(cut.time);
  expect(cut.counts).toEqual([5, 8, 5, 3, 1]);
});

it('leaves a gap at a rejected RXTE exposure while preserving the original grid', () => {
  const display = plotSeries(full);
  expect(display.x).toEqual(full.time);
  expect(display.y).toEqual([13, 17, 46, 26, 15, null, 21, 24, 16, 21, 20, 8]);
  expect(full.counts[5]).toBe(0);
});

it('breaks the trace when the rejected exposure lies between strided points', () => {
  const display = plotSeries(stride);
  expect(display.y).toEqual([13, 46, 15, null, 21, 16, 20]);
  expect(display.x.filter((_, i) => display.y[i] !== null)).toEqual(stride.time);
});
