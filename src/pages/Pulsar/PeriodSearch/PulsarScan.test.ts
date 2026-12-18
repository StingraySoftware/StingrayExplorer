import { expect, it } from 'vitest';
import { scanInputs, scanMap } from './PulsarScan';

it('keeps exact epochs only for acceleration and rejects invalid grids', () => {
  const value = '300000000.0000000001';
  expect(scanInputs('acceleration', '-25', '25', '11', '', value)?.reference_time).toBe(value);
  expect(scanInputs('transient', '', '', '', '0.5', value)).toEqual({ window_s: .5 });
  expect(scanInputs('transient', '', '', '', '0', '')).toBeNull();
  expect(scanInputs('acceleration', '0', '0', '11', '', '')).toBeNull();
  expect(scanInputs('acceleration', '-1', '1', '257', '', '')).toBeNull();
});

it('preserves empty transient windows and the sign of acceleration rows', () => {
  const grid = { freq: [1,2,1,2], row: [0,0,1,1], statistic: [null,null,3,7], windows: [] };
  expect(scanMap(grid)).toEqual({ x: [1,2], y: [1,2], z: [[null,null],[3,7]] });
  expect(scanMap({ ...grid, acceleration: [-5,-5,5,5] }).y).toEqual([-5,5]);
});
