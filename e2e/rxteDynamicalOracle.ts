import { expect } from 'vitest';
import capture from '@/test/rxteDynamical.json';

/** Compare only the measured historical M82 FFT ordinates across platforms. */
export function expectRxteDynamicalPower(result: unknown): number[][] {
  if (typeof result !== 'object' || result === null || !('dyn_ps' in result) || !Array.isArray(result.dyn_ps)) {
    throw new Error('Missing actual RXTE dynamical power matrix');
  }
  const matrix = result.dyn_ps;
  expect(matrix).toHaveLength(capture.data.dyn_ps.length);
  for (const [frequency, expectedRow] of capture.data.dyn_ps.entries()) {
    const row = matrix[frequency];
    if (!Array.isArray(row)) throw new Error(`Missing dynamical power row ${frequency}`);
    expect(row).toHaveLength(expectedRow.length);
    for (const [segment, expected] of expectedRow.entries()) {
      const actual = row[segment];
      const cell = `RXTE dynamical power[${frequency}][${segment}]`;
      expect(Number.isFinite(actual), cell).toBe(true);
      // These are the measured direct Stingray / independent photon-count FFT
      // tolerances in python-backend/tests/test_rxte_dynamical_view.py.
      expect(Math.abs(actual - expected), cell).toBeLessThanOrEqual(1e-13 + 2e-12 * Math.abs(expected));
    }
  }
  // Use the verified live matrix for exact same-run transport checks.
  return matrix as number[][];
}
