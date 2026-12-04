import { parseNumber } from './numbers';

/** Text fields of one half-open [low, high) band, as the page holds them. */
export interface BandInput {
  low: string;
  high: string;
}

/** Soft (denominator) and hard (numerator) bands of one colour. */
export interface ColorInput {
  soft: BandInput;
  hard: BandInput;
}

export const DEFAULT_COLOR1: ColorInput = {
  soft: { low: '0.5', high: '2' },
  hard: { low: '2', high: '4' },
};
export const DEFAULT_COLOR2: ColorInput = {
  soft: { low: '4', high: '6' },
  hard: { low: '6', high: '10' },
};
export const DEFAULT_INTENSITY: BandInput = { low: '0.5', high: '10' };

/** A parsed band, or the reason it is invalid. */
export function parseBand(
  band: BandInput,
  label: string,
  unit: 'keV' | 'PI'
): { band: [number, number] | null; error: string | null } {
  const low = parseNumber(band.low);
  const high = parseNumber(band.high);
  if (low === null || high === null) {
    return { band: null, error: `${label}: enter a lower and upper edge` };
  }
  if (low < 0) return { band: null, error: `${label}: edges cannot be negative` };
  if (unit === 'PI' && (!Number.isInteger(low) || !Number.isInteger(high))) {
    return { band: null, error: `${label}: PI channels are whole numbers` };
  }
  if (!(low < high)) {
    return { band: null, error: `${label}: the lower edge must be below the upper edge` };
  }
  return { band: [low, high], error: null };
}

/** "(2–4 keV)/(0.5–2 keV)": hard-band counts over soft-band counts. */
export function colorLabel(
  soft: [number, number],
  hard: [number, number],
  unit: 'keV' | 'PI'
): string {
  return `(${hard[0]}–${hard[1]} ${unit})/(${soft[0]}–${soft[1]} ${unit})`;
}
