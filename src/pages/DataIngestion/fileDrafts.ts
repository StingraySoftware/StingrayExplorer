import type { EventInputFormat, SingleFileConfig } from '@/api/dataApi';
import type { PartialWindow } from './partialWindow';

export type PerFileUiConfig = Omit<
  Partial<SingleFileConfig>,
  'file_path' | 'file_grant' | 'name' | 'rmf_file' | 'rmf_grant' | keyof PartialWindow
> & PartialWindow & {
  draftName?: string;
  sharedFormat?: EventInputFormat;
  invalidDraft?: boolean;
};

export const detectFormatFromExtension = (filePath: string): EventInputFormat => {
  const ext = filePath.toLowerCase().split('.').pop();
  if (ext === 'hdf5' || ext === 'h5') return 'hdf5';
  if (ext === 'ecsv') return 'ascii.ecsv';
  return 'ogip';
};

const format = (value: unknown) =>
  value === 'ogip' || value === 'fits' || value === 'ascii.ecsv' || value === 'hdf5';
const flag = (value: unknown) => typeof value === 'boolean';
const text = (value: unknown) => typeof value === 'string';
const numberInput = (value: unknown) => value === '' || Number.isFinite(value);

// A saved path can identify edits only after the user picks it again.
// Never spread an archive record into a grant, the form or a load request.
const validators = {
  draftName: text,
  sharedFormat: format,
  fmt: format,
  high_precision: flag,
  skip_checks: flag,
  use_partial_loading: flag,
  scan_all_times: flag,
  partial_mode: value => value === 'time_range' || value === 'event_count',
  time_origin: value => value === 'auto' || value === 'absolute' || value === 'gti_start',
  time_range_start: numberInput,
  time_range_end: numberInput,
  event_start_index: numberInput,
  event_count: numberInput,
  additional_columns: value => Array.isArray(value) && value.every(text),
  notes: text,
  invalidDraft: value => value === false,
} satisfies Record<keyof PerFileUiConfig, (value: unknown) => boolean>;

export function selectedDraft(path: string, drafts: Record<string, unknown>): PerFileUiConfig {
  const defaults: PerFileUiConfig = {
    fmt: detectFormatFromExtension(path),
    high_precision: false,
    skip_checks: false,
    use_partial_loading: false,
    partial_mode: 'time_range',
    time_range_start: 0,
    time_range_end: 100,
    event_start_index: 0,
    event_count: 10000,
    notes: '',
  };
  if (!Object.hasOwn(drafts, path)) return defaults;
  const draft = drafts[path];
  if (!draft || typeof draft !== 'object' || Array.isArray(draft)) return { ...defaults, invalidDraft: true };
  const edits: Record<string, unknown> = {};
  for (const [key, valid] of Object.entries(validators)) {
    if (!Object.hasOwn(draft, key)) continue;
    const value = (draft as Record<string, unknown>)[key];
    // Preserve unfinished number fields. Reject malformed controls instead
    // of silently expanding a time cut into a full-file load.
    if (!valid(value)) return { ...defaults, invalidDraft: true };
    edits[key] = value;
  }
  return { ...defaults, ...edits };
}

/** A user may grant and import only one member of a reopened batch. */
export function withoutSelected<T>(drafts: Record<string, T>, paths: readonly string[]): Record<string, T> {
  const remaining = { ...drafts };
  for (const path of paths) delete remaining[path];
  return remaining;
}
