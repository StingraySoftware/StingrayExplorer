import { expect, it } from 'vitest';
import capture from '@/test/rxteGtiPeriodogram.json';
import { powerTraces } from './GtiPeriodogram';

it('keeps a zero measured power and breaks the retained line across window flags', () => {
  // Measured RXTE M82 photons in [8,12) and [28,32), binned at 1 s.
  const data = capture.mixed.data;
  const power = data.power;
  expect(power[5]).toBe(0);
  expect(power[8]).toBeGreaterThan(0);
  expect(data.retained).toEqual([false, false, true, false, false, true, false, false, true, false, false]);
  const traces = powerTraces(data);
  expect(traces[0]).toMatchObject({ x: data.freq, y: [null, null, power[2], null, null, 0, null, null, power[8], null, null], connectgaps: false });
  expect(traces[1]).toMatchObject({ x: data.freq, y: [power[0], power[1], null, power[3], power[4], null, power[6], power[7], null, power[9], power[10]], mode: 'markers' });
});

it('keeps every measured power visible when all frequencies are flagged', () => {
  // A second measured M82 selection [0,1), [2,3), [4,5) flags both frequencies.
  const data = capture.all_flagged.data;
  expect(data.retained).toEqual([false, false]);
  expect(data.power.every(value => value > 0)).toBe(true);
  const traces = powerTraces(data);
  expect(traces[0]).toMatchObject({ x: data.freq, y: [null, null] });
  expect(traces[1]).toMatchObject({ x: data.freq, y: data.power });
});
