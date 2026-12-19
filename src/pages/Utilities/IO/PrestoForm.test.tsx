import { expect, it } from 'vitest';
import { observation } from './PrestoForm';

// The measured RXTE PCA M82_ULX direction and the documented 2–8 keV
// PRESTO selection with the nominal one-degree PCA field diameter.
const valid = {
  target: 'M82_ULX', ra_deg: '148.958375', dec_deg: '69.679444',
  energy_min: '2', energy_max: '8', diameter_arcsec: '3600',
};

it('preserves the actual M82 PRESTO observation fields', () => {
  expect(observation(valid)).toEqual({
    target: 'M82_ULX', ra_deg: 148.958375, dec_deg: 69.679444,
    energy_min: 2, energy_max: 8, diameter_arcsec: 3600,
  });
});

it('retains syntactically valid equatorial boundary and fractional parser inputs', () => {
  // Explicit form validation limits, independent of any observation.
  expect(observation({ ...valid, ra_deg: '0', dec_deg: '-90', energy_min: '0', energy_max: '5.2' })).toEqual({
    target: 'M82_ULX', ra_deg: 0, dec_deg: -90, energy_min: 0, energy_max: 5.2, diameter_arcsec: 3600,
  });
});

it('refuses incomplete fields, injected header lines and invalid bands', () => {
  for (const bad of [{ ra_deg: '' }, { dec_deg: '91' }, { ra_deg: '360' }, { target: 'x\ny' },
    { target: '=' }, { energy_max: '0' }, { energy_min: '9' }, { diameter_arcsec: '-1' },
    { diameter_arcsec: '0x10' }, { dec_deg: 'NaN' }]) {
    expect(observation({ ...valid, ...bad })).toBeNull();
  }
});
