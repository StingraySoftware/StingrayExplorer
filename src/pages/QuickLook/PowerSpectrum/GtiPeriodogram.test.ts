import { expect, it } from 'vitest';
import { powerTraces } from './GtiPeriodogram';

it('keeps a zero power and breaks the retained line across window flags', () => {
  const traces = powerTraces({ freq: [1, 2, 3], power: [0, 4, 6], retained: [true, false, true] });
  expect(traces[0]).toMatchObject({ x: [1, 2, 3], y: [0, null, 6], connectgaps: false });
  expect(traces[1]).toMatchObject({ x: [1, 2, 3], y: [null, 4, null], mode: 'markers' });
});

it('keeps every measured power visible when all frequencies are flagged', () => {
  const traces = powerTraces({ freq: [1, 2], power: [4, 7], retained: [false, false] });
  expect(traces[0]).toMatchObject({ y: [null, null] });
  expect(traces[1]).toMatchObject({ y: [4, 7] });
});
