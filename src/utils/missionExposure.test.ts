import { expect, it } from 'vitest';
import { parseIntervals, selectionExposure } from './eventSelection';

it('retains the first ten Crab photons as a nonzero interval in the selection preview', () => {
  // AstroSat C07_014T01_9000005314, TIME[0] and TIME[10]. The OGIP
  // loader and half-open selection are checked in test_event_selection.py.
  const parsed = parseIntervals('399101682.29276115, 399101682.3129611', 'Time intervals');
  const [start, stop] = parsed.intervals![0];
  expect(stop - start).toBe(0.020199954509735107);
  expect(selectionExposure(stop - start)).toBe('0.02020');
});

it('keeps the existing full-interval display for the M82 GoodXenon GTI intersection', () => {
  expect(selectionExposure(503797943.72047234 - 503797844.7161176)).toBe('99.0');
});
