import { describe, expect, it } from 'vitest';
import { componentDefinition, continua, counts, requiresPositive } from './psdComponents';

describe('PSD component builder', () => {
  it('uses the three historical IDs and 17 additional models without expressions', () => {
    const models = continua.flatMap(({ code }) => counts.map((count) => componentDefinition(code, count)!));
    expect(new Set(models.map((row) => row.value)).size).toBe(20);
    expect(componentDefinition('flat', 0)?.value).toBe('constant');
    expect(componentDefinition('power', 0)?.value).toBe('power_law_constant');
    expect(componentDefinition('power', 1)?.value).toBe('power_law_lorentzian_constant');
    expect(componentDefinition('bend', 4)?.names).toHaveLength(17);
    expect(componentDefinition('cutoff', 0)?.names).toEqual(['noise', 'continuum_amplitude', 'continuum_index', 'cutoff_frequency']);
    expect(componentDefinition('flat', 2)?.names).toEqual(['noise', 'lorentzian_amplitude', 'lorentzian_frequency', 'lorentzian_fwhm', 'lorentzian_2_amplitude', 'lorentzian_2_frequency', 'lorentzian_2_fwhm']);
  });

  it('refuses unknown restored selections and requires positive scale parameters', () => {
    expect(componentDefinition('power', 5 as never)).toBeUndefined();
    expect(componentDefinition('flat_1' as never, 0)).toBeUndefined();
    expect(componentDefinition('bend', 4)?.names.filter(requiresPositive)).toEqual([
      'noise', 'bend_frequency', 'lorentzian_fwhm', 'lorentzian_2_fwhm', 'lorentzian_3_fwhm', 'lorentzian_4_fwhm',
    ]);
    expect(requiresPositive('cutoff_frequency')).toBe(true);
  });
});
