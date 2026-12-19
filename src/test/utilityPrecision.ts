import timing from './rxteTiming.json';
import bispectrum from './rxteBispectrum.json';

// Actual phases measured from RXTE M82. A direction reversal of an observed
// zero bispectral phase provides a signed-zero formatting edge without
// fabricating any measured spectral array or rounding the nonzero values.
const measuredZero = bispectrum.data.bispec_phase.flat().find(value => value === 0);
if (measuredZero === undefined) throw new Error('Expected the observed zero bispectral phase');

export const phasePrecisionRows = [
  { source: 'Cross-spectrum', value: timing.lags.data.phase_lags[0] },
  { source: 'Bispectrum', value: bispectrum.data.bispec_phase[8][0] },
  { source: 'Reversed zero phase', value: -measuredZero },
];
export const phasePrecisionColumns = [
  { key: 'source', label: 'Measurement' },
  { key: 'value', label: 'Phase', unit: 'rad' },
];
