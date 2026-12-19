import { expect, it } from 'vitest';
import { crossMapGrid } from './DynamicCross';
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
