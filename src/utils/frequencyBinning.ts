import type { PowerSpectrumData } from '@/api/spectrumApi';

/** Older project views may have no units. Never infer them from an edited form. */
export function powerAxisTitle(spectrum: PowerSpectrumData, label = 'Power'): string {
  const unit = spectrum.metadata?.units?.power;
  return typeof unit === 'string' && unit ? `${label} (${unit})` : label;
}

function isLogRebin(record: unknown): boolean {
  if (!record || typeof record !== 'object' || !('operation' in record) ||
    record.operation !== 'rebin_spectrum' || !('parameters' in record)) return false;
  const parameters = record.parameters;
  return !!parameters && typeof parameters === 'object' &&
    'log' in parameters && parameters.log === true;
}

/** Older saved logarithmic spectra retain a scalar parent df. */
function hasLogHistory(spectrum: PowerSpectrumData): boolean {
  if (isLogRebin(spectrum)) return true;
  let record: unknown = spectrum.provenance;
  while (record && typeof record === 'object') {
    if (isLogRebin(record)) return true;
    record = 'parent_provenance' in record ? record.parent_provenance : null;
  }
  return false;
}

export function hasVariableBins(spectrum: PowerSpectrumData): boolean {
  return Array.isArray(spectrum.df) || !!spectrum.frequency_bin_width || hasLogHistory(spectrum);
}

/** Match SpectrumService.rebin_spectrum, including uniform legacy arrays. */
export function rebinRestriction(
  spectrum: PowerSpectrumData | null,
  inputs?: Readonly<Record<string, unknown>> | null
): string | null {
  if (!spectrum) return null;
  const widths = spectrum.frequency_bin_width ?? (Array.isArray(spectrum.df) ? spectrum.df : null);
  if (hasLogHistory(spectrum) || (inputs?.operation === 'rebin_spectrum' && inputs.log === true) ||
    (widths && widths.some(width => Math.abs(width - widths[0]) > 1e-7 * widths[0]))) {
    return 'Further rebinning would lose frequency weights. Start from the original spectrum or a uniformly rebinned parent.';
  }
  return null;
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
