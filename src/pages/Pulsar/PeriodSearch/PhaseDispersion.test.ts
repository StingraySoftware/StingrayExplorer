import { expect, it } from 'vitest';
import { dispersionGrid } from './PhaseDispersion';

it('admits a positive dispersion grid within the backend limits', () => {
  expect(dispersionGrid('1e-3', '.1', '8192', '256')).toEqual({
    frequency_min: .001, frequency_max: .1, frequency_count: 8192, nbin: 256,
  });
  expect(dispersionGrid('1', '1', '2', '2')).toBeNull();
  expect(dispersionGrid('0', '1', '2', '2')).toBeNull();
  expect(dispersionGrid('1', '0x10', '2', '2')).toBeNull();
  expect(dispersionGrid('1', '2', '8193', '2')).toBeNull();
  expect(dispersionGrid('1', '2', '2', '257')).toBeNull();
});
