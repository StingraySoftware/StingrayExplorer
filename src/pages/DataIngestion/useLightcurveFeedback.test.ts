import { act, renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import imports from '@/test/rxteRateImports.json';
import { useLightcurveFeedback } from './useLightcurveFeedback';

// Native tests.test_rxte_rate_bands --project --capture, three imports of the same
// PHA >= 64 selection. The first HDU uses an explicit energy band.
const [bands, hard, half] = imports;
const loaded = {
  severity: 'success' as const,
  message: "Loaded light curve 'm82bands' from m82bands.lc (100 bins of 0.5 s)",
  warnings: bands.warnings,
};

it('keeps exposure warnings with the submitted RXTE table, band and name', () => {
  const { result, rerender } = renderHook(useLightcurveFeedback, { initialProps: bands.selection });
  act(() => result.current.submitted(loaded));
  expect(result.current.outcome?.warnings).toContainEqual(expect.stringMatching(/1 bin failed/));
  rerender({ ...bands.selection, output_name: hard.selection.output_name });
  expect(result.current.outcome).toBeNull();
  rerender({ ...hard.selection, output_name: bands.selection.output_name });
  expect(result.current.outcome).toBeNull();
  rerender(bands.selection);
  expect(result.current.outcome).toEqual(loaded);
  act(() => result.current.clear());
  expect(result.current.outcome).toBeNull();
});

it('does not attach a late result to the newly selected table', () => {
  const { result, rerender } = renderHook(useLightcurveFeedback, { initialProps: bands.selection });
  const submitted = result.current.submitted;
  expect(result.current.outcome).toBeNull();
  rerender(hard.selection);
  act(() => submitted(loaded));
  expect(result.current.outcome).toBeNull();
  rerender(bands.selection);
  expect(result.current.outcome).toEqual(loaded);
});

it('separates different thresholds on the same table even before renaming', () => {
  const { result, rerender } = renderHook(useLightcurveFeedback, { initialProps: hard.selection });
  act(() => result.current.submitted({
    severity: 'success',
    message: "Loaded light curve 'm82hard' from m82bands.lc (100 bins of 0.5 s)",
    warnings: hard.warnings,
  }));
  expect(result.current.outcome?.warnings).toContainEqual(expect.stringMatching(/1 bin failed/));
  rerender({ ...hard.selection, fracexp_limit: half.selection.fracexp_limit });
  expect(result.current.outcome).toBeNull();
  expect(half.warnings).not.toContainEqual(expect.stringMatching(/failed exposure/));
});
