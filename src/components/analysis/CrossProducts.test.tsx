import { expect, it } from 'vitest';
import { peakSummary } from './CrossProducts';

const example = {
  freq: [1, 2, 3], cospectrum: [-30, 3, 10], n_trials: 3, n_segments: 1,
  significant: [false, false, true], alpha: 0.01, warnings: [], parent_result_id: 'pair',
  log10_p_local: [-0.0001, -1.6, -4.64], log10_p_bonferroni: [0, -1.12, -4.16],
};

it('ranks the positive cospectral tail independently of the largest absolute value', () => {
  expect(peakSummary(example)).toEqual({ count: 1, frequency: 3, local: -4.64, adjusted: -4.16 });
});

it('retains the strongest local bin even when all corrected probabilities saturate at one', () => {
  const values = { ...example, significant: [false, false, false], log10_p_local: [-0.01, -0.3, -0.2],
    log10_p_bonferroni: [0, 0, 0] };
  expect(peakSummary(values)).toEqual({ count: 0, frequency: 2, local: -0.3, adjusted: 0 });
});
