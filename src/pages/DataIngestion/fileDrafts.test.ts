import { expect, it } from 'vitest';
import metadata from '@/test/missionFileMetadata.json';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { selectedDraft, withoutSelected } from './fileDrafts';
import { partialWindowError } from './partialWindow';

const parent = 'xte_gx_test.evt.gz';
const rebased = 'rebased.evt';
const field = 'DataIngestion:perFileConfigs';

it('reuses the two native M82 cuts only after their corresponding file is selected', () => {
  // Native draft.srproj, from test_fits_time_origin.rebased_file.
  const absolute = {
    ...selectedDraft(rebased, {}), use_partial_loading: true, time_range_start: 2,
    time_range_end: 10, time_origin: 'absolute',
  };
  const relative = {
    ...absolute, time_origin: 'gti_start', draftName: 'M82_gti',
    additional_columns: metadata.rxte.available_columns.slice(-2),
  };
  setWorkspaceFields({ [field]: { [parent]: relative, [rebased]: absolute } });
  const snapshot = workspaceSession();
  restoreWorkspaceSession(snapshot);
  const drafts = workspaceSession().fields[field] as Record<string, unknown>;
  expect(selectedDraft(rebased, drafts)).toEqual(absolute);
  expect(selectedDraft(parent, drafts)).toEqual(relative);
  expect(selectedDraft('laxpc_file_read.fits', drafts)).toEqual(selectedDraft('laxpc_file_read.fits', {}));
  const remaining = withoutSelected(drafts, [parent]);
  expect(selectedDraft(rebased, remaining)).toEqual(absolute);
  expect(selectedDraft(parent, remaining)).toEqual(selectedDraft(parent, {}));
  expect(Object.keys(drafts)).toEqual([parent, rebased]);
});

it('keeps incomplete M82 row cuts and refuses malformed settings without inferring access', () => {
  const draft = { draftName: '', use_partial_loading: true, partial_mode: 'event_count',
    event_start_index: 37, event_count: '' };
  const saved = selectedDraft(parent, { [parent]: draft });
  expect(saved.draftName).toBe('');
  expect(partialWindowError(saved, metadata.rxte.total_events)).toMatch(/event count/);
  const fields = { ...draft, additional_columns: metadata.rxte.available_columns[0] };
  expect(selectedDraft(parent, { [parent]: fields }).invalidDraft).toBe(true);
  // A file path in a saved record is never an instruction to reopen it.
  expect(selectedDraft(parent, { [parent]: { ...draft, file_path: parent, rmf_file: 'test.rmf' } })).toEqual(saved);
});
