import { expect, it } from 'vitest';
import { crossMapGrid } from './DynamicCross';

const input = {
  time: [1, 1, 3, 3, 9, 9], freq: [1, 2, 1, 2, 1, 2], power_real: [3, 2, 1, 0, -1, 2],
  power_imag: [4, 1, -2, 0, -3, 5], phase: [0.92, 0.46, -1.11, null, -1.89, 1.19],
  norm: 'leahy', n_segments: 3, n_freq: 2, dt: 0.125, segment_size: 2, warnings: [],
};
it('keeps observed bin edges and inserts a single blank interval for a gap', () => {
  expect(crossMapGrid(input, 'power_real')).toEqual({
    x: [0, 2, 4, 8, 10], y: [1, 2], z: [[3, 1, null, -1], [2, 0, null, 2]],
  });
  expect(crossMapGrid(input, 'power_imag').z[0]).toEqual([4, -2, null, -3]);
});
it('keeps zero magnitudes and undefined phases distinct', () => {
  const magnitude = crossMapGrid(input, 'magnitude');
  expect(magnitude.z[0][0]).toBe(5);
  expect(magnitude.z[1][1]).toBe(0);
  expect(crossMapGrid(input, 'phase').z[1]).toEqual([0.46, null, null, 1.19]);
});
it('preserves even a single missing sample between full segments', () => {
  const data = { ...input, time: [1, 1, 3, 3, 5.125, 5.125] };
  expect(crossMapGrid(data, 'power_real').x).toEqual([0, 2, 4, 4.125, 6.125]);
});
