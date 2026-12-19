import { expect, it } from 'vitest';
import { scanInputs, scanMap } from './PulsarScan';
import observed from '@/test/rxteScan.json';

it('keeps exact epochs only for acceleration and rejects invalid grids', () => {
  const value = observed.acceleration.epoch;
  expect(value).toBe('503797844.7161176204681396484375');
  expect(scanInputs('acceleration', '-25', '25', '11', '', value)?.reference_time).toBe(value);
  expect(scanInputs('transient', '', '', '', '0.5', value)).toEqual({ window_s: .5 });
  expect(scanInputs('transient', '', '', '', '0', '')).toBeNull();
  expect(scanInputs('acceleration', '0', '0', '11', '', '')).toBeNull();
  expect(scanInputs('acceleration', '-1', '1', '257', '', '')).toBeNull();
});

it('preserves empty transient windows and the sign of acceleration rows', () => {
  // Captured by tests.check_rxte_scan after direct and independent replay.
  const { transient, acceleration } = observed;
  const times = transient.windows.map(([a, b]): [string, string] => [a, b]);
  const quiet = scanMap({ ...transient, windows: times });
  expect(quiet.x).toEqual(transient.freq.slice(0, 5));
  expect(quiet.y).toEqual([1, 2, 3]);
  expect(quiet.z[0]).toEqual(transient.statistic.slice(0, 5));
  expect(quiet.z[1]).toEqual([null, null, null, null, null]);
  expect(quiet.z[2]).toEqual(transient.statistic.slice(10));
  const moving = scanMap({ ...acceleration, windows: [] });
  expect(moving.x).toEqual(quiet.x);
  expect(moving.y).toEqual(acceleration.acceleration.filter((_, i) => i % 5 === 0));
  expect(moving.y[0]).toBeLessThan(0);
  expect(moving.y[4]).toBe(37474.05725);
  expect(moving.z[4][2]).toBe(Math.max(...acceleration.statistic));
});
