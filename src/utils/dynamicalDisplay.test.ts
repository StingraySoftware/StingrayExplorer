import { describe, expect, it } from 'vitest';
import type { DynamicalPowerSpectrumData } from '@/api/spectrumApi';
import bounded from '@/test/rxteDynamical.json';
import gaps from '@/test/rxteDynamicalGaps.json';
import odd from '@/test/rxteDynamicalOdd.json';
import { dynamicalDisplay } from './dynamicalDisplay';

function checkProjection(source: DynamicalPowerSpectrumData, displayed: DynamicalPowerSpectrumData) {
  const projection = displayed.display_projection!;
  const rows = source.freq.length;
  const columns = source.time.length;
  const displayedRows = Math.min(512, rows);
  const displayedColumns = Math.min(512, columns);
  const frequencyEdges = Array.from({ length: displayedRows + 1 }, (_, index) => Math.floor(index * rows / displayedRows));
  const timeEdges = Array.from({ length: displayedColumns + 1 }, (_, index) => Math.floor(index * columns / displayedColumns));
  expect(projection.frequency_index_edges).toEqual(frequencyEdges);
  expect(projection.time_index_edges).toEqual(timeEdges);
  expect(projection.full_shape).toEqual([rows, columns]);
  expect(projection.display_shape).toEqual([displayedRows, displayedColumns]);
  expect(projection.full_resolution_preserved).toBe(true);
  expect(displayed.freq).toHaveLength(displayedRows);
  expect(displayed.time).toHaveLength(displayedColumns);
  expect(displayed.dyn_ps).toHaveLength(displayedRows);

  let covered = 0;
  let omitted = 0;
  for (let row = 0; row < displayedRows; row++) {
    const first = frequencyEdges[row];
    const stop = frequencyEdges[row + 1];
    const frequencies = source.freq.slice(first, stop);
    expect(projection.frequency_ranges[row]).toEqual([frequencies[0], frequencies.at(-1)]);
    expect(displayed.freq[row]).toBeCloseTo(frequencies.reduce((sum, value) => sum + value, 0) / frequencies.length, 11);
    expect(displayed.dyn_ps[row]).toHaveLength(displayedColumns);
    for (let column = 0; column < displayedColumns; column++) {
      const times = source.time.slice(timeEdges[column], timeEdges[column + 1]);
      if (row === 0) {
        expect(projection.time_ranges[column]).toEqual([times[0], times.at(-1)]);
        expect(displayed.time[column]).toBeCloseTo(times.reduce((sum, value) => sum + value, 0) / times.length, 11);
      }
      const block = source.dyn_ps.slice(first, stop).flatMap(values => values.slice(timeEdges[column], timeEdges[column + 1]));
      const finite = block.filter((value): value is number => value !== null && Number.isFinite(value));
      covered += block.length;
      omitted += block.length - finite.length;
      if (finite.length) {
        expect(displayed.dyn_ps[row][column]).toBeCloseTo(finite.reduce((sum, value) => sum + value, 0) / finite.length, 12);
      } else {
        expect(displayed.dyn_ps[row][column]).toBeNull();
      }
    }
  }
  expect(covered).toBe(rows * columns);
  expect(projection.omitted_nonfinite).toBe(omitted);
  expect(displayed.shape).toEqual(source.shape);
  expect(displayed.result_id).toBe(source.result_id);
}

describe('historical dynamical display with measured RXTE M82 powers', () => {
  it('uses an already bounded response directly', () => {
    const source = bounded.data as unknown as DynamicalPowerSpectrumData;
    expect(source.shape).toEqual([63, 12]);
    expect(dynamicalDisplay(source)).toBe(source);
  });

  it('covers every historical row, keeps exact source arrays, and bounds Plotly copies', () => {
    // Three complete measured 2052-bin FFT windows (202 photons).
    const source = structuredClone(odd.legacy) as unknown as DynamicalPowerSpectrumData;
    const saved = structuredClone(source);
    source.dyn_ps.forEach(Object.freeze);
    Object.freeze(source.dyn_ps);
    Object.freeze(source.freq);
    Object.freeze(source.time);
    Object.freeze(source);
    const displayed = dynamicalDisplay(source);
    checkProjection(source, displayed);
    expect(source.shape).toEqual([1025, 3]);
    expect(displayed.display_projection?.display_shape).toEqual([512, 3]);
    expect(displayed.display_projection?.frequency_index_edges.slice(-2)).toEqual([1022, 1025]);
    expect(displayed.display_projection?.omitted_nonfinite).toBe(0);
    expect(displayed.display_projection?.time_gap_count).toBe(0);
    expect(source).toEqual(saved);
  });

  it('omits missing powers and reports gaps without inventing zero exposure', () => {
    // Only the 110 genuinely empty FFT windows have null powers. The GTI
    // split is a real selection of the same observation on its rebased clock.
    const source = gaps.legacy as unknown as DynamicalPowerSpectrumData;
    const saved = structuredClone(source);
    const displayed = dynamicalDisplay(source);
    checkProjection(source, displayed);
    expect(displayed.display_projection?.full_shape).toEqual([3, 944]);
    expect(displayed.display_projection?.omitted_nonfinite).toBe(330);
    expect(displayed.display_projection?.time_gap_count).toBe(1);
    expect(displayed.display_projection?.time_groups_crossing_gaps).toEqual([182]);
    expect(displayed.display_projection?.time_ranges[182]).toEqual([20.96875, 26.03125]);
    expect(source.dyn_ps[0][3]).toBeNull();
    expect(displayed.dyn_ps[0][2]).toBe(source.dyn_ps[0][4]);
    expect(displayed.dyn_ps[0][25]).toBeNull();
    expect(source).toEqual(saved);
  });
});
