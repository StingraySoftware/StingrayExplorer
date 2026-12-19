import { ingestionFields } from '@/api/workbenchFields';
import { useCallback, useSyncExternalStore } from 'react';
import type { TimeOrigin } from '@/types/job';
import { readWorkspaceField, setWorkspaceFields, subscribeWorkspaceFields } from '@/api/workspaceSession';

export type PartialInput = number | '';
export interface PartialWindow {
  use_partial_loading?: boolean;
  partial_mode?: 'time_range' | 'event_count';
  time_origin?: TimeOrigin;
  time_range_start?: PartialInput;
  time_range_end?: PartialInput;
  event_start_index?: PartialInput;
  event_count?: PartialInput;
}

export function partialInput(value: string): PartialInput {
  if (!value.trim()) return '';
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : '';
}

export const partialKeys = {
  start: ingestionFields.timeRangeStart,
  end: ingestionFields.timeRangeEnd,
  index: ingestionFields.eventCountStart,
  count: ingestionFields.eventCount,
} as const;

// Read at response time so edits during a scan and saved drafts both take priority.
export function acceptsPreview(key: string, initial: number): boolean {
  const automatic = readWorkspaceField(key + ':automatic');
  const value = readWorkspaceField(key);
  // Older projects predate the flag. Keep non-default values, including blank inputs.
  return automatic === true || (automatic === undefined && (value === undefined || value === initial));
}

// Keep the original numeric workspace keys. An unfinished number must
// survive navigation and reopening without turning back into a default.
export function useNumericDraft(key: string, initial: number): PartialInput {
  const snapshot = useCallback(() => readWorkspaceField(key), [key]);
  const saved = useSyncExternalStore(subscribeWorkspaceFields, snapshot, snapshot);
  return saved === undefined ? initial :
    typeof saved === 'number' && Number.isFinite(saved) ? saved : '';
}

export function usePartialInput(key: string, initial: number) {
  const input = useNumericDraft(key, initial);
  const update = useCallback((value: PartialInput, source: 'manual' | 'automatic' = 'manual') => {
    setWorkspaceFields({ [key]: value, [key + ':automatic']: source === 'automatic' });
  }, [key]);
  return [input, update] as const;
}

export function partialWindowError(selection: PartialWindow, total?: number, gtiCount?: number): string | null {
  if (!selection.use_partial_loading) return null;
  if (selection.partial_mode === 'event_count') {
    const { event_start_index: first = 0, event_count: count = 10000 } = selection;
    if (typeof first !== 'number' || !Number.isInteger(first) || first < 0 || first > 100_000_000) {
      return 'Enter a whole start index from 0 to 100,000,000.';
    }
    if (typeof count !== 'number' || !Number.isInteger(count) || count < 1 || count > 10_000_000) {
      return 'Enter a whole event count from 1 to 10,000,000.';
    }
    if (total && first >= total) return `Start index must be below ${total.toLocaleString()} for this file.`;
    return null;
  }
  const { time_range_start: start = 0, time_range_end: end = 100, time_origin: origin = 'auto' } = selection;
  if (!['auto', 'absolute', 'gti_start'].includes(origin)) return 'Choose a time origin.';
  if (origin === 'gti_start' && gtiCount === 0) {
    return 'This file has no GTI start. Choose absolute event times.';
  }
  if (typeof start !== 'number' || typeof end !== 'number' ||
      !Number.isFinite(start) || !Number.isFinite(end) || Math.max(Math.abs(start), Math.abs(end)) > 1e15) {
    return 'Enter both times in seconds between −10¹⁵ and 10¹⁵.';
  }
  return start < end ? null : 'End time must be later than start time.';
}
