import type { PSDModelPreset } from '@/api/modelingApi';

export const continua = [
  { code: 'flat', label: 'Constant noise only', formula: 'A constant noise level under the peaks.' },
  { code: 'power', label: 'Power law', formula: 'A × f⁻ᵅ with amplitude A at 1 Hz.' },
  { code: 'bend', label: 'Bending power law', formula: 'A × f⁻ᵅ × ((b + 1) / (b + f))ˢ. The bend b is in Hz. The slope changes from α to α + s.' },
  { code: 'cutoff', label: 'Power law with exponential cutoff', formula: 'A × f⁻ᵅ × exp(−f / c). The amplitude A is defined at 1 Hz before attenuation. The cutoff c is in Hz.' },
] as const;
export type Continuum = typeof continua[number]['code'];
export const counts = [0, 1, 2, 3, 4] as const;
export type Count = typeof counts[number];
export const peakPrefix = (index: number) => index === 1 ? 'lorentzian' : 'lorentzian_' + index;
export interface ParameterDefinition { name: string; label: string; value: string; lower: string; upper: string }

const shapeParameters: ParameterDefinition[] = [
  { name: 'bend_frequency', label: 'Bend frequency (Hz)', value: '1', lower: '1e-9', upper: '1e6' },
  { name: 'steepening', label: 'Index increase', value: '1', lower: '0', upper: '10' },
  { name: 'cutoff_frequency', label: 'Cutoff frequency (Hz)', value: '10', lower: '1e-9', upper: '1e6' },
];

export function builderParameters(base: ParameterDefinition[]) {
  const peak = base.filter((row) => row.name.startsWith('lorentzian_'));
  return [
    ...base.filter((row) => !row.name.startsWith('lorentzian_')),
    ...shapeParameters,
    ...counts.slice(1).flatMap((i) => peak.map((row) => ({
      ...row,
      name: row.name.replace('lorentzian', peakPrefix(i)),
      label: row.label.replace('Lorentzian', 'Lorentzian ' + i),
      value: row.name.endsWith('_frequency') ? String(i) : row.value,
    }))),
  ];
}

export function componentModel(code: Continuum, count: Count): PSDModelPreset {
  if (code === 'flat' && !count) return 'constant';
  if (code === 'power' && !count) return 'power_law_constant';
  if (code === 'power' && count === 1) return 'power_law_lorentzian_constant';
  return `components_${code}_${count}`;
}

export function componentDefinition(code: Continuum, count: Count) {
  const shape = continua.find((item) => item.code === code);
  if (!shape || !counts.includes(count)) return undefined;
  const names = ['noise'];
  if (code !== 'flat') names.push('continuum_amplitude', 'continuum_index');
  if (code === 'bend') names.push('bend_frequency', 'steepening');
  if (code === 'cutoff') names.push('cutoff_frequency');
  for (let i = 1; i <= count; i++) {
    for (const field of ['amplitude', 'frequency', 'fwhm']) names.push(peakPrefix(i) + '_' + field);
  }
  return { names, value: componentModel(code, count), label: shape.label + ' + ' + count + (count === 1 ? ' peak' : ' peaks') };
}

export const requiresPositive = (name: string) => ['noise', 'bend_frequency', 'cutoff_frequency'].includes(name) || name.endsWith('_fwhm');
export function extraLabel(name: string) {
  const shape = shapeParameters.find((row) => row.name === name);
  if (shape) return shape.label;
  const peak = /^lorentzian_([2-4])_(amplitude|frequency|fwhm)$/.exec(name);
  if (peak) return 'Lorentzian ' + peak[1] + ' ' + (peak[2] === 'amplitude' ? 'peak height' : peak[2] === 'frequency' ? 'centroid (Hz)' : 'FWHM (Hz)');
  return name;
}
