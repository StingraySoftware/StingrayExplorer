import type { PowerSpectrumData } from '@/api/spectrumApi';

function isLogRebin(record: unknown): boolean {
  if (!record || typeof record !== 'object' || !('operation' in record) ||
    record.operation !== 'rebin_spectrum' || !('parameters' in record)) return false;
  const parameters = record.parameters;
  return !!parameters && typeof parameters === 'object' &&
    'log' in parameters && parameters.log === true;
}

/** Older saved logarithmic spectra retain a scalar parent df. */
export function hasVariableBins(spectrum: PowerSpectrumData): boolean {
  if (Array.isArray(spectrum.df) || spectrum.frequency_bin_width || isLogRebin(spectrum)) return true;
  let record: unknown = spectrum.provenance;
  while (record && typeof record === 'object') {
    if (isLogRebin(record)) return true;
    record = 'parent_provenance' in record ? record.parent_provenance : null;
  }
  return false;
}

export function frequencyLabel(
  spectrum: PowerSpectrumData,
  inputs?: Readonly<Record<string, unknown>> | null
): string | null {
  if (hasVariableBins(spectrum) ||
    (inputs?.operation === 'rebin_spectrum' && inputs.log === true)) {
    return 'Variable frequency bin widths';
  }
  return typeof spectrum.df === 'number' ? `df = ${spectrum.df.toPrecision(3)} Hz` : null;
}
