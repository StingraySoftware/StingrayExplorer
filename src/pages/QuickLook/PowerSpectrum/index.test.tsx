import { screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { openEnergyForm } from '@/test/rxteEnergyForms';
import { renderedPlot } from '@/test/plotlyGraph';
import capture from '@/test/rxteLogPower.json';
import catalogue from '@/test/rxteLightcurve.json';
import PowerSpectrumPage from './index';

// Submission, repeated derivation, markers, input handoffs, failed reruns,
// name reuse and real server restarts live in e2e/single-power.mission.test.tsx.
const { df, frequency_bin_width: widths, ...columns } = capture.data;
it.each([
  ['current', { df, frequency_bin_width: widths }],
  ['per-bin df', { df: widths }],
  ['no scalar df', { frequency_bin_width: widths }],
  ['parent df only', { df }],
] as const)('reopens the measured logarithmic RXTE result with %s widths', async (_, binning) => {
  const label = 'Power Spectrum';
  const creation = { operation: 'power_spectrum', ...capture.creation };
  restoreAnalyses({ [label]: {
    result: { ...columns, ...binning },
    resultInputs: { operation: 'rebin_spectrum', ...capture.request, creation_inputs: creation },
    resultIdentity: null, warnings: capture.warnings, stale: true,
  } });
  const original = savedAnalyses()[label];
  const { container } = openEnergyForm(<PowerSpectrumPage />, catalogue.events);
  expect(screen.getByText('Variable frequency bin widths')).toBeVisible();
  expect(screen.getByText(/Further rebinning would lose frequency weights/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Rebin' })).toBeDisabled();
  for (const warning of columns.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  const plot = await renderedPlot(container);
  await waitFor(() => {
    expect(plot.data[0]).toMatchObject({ x: columns.freq, y: columns.power });
    expect(plot.layout).toMatchObject({
      xaxis: { title: { text: 'Frequency (Hz)' }, type: 'log' },
      yaxis: { title: { text: 'Power' }, type: 'log' },
    });
    expect(plot.querySelector('.scatterlayer .js-line')).toBeInTheDocument();
  }, { timeout: 3000 });
  expect(savedAnalyses()[label]).toEqual(original);
}, 20_000);
