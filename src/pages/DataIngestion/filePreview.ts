import type { FileMetadata } from '@/api/dataApi';
import type { TimeOrigin } from '@/types/job';
import { formatSpanSeconds } from '@/utils/numbers';
import { acceptsPreview, partialKeys } from './partialWindow';

type Timing = Pick<FileMetadata, 'duration' | 'total_events' | 'time_range_from_rows' | 'total_gti_time'> & {
  time_range: readonly (number | null)[];
};

export function describeFileTiming(metadata: Timing) {
  const hasBounds = metadata.time_range.every((bound) => bound !== null);
  const label = metadata.time_range_from_rows ? 'Endpoint span' : 'Header span';
  const span = hasBounds ? `${formatSpanSeconds(metadata.duration)} s` : 'unavailable';
  const goodTime = metadata.total_gti_time == null ? null : `${formatSpanSeconds(metadata.total_gti_time, 6)} s`;
  return {
    label, span, goodTime,
    message: `${metadata.total_events.toLocaleString()} events. ${label} ${span}. ` +
      (goodTime ? `GTI duration ${goodTime}.` : 'Verify exposure before measuring rates.'),
  };
}

type PreviewMetadata = Timing & {
  suggested_time_range?: readonly number[];
  gti_count: number;
  gti_list?: readonly (readonly number[])[] | null;
  recommended_loading: Pick<FileMetadata['recommended_loading'], 'suggested_chunk_size'>;
};

export function suggestedWindow(data: PreviewMetadata, origin: TimeOrigin = 'auto') {
  const [first, last] = data.time_range;
  let times = data.suggested_time_range;
  if (origin === 'gti_start' && data.gti_count === 0) {
    times = undefined;
  } else if (origin === 'absolute' && data.gti_count > 0) {
    const start = data.gti_list?.[0]?.[0];
    const end = data.gti_list?.at(-1)?.[1];
    times = start != null && end != null && start < end ? [start, Math.min(end, start + 100)] : undefined;
  } else if (!times && first != null && last != null) {
    // Without GTIs the backend takes absolute bounds, even below 1000 s.
    const start = data.gti_count === 0 ? first : 0;
    times = [start, start + Math.min(data.duration, 100)];
  }
  return { times, count: data.recommended_loading.suggested_chunk_size };
}

export function previewDefaults(data: PreviewMetadata, signal: AbortSignal | undefined, origin: TimeOrigin = 'auto') {
  if (signal?.aborted) return {};
  const { times, count } = suggestedWindow(data, origin);
  return {
    times: acceptsPreview(partialKeys.start, 0) && acceptsPreview(partialKeys.end, 100) ? times : undefined,
    count: acceptsPreview(partialKeys.index, 0) && acceptsPreview(partialKeys.count, 10000) ? count : undefined,
  };
}

export function describeRowRequest(start: number, count: number, total?: number): string {
  const request = `Request up to ${count.toLocaleString()} events from index ${start.toLocaleString()}.`;
  if (total == null || total <= 0 || count <= total - start) return request;
  if (start >= total) return `Start index must be below ${total.toLocaleString()} for this file.`;
  return `${request} Only ${(total - start).toLocaleString()} rows remain in this file.`;
}
