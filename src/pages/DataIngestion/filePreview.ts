import type { FileMetadata } from '@/api/dataApi';

type Timing = Pick<FileMetadata, 'duration' | 'total_events' | 'time_range_from_rows' | 'total_gti_time'> & {
  time_range: readonly (number | null)[];
};

export function describeFileTiming(metadata: Timing) {
  const hasBounds = metadata.time_range.every((bound) => bound !== null);
  const label = metadata.time_range_from_rows ? 'Endpoint span' : 'Header span';
  const span = hasBounds ? `${metadata.duration.toFixed(2)} s` : 'unavailable';
  const goodTime = metadata.total_gti_time == null ? null : `${metadata.total_gti_time.toFixed(6)} s`;
  return {
    label, span, goodTime,
    message: `${metadata.total_events.toLocaleString()} events. ${label} ${span}. ` +
      (goodTime ? `GTI duration ${goodTime}.` : 'Verify exposure before measuring rates.'),
  };
}

export function describeRowRequest(start: number, count: number, total?: number): string {
  const request = `Request up to ${count.toLocaleString()} events from index ${start.toLocaleString()}.`;
  if (total == null || total <= 0 || count <= total - start) return request;
  if (start >= total) return `Start index must be below ${total.toLocaleString()} for this file.`;
  return `${request} Only ${(total - start).toLocaleString()} rows remain in this file.`;
}
