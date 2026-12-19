// @vitest-environment node
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { expect, it } from 'vitest';
import type { PSDAssessmentView } from '@/api/assessmentApi';
import snapshot from '@/test/rxteAssessment.json';
import PSDAssessmentResults from './PSDAssessmentResults';

it('labels twice the RXTE log-likelihood gain and the averaged outlier scale', () => {
  // Captured by tests.check_rxte_assessment from the saved desktop and JSON exports.
  const { result, resultIdentity, resultInputs, warnings } = snapshot.assessment;
  const { observed, m, power } = result;
  const interval = (bounds: number[]): [number, number] => {
    expect(bounds).toHaveLength(2);
    return [bounds[0], bounds[1]];
  };
  const { lrt, highest_outlier } = result.tail;
  const view = {
    ...result,
    tail: {
      lrt: { ...lrt, interval: interval(lrt.interval) },
      highest_outlier: { ...highest_outlier, interval: interval(highest_outlier.interval) },
    },
  } as PSDAssessmentView;
  const gain = snapshot.comparison.delta_log_likelihood[1];
  expect(observed.lrt).toBeCloseTo(2 * gain, 8);
  const ratio = power.map((p, i) => 2 * m * p / observed.null_fit.model_power[i]);
  expect(observed.highest_outlier).toBeCloseTo(Math.max(...ratio), 10);
  const html = renderToStaticMarkup(<MemoryRouter>
    <PSDAssessmentResults result={view} inputs={resultInputs}
      currentInputs={resultInputs} identity={resultIdentity} warnings={warnings}
      status="current" latestRequestCancelled={false} />
  </MemoryRouter>);
  expect(html.includes('2 × Δ log likelihood')).toBe(true);
  expect(html.includes('2 × 12 × power / fitted continuum')).toBe(true);
  expect(html.includes(observed.lrt.toPrecision(6))).toBe(true);
  expect(html.includes(observed.highest_outlier.toPrecision(6))).toBe(true);
  expect(html.includes('Complete conditional calibration')).toBe(true);
});
