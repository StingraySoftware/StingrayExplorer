import { fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { openEnergyForm, selectM82 } from '@/test/rxteEnergyForms';
import capture from '@/test/rxtePower.json';
import catalogue from '@/test/rxteLightcurve.json';
import PowerSpectrumPage from '../PowerSpectrum';
import AvgPowerSpectrumPage from './index';

// The live submission, rms, amplitude limit, noise subtraction and both plots
// use the production HTTP client in e2e/power.mission.test.tsx.
it.each([
  ['averaged', AvgPowerSpectrumPage],
  ['single', PowerSpectrumPage],
] as const)('requires an exact valid label when storing a %s spectrum and allows an unnamed calculation', async (_, Page) => {
  openEnergyForm(<Page />, catalogue.events);
  const compute = screen.getByRole('button', { name: 'Compute' });
  expect(compute).toBeDisabled();
  await selectM82();
  const output = screen.getByLabelText('Store as (optional)');
  expect(compute).toBeEnabled();
  for (const value of [' ', ' m82_aps', 'm82_aps ', 'm82/01 + PCA']) {
    fireEvent.change(output, { target: { value } });
    expect(compute).toBeDisabled();
    expect(output).toHaveValue(value);
  }
  fireEvent.change(output, { target: { value: capture.request.output_name } });
  expect(compute).toBeEnabled();
});

it('restores the measured RXTE spectrum with both clock and segment warnings once without a backend', async () => {
  const label = 'Averaged Power Spectrum';
  const measured = capture.averaged;
  restoreAnalyses({ [label]: {
    result: measured,
    resultInputs: { operation: 'averaged_power_spectrum', ...capture.request },
    resultIdentity: null, warnings: measured.warnings, stale: true,
  } });
  const original = savedAnalyses()[label];
  openEnergyForm(<AvgPowerSpectrumPage />, catalogue.events);
  for (const warning of measured.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  expect(screen.getByText('12 segments')).toBeVisible();
  expect(screen.getByText(/run the calculation with a new name/i)).toBeVisible();
  expect(screen.getByText(/match the result ID in General I\/O/i)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Rebin' })).toBeDisabled();
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
    expect(plot?.data[0]).toMatchObject({ x: measured.freq, y: measured.power });
    expect(plot?.querySelector('.scatterlayer .js-line')).toBeInTheDocument();
  });
  expect(savedAnalyses()[label]).toEqual(original);
});
