import { screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { openEnergyForm } from '@/test/rxteEnergyForms';
import capture from '@/test/rxtePowerColors.json';
import catalogue from '@/test/rxteLightcurve.json';
import PowerColorsPage from './index';

it('preserves actual RXTE bands when opening a pre-hue result', async () => {
  // The earlier renderer schema contained the band estimates and ratios
  // but no hue or total rms. Keep the actual measured values from the new
  // capture, projected onto those earlier fields.
  const legacy: Record<string, unknown> = structuredClone(capture.data);
  for (const field of [
    'hue', 'hue_err', 'total_rms', 'total_rms_err', 'hue_center', 'total_rms_bands_contiguous',
  ]) delete legacy[field];
  restoreAnalyses({ 'Power Colors': {
    result: legacy, resultInputs: { operation: 'power_colors', ...capture.request },
    warnings: capture.warnings, resultIdentity: null, stale: true,
  } });
  const original = savedAnalyses()['Power Colors'];
  openEnergyForm(<PowerColorsPage />, catalogue.events);
  expect(screen.getByText(/Hue and total rms are unavailable for this result/)).toBeVisible();
  for (const warning of capture.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  await waitFor(() => {
    const plots = document.querySelectorAll<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(plots).toHaveLength(1);
    expect(plots[0].layout).toMatchObject({ yaxis: { type: 'linear' } });
    expect(plots[0].data[0]).toMatchObject({
      x: capture.data.time, y: capture.data.power_colors.A,
      error_y: { array: capture.data.band_variance_errors.A },
    });
  });
  expect(savedAnalyses()['Power Colors']).toEqual(original);
});
