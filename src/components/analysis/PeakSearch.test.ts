import { expect, it } from 'vitest';
import { spectra } from '@/test/rxteSpectrumViews.json';
import { frequencyLabel, rebinRestriction } from '@/utils/frequencyBinning';
import { peakSearchDraft } from './PeakSearch';

const { base, selected, curve, log, converted } = spectra;
const peak = base.freq[base.power.indexOf(Math.max(...base.power))];

it('keeps the original frequency and never expands a filtered observation to all photons', () => {
  const draft = peakSearchDraft(base, peak);
  const event = base.inputs[0];
  expect(draft?.selectedSource).toBe(JSON.stringify([event.name, event.dataset_id]));
  expect(Number(draft?.frequency)).toBe(peak);
  expect(Number(draft?.frequencyMax) - Number(draft?.frequencyMin)).toBeCloseTo(base.df, 14);
  expect(peakSearchDraft(selected, selected.freq[1])).toBeNull();
  expect(peakSearchDraft(curve, curve.freq[1])).toBeNull();
  expect(frequencyLabel(base)).toBe('df = 0.0102 Hz');
  expect(rebinRestriction(base)).toBeNull();
  expect(peakSearchDraft(base, 0)).toBeNull();
});

it('refuses logarithmic bins with a scalar parent df, including after renormalization', () => {
  for (const spectrum of [log, converted]) {
    expect(spectrum.df).toBe(base.df);
    expect(peakSearchDraft(spectrum, spectrum.freq[4])).toBeNull();
    expect(frequencyLabel(spectrum)).toBe('Variable frequency bin widths');
    expect(rebinRestriction(spectrum)).toMatch(/frequency weights/);
    const { frequency_bin_width: widths, ...legacy } = spectrum;
    expect(widths).toHaveLength(spectrum.n_freq);
    expect(peakSearchDraft(legacy, spectrum.freq[4])).toBeNull();
    expect(frequencyLabel(legacy)).toBe('Variable frequency bin widths');
    expect(rebinRestriction(legacy)).toMatch(/uniformly rebinned parent/);
    expect(peakSearchDraft({ ...legacy, df: widths }, spectrum.freq[4])).toBeNull();
  }
});
