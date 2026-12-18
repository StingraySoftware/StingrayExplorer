import { expect, it } from 'vitest';
import { binaryOrbit, skyPosition } from './TimingCorrections';

it('requires explicit ICRS coordinates, including zero and either pole', () => {
  expect(skyPosition('0', '-90')).toEqual({ ra_deg: 0, dec_deg: -90 });
  expect(skyPosition('359.999', '90')).toBeTruthy();
  for (const [ra, dec] of [['', '0'], ['0x10', '1'], ['360', '0'], ['4', '-90.01']]) {
    expect(skyPosition(ra, dec)).toBeNull();
  }
});

it('preserves the periastron epoch verbatim and enforces a monotonic orbital clock', () => {
  const epoch = '300000000.000000001';
  expect(binaryOrbit('1', '100', epoch, '.3', '0')?.periastron_s).toBe(epoch);
  for (const [axis, period, time, e, omega] of [['1', '10', '0', '.5', '30'],
    ['1', '100', '', '0', '0'], ['0', '100', '0', '0', '0'], ['1', '100', '0', '0', '360']]) {
    expect(binaryOrbit(axis, period, time, e, omega)).toBeNull();
  }
});
