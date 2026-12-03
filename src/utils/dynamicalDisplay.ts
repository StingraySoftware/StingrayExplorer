import type { DynamicalPowerSpectrumData } from '@/api/spectrumApi';

const DISPLAY_LIMIT = 512;

/** Bound a historical renderer snapshot without changing its saved record. */
export function dynamicalDisplay(result: DynamicalPowerSpectrumData): DynamicalPowerSpectrumData {
  const frequencyCount = result.freq.length;
  const timeCount = result.time.length;
  if (frequencyCount <= DISPLAY_LIMIT && timeCount <= DISPLAY_LIMIT) return result;
  const edges = (count: number) => Array.from(
    { length: Math.min(DISPLAY_LIMIT, count) + 1 },
    (_, index) => Math.floor(index * count / Math.min(DISPLAY_LIMIT, count))
  );
  const frequencyEdges = edges(frequencyCount);
  const timeEdges = edges(timeCount);
  const projectAxis = (values: number[], indices: number[]) => indices.slice(0, -1).map((start, index) => {
    const stop = indices[index + 1];
    let center = 0;
    for (let item = start; item < stop; item += 1) center += values[item] / (stop - start);
    return center;
  });
  const ranges = (values: number[], indices: number[]): Array<[number, number]> =>
    indices.slice(0, -1).map((start, index) => [values[start], values[indices[index + 1] - 1]]);
  let omittedNonfinite = 0;
  const powers = frequencyEdges.slice(0, -1).map((firstFrequency, row) =>
    timeEdges.slice(0, -1).map((firstTime, column) => {
      const lastFrequency = frequencyEdges[row + 1];
      const lastTime = timeEdges[column + 1];
      let count = 0;
      for (let frequency = firstFrequency; frequency < lastFrequency; frequency += 1) {
        for (let time = firstTime; time < lastTime; time += 1) {
          const value = result.dyn_ps[frequency][time];
          if (value !== null && Number.isFinite(value)) count += 1;
          else omittedNonfinite += 1;
        }
      }
      if (count === 0) return null;
      let mean = 0;
      for (let frequency = firstFrequency; frequency < lastFrequency; frequency += 1) {
        for (let time = firstTime; time < lastTime; time += 1) {
          const value = result.dyn_ps[frequency][time];
          if (value !== null && Number.isFinite(value)) mean += value / count;
        }
      }
      return Number.isFinite(mean) ? mean : null;
    })
  );
  let timeGapCount = 0;
  let group = 0;
  const crossing = new Set<number>();
  for (let time = 0; time < timeCount - 1; time += 1) {
    while (time >= timeEdges[group + 1]) group += 1;
    if (result.time[time + 1] - result.time[time] > result.segment_size * (1 + 1e-7)) {
      timeGapCount += 1;
      if (time + 1 < timeEdges[group + 1]) crossing.add(group);
    }
  }
  return {
    ...result,
    freq: projectAxis(result.freq, frequencyEdges),
    time: projectAxis(result.time, timeEdges),
    dyn_ps: powers,
    display_projection: {
      version: 1,
      method: 'finite_mean',
      full_shape: [frequencyCount, timeCount],
      display_shape: [frequencyEdges.length - 1, timeEdges.length - 1],
      max_shape: [DISPLAY_LIMIT, DISPLAY_LIMIT],
      frequency_index_edges: frequencyEdges,
      time_index_edges: timeEdges,
      frequency_ranges: ranges(result.freq, frequencyEdges),
      time_ranges: ranges(result.time, timeEdges),
      axis_range_meaning: 'first and last source bin centers; not exposure bounds',
      nonfinite_policy: 'omit_from_display_mean',
      omitted_nonfinite: omittedNonfinite,
      time_gap_count: timeGapCount,
      time_groups_crossing_gaps: [...crossing],
      full_resolution_preserved: true,
    },
  };
}
