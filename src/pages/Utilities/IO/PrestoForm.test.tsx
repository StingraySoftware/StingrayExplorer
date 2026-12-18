import { expect, it } from 'vitest';
import { observation } from './PrestoForm';

const valid = { target: 'Example A', ra_deg: '0', dec_deg: '-90', energy_min: '0', energy_max: '5.2', diameter_arcsec: '10' };

it('retains equatorial boundary values and fractional energies', () => {
  expect(observation(valid)).toEqual({ target: 'Example A', ra_deg: 0, dec_deg: -90, energy_min: 0, energy_max: 5.2, diameter_arcsec: 10 });
});

it('refuses incomplete fields, injected header lines and invalid bands', () => {
  for (const bad of [{ ra_deg: '' }, { dec_deg: '91' }, { ra_deg: '360' }, { target: 'x\ny' },
    { target: '=' }, { energy_max: '0' }, { energy_min: '6' }, { diameter_arcsec: '-1' },
    { diameter_arcsec: '0x10' }, { dec_deg: 'NaN' }]) {
    expect(observation({ ...valid, ...bad })).toBeNull();
  }
});
