import { describe, expect, it } from 'vitest';
import type { DynamicalPowerSpectrumData } from '@/api/spectrumApi';
import { dynamicalDisplay } from './dynamicalDisplay';

function legacy(rows: number, columns: number): DynamicalPowerSpectrumData {
  return {
    name: 'historical', norm: 'leahy', segment_size: 1,
    result_id: 'original-id',
    freq: Array.from({ length: rows }, (_, index) => index + 1),
    time: Array.from({ length: columns }, (_, index) => index + 0.5),
    dyn_ps: Array.from({ length: rows }, (_, row) =>
      Array.from({ length: columns }, (_, column) => row * 10 + column)),
    shape: [rows, columns],
  };
}

describe('historical dynamical display', () => {
  it('uses an already bounded response directly', () => {
    const source = legacy(3, 4);
    expect(dynamicalDisplay(source)).toBe(source);
  });

  it('covers every historical row, keeps exact source arrays, and bounds Plotly copies', () => {
    const source = legacy(1025, 3);
    const saved = structuredClone(source);
    source.dyn_ps.forEach(Object.freeze);
    Object.freeze(source.dyn_ps);
    const displayed = dynamicalDisplay(source);
    expect(displayed.freq).toHaveLength(512);
    expect(displayed.time).toHaveLength(3);
    expect(displayed.dyn_ps).toHaveLength(512);
    expect(displayed.dyn_ps[0]).toEqual([5, 6, 7]);
    expect(displayed.dyn_ps[511]).toEqual([10230, 10231, 10232]);
    expect(displayed.display_projection?.frequency_index_edges.at(-1)).toBe(1025);
    expect(displayed.display_projection?.full_shape).toEqual([1025, 3]);
    expect(displayed.result_id).toBe('original-id');
    expect(displayed.shape).toEqual([1025, 3]);
    expect(source).toEqual(saved);
  });

  it('omits missing powers and reports gaps without inventing zero exposure', () => {
    const source = legacy(2, 1024);
    source.dyn_ps[0][0] = null;
    source.dyn_ps[0][1] = 10;
    for (let index = 1; index < source.time.length; index += 1) source.time[index] += 100;
    const displayed = dynamicalDisplay(source);
    expect(displayed.dyn_ps[0][0]).toBe(10);
    expect(displayed.display_projection?.omitted_nonfinite).toBe(1);
    expect(displayed.display_projection?.time_gap_count).toBe(1);
    expect(displayed.display_projection?.time_groups_crossing_gaps).toEqual([0]);
    expect(displayed.display_projection?.time_ranges[0]).toEqual([0.5, 101.5]);
  });
});
