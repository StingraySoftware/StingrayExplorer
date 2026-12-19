import { covarianceTraces } from './ComplexCovariance';
import { expect, it } from 'vitest';
import { peakSummary } from './CrossProducts';
import capture from '@/test/rxteCrossProductViews.json';

// The captured values and uncertainties are independently verified from
// the original RXTE M82 arrivals by tests.test_rxte_cross_product_views.
it('ranks the positive cospectral tail independently of the largest absolute value', () => {
  const values = capture.significant;
  expect(Math.abs(Math.min(...values.cospectrum))).toBeGreaterThan(Math.max(...values.cospectrum));
  expect(peakSummary(values)).toEqual({ count: 1, frequency: 1.5,
    local: values.log10_p_local[2], adjusted: values.log10_p_bonferroni[2] });
});

it('retains the strongest local bin even when all corrected probabilities saturate at one', () => {
  const values = capture.saturated;
  expect(values.log10_p_bonferroni).toEqual([0, 0, 0]);
  expect(peakSummary(values)).toEqual({ count: 0, frequency: 3,
    local: values.log10_p_local[2], adjusted: 0 });
});

it('preserves signed covariance components and gaps with separate errors', () => {
  const data = capture.covariance;
  const traces = covarianceTraces(data);
  for (const [index, part] of (['real', 'imag'] as const).entries()) {
    const values = data[`covariance_${part}`];
    const measured = values.filter((v): v is number => v !== null);
    expect(Math.max(...measured)).toBeGreaterThan(0);
    expect(Math.min(...measured)).toBeLessThan(0);
    expect(values).toContain(null);
    expect(traces[index]).toMatchObject({ x: data.freq, y: values,
      error_y: { array: data[`error_${part}`].map(value => value ?? NaN) } });
  }
  expect(data.error_real).not.toEqual(data.error_imag);
});
