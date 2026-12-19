import { expect, it } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import DynamicCross, { crossMapGrid } from './DynamicCross';
import capture from '@/test/rxteCrossMap.json';

// Verified against measured RXTE M82 photons and an independent NumPy FFT
// by tests.test_rxte_cross_map_view. The omitted time intervals are GTIs selected
// on the observation's original TDB clock; no photons are added or moved.
it('keeps observed bin edges and inserts a single blank interval for a gap', () => {
  const data = capture.gapped;
  const origin = data.time[0] - data.segment_size / 2;
  for (const component of ['power_real', 'power_imag', 'phase'] as const) {
    const grid = crossMapGrid(data, component);
    expect(grid.x).toEqual([0, 2, 4, 8, 10, 12].map(t => origin + t));
    expect(grid.y).toEqual(data.freq.slice(0, data.n_freq));
    for (let bin = 0; bin < data.n_freq; bin++) {
      const values = [0, 1, 2, 3].map(segment => data[component][segment * data.n_freq + bin]);
      expect(grid.z[bin]).toEqual([...values.slice(0, 2), null, ...values.slice(2)]);
    }
  }
});

it('keeps measured zero magnitudes and undefined phases distinct from gaps', () => {
  const data = capture.zero_phase;
  const magnitude = crossMapGrid(data, 'magnitude');
  for (let bin = 0; bin < data.n_freq; bin++) {
    expect(magnitude.z[bin][0]).toBe(Math.hypot(data.power_real[bin], data.power_imag[bin]));
  }
  // At harmonic five the measured three-photon pattern has a vanishing FFT.
  expect(magnitude.z[4][0]).toBe(0);
  expect(crossMapGrid(data, 'phase').z[4]).toEqual([null]);
  expect(crossMapGrid(data, 'phase').z[3]).toEqual([data.phase[3]]);
});

it('preserves even a single missing sample between full segments', () => {
  const data = capture.single_bin_gap;
  const origin = data.time[0] - data.segment_size / 2;
  expect(crossMapGrid(data, 'power_real').x).toEqual([0, 2, 4, 4.125, 6.125, 8.125].map(t => origin + t));
});

it.each([true, false])('displays the measured cross-map power and phase units (metadata: %s)', async (metadata) => {
  const data = capture.gapped;
  const { metadata: recordedUnits, ...legacy } = data;
  const result = metadata ? data : legacy;
  const name = 'Dynamical cross spectrum';
  const record = {
    result,
    resultInputs: { operation: 'dynamical_cross_spectrum', lightcurve_names: ['soft', 'hard'], segment_size: data.segment_size, norm: data.norm },
    warnings: data.warnings, resultIdentity: null, stale: true,
  };
  restoreAnalyses({ [name]: record });
  const original = savedAnalyses()[name];
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={queryClient}><MemoryRouter>
    <DynamicCross pair={{ lightcurve_names: [], expected_lightcurve_ids: [] }} duration={null} norm="none" enabled={false} />
  </MemoryRouter></QueryClientProvider>);
  const chart = () => document.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
  const label = metadata ? `none, ${recordedUnits.units.power_real}` : 'none';
  await waitFor(() => expect(chart()?.data[0]).toMatchObject(crossMapGrid(data, 'power_real')), { timeout: 10_000 });
  expect(chart()?.layout).toMatchObject({ xaxis: { title: { text: 'Time (s)' } }, yaxis: { title: { text: 'Frequency (Hz)' } } });
  expect.soft(chart()?.data[0]).toMatchObject({ colorbar: { title: { text: label } } });
  for (const [component, title, unit] of [
    ['power_imag', 'Imaginary cross power', label],
    ['magnitude', 'Magnitude', label],
    ['phase', 'Phase (rad)', 'rad'],
  ] as const) {
    await userEvent.click(screen.getByLabelText('Cross component'));
    await userEvent.click(await screen.findByRole('option', { name: title }));
    await waitFor(() => expect(chart()?.data[0]).toMatchObject(crossMapGrid(data, component)), { timeout: 10_000 });
    expect.soft(chart()?.data[0]).toMatchObject({ colorbar: { title: { text: unit } } });
  }
  expect(savedAnalyses()[name]).toEqual(original);
}, 30_000);
