import { screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { savedDiagnostics } from '@/api/diagnosticResults';
import { reopenAveragedPower } from '@/test/rxtePowerForms';
import capture from '@/test/rxtePower.json';
import { spectra } from '@/test/rxteSpectrumViews.json';
import { isDerivedSpectrumOperation } from './PowerSpectrumToolkit';

// Creation, validation, presets, level overlays, errors and late responses
// exercise the actual renderer and server in e2e/{single-power,power}.mission.test.tsx.
it('recognises each operation on the RXTE products', () => {
  expect(isDerivedSpectrumOperation(spectra.log.operation)).toBe(true);
  expect(isDerivedSpectrumOperation(spectra.converted.operation)).toBe(true);
  expect(isDerivedSpectrumOperation(capture['subtract-white-noise'].operation)).toBe(true);
  expect(isDerivedSpectrumOperation(spectra.base.operation)).toBe(false);
  expect(isDerivedSpectrumOperation(capture.averaged.operation)).toBe(false);
});

it('keeps the RXTE rms, uncertainty and warning with the original averaged spectrum', async () => {
  const openChild = reopenAveragedPower('band-rms');
  const original = savedDiagnostics();
  expect(Object.values(original)).toHaveLength(1);
  expect(Object.values(original)[0]).toMatchObject({
    stale: true, result: { parentResultId: capture.averaged.result_id, data: capture['band-rms'] },
  });
  const result = screen.getByLabelText('Band rms result');
  expect(result).toHaveTextContent('rms 1–3 Hz: 11.1 ± 4.4 %');
  expect(result).toHaveTextContent('RMS uses 17 center-selected bins');
  expect(result).toHaveTextContent('All power spectral bins have M<30.');
  expect(screen.getByRole('button', { name: 'Compute rms' })).toBeDisabled();
  openChild();
  expect(screen.queryByLabelText('Band rms result')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Subtract white noise' })).toBeNull();
  expect(screen.getByLabelText('Noise')).toHaveTextContent('None (already subtracted)');
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & { data: { y: number[] }[] }>('.js-plotly-plot');
    expect(plot?.data[0].y).toEqual(capture['subtract-white-noise'].power);
    expect(plot?.data[0].y.filter(p => p < 0)).toHaveLength(29);
  });
  expect(savedDiagnostics()).toEqual(original);
});
