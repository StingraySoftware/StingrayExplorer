import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { openEnergyForm } from '@/test/rxteEnergyForms';
import capture from '@/test/rxteDynamicalGaps.json';
import catalogue from '@/test/rxteLightcurve.json';
import DynamicalPowerSpectrumPage from './index';

// Measured M82 GTIs [0,21) and [26,64) on the rebased clock. The
// legacy view includes explicit nulls for the 110 complete windows
// in which the source contains no photons, and actual powers elsewhere.
it('shows actual missing RXTE Fourier windows and the observing gap in an older result', async () => {
  const name = 'Dynamical Power Spectrum';
  const record = {
    result: capture.legacy,
    resultInputs: { operation: 'dynamical_power_spectrum', ...capture.request },
    warnings: capture.warnings, resultIdentity: null, stale: true,
  };
  restoreAnalyses({ [name]: record });
  const original = savedAnalyses()[name];
  openEnergyForm(<DynamicalPowerSpectrumPage />, catalogue.events);
  expect(screen.getByText(/Displaying 3 × 512 averaged cells/)).toBeVisible();
  expect(screen.getByText(/not a rebinned spectrum or a basis for statistical calculations/)).toBeVisible();
  expect(screen.getByText(/330 nonfinite source powers were omitted/)).toBeVisible();
  expect(screen.getByText(/both sides of a gap/)).toBeVisible();
  expect(screen.getByText(/gaps between retained Fourier segments/)).toBeVisible();
  expect(screen.getByText(/Excluded 110 empty FFT windows/)).toBeVisible();
  expect(screen.getByText('Leave blank to generate a name and retain the full matrix.')).toBeVisible();
  await userEvent.click(screen.getByLabelText('log color'));
  const { freq, time, dyn_ps } = capture.legacy;
  expect(time).toHaveLength(944);
  expect(dyn_ps.flat().filter(value => value === null)).toHaveLength(330);
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & {
      data: { x: number[]; y: number[]; z: (number | null)[][] }[];
    }>('.js-plotly-plot');
    const trace = plot?.data?.[0];
    expect(trace?.y).toEqual(freq);
    expect(trace?.x).toHaveLength(512);
    for (let i = 0; i < 512; i++) {
      const first = Math.floor(i * time.length / 512);
      const stop = Math.floor((i + 1) * time.length / 512);
      expect(trace!.x[i]).toBeCloseTo((time[first] + time[stop - 1]) / 2, 12);
      for (let j = 0; j < freq.length; j++) {
        const finite = dyn_ps[j].slice(first, stop).filter((value): value is number => value !== null);
        const actual = trace!.z[j][i];
        if (!finite.length) expect(actual).toBeNull();
        else expect(actual).toBeCloseTo(finite.reduce((sum, value) => sum + value, 0) / finite.length, 12);
      }
    }
    // This group combines the last centre before the selected GTI gap
    // and the first centre after it, without filling the intervening time.
    expect(trace!.x[182]).toBeCloseTo(23.5, 12);
  });
  expect(savedAnalyses()[name]).toEqual(original);
});
