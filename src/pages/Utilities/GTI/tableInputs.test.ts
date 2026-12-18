import { expect, it } from 'vitest';
import { edgeFilter, thresholds } from './tableInputs';

it('accepts zero, one-sided thresholds and negative rates', () => {
  expect(thresholds('0', '')).toEqual({ minimum: 0 });
  expect(thresholds('', '-2e1')).toEqual({ maximum: -20 });
  expect(thresholds('-1', '0')).toEqual({ minimum: -1, maximum: 0 });
});

it('refuses empty, inverted and non-finite thresholds', () => {
  for (const [low, high] of [['', ''], ['3', '3'], ['4', '2'], ['x', '2'], ['1e400', '']]) {
    expect(thresholds(low, high)).toBeNull();
  }
});

it('keeps start and stop trims separate from minimum duration', () => {
  expect(edgeFilter('0', '0.5', '3')).toEqual({ trim_start_s: 0, trim_stop_s: .5, min_duration_s: 3 });
  expect(edgeFilter('0', '-1', '0')).toBeNull();
  expect(edgeFilter('', '0', '0')).toBeNull();
});
