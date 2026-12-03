import { beforeEach, expect, it } from 'vitest';
import {
  acknowledgeWorkspaceDiscarded, beginWorkspaceOperation, beginWorkspaceRequest, captureWorkspaceRevision,
  discardWorkspaceChanges, forgetBackendWorkspace, getWorkspaceChanges,
  isWorkspaceCaptureCurrent, markWorkspaceChanged, markWorkspaceRestored,
  markWorkspaceSaved, observeBackendWorkspace, resetWorkspaceChanges,
} from './workspaceChanges';

const state = (state_revision: number, active_jobs = 0, backend_session_id = 'session') => ({
  backend_session_id, state_revision, active_jobs,
  has_data: state_revision > 0, counts: { event_lists: state_revision > 0 ? 1 : 0 },
});
beforeEach(resetWorkspaceChanges);

it('protects data loaded only in the backend and leaves read-only polls clean', () => {
  observeBackendWorkspace(state(0));
  expect(getWorkspaceChanges().dirty).toBe(false);
  const revision = getWorkspaceChanges().revision;
  observeBackendWorkspace(state(0));
  expect(getWorkspaceChanges().revision).toBe(revision);
  observeBackendWorkspace(state(1));
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('acknowledges only edits captured by a successful save', () => {
  observeBackendWorkspace(state(1));
  markWorkspaceChanged('draft');
  const captured = captureWorkspaceRevision();
  markWorkspaceChanged('edit during save');
  expect(markWorkspaceSaved(captured, state(1))).toBe(false);
  expect(getWorkspaceChanges().dirty).toBe(true);
  expect(markWorkspaceSaved(captureWorkspaceRevision(), state(1))).toBe(true);
});

it('accepts observed backend changes included in the snapshot without ghost edits', () => {
  observeBackendWorkspace(state(0));
  const captured = captureWorkspaceRevision();
  observeBackendWorkspace(state(1));
  expect(markWorkspaceSaved(captured, state(1))).toBe(true);
});

it('keeps backend mutations after the saved snapshot dirty', () => {
  observeBackendWorkspace(state(1));
  const captured = captureWorkspaceRevision();
  observeBackendWorkspace(state(2));
  expect(markWorkspaceSaved(captured, state(1))).toBe(false);
  expect(getWorkspaceChanges().dirty).toBe(true);
  observeBackendWorkspace(state(1));
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('refuses an acknowledgement from a replaced backend', () => {
  observeBackendWorkspace(state(1));
  const captured = captureWorkspaceRevision();
  observeBackendWorkspace(state(1, 0, 'replacement'));
  expect(markWorkspaceSaved(captured, state(1))).toBe(false);
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('distinguishes cancellable calculations from critical project publication', () => {
  const finishRequest = beginWorkspaceRequest(1);
  expect(getWorkspaceChanges()).toMatchObject({ dirty: true, pending: true, busy: false });
  const finishSave = beginWorkspaceOperation('save');
  expect(getWorkspaceChanges().busy).toBe(true);
  finishSave();
  expect(getWorkspaceChanges()).toMatchObject({ pending: true, busy: false });
  finishRequest();
  expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  finishRequest();
  expect(getWorkspaceChanges().pending).toBe(false);
});

it('does not mark an in-flight load or active background job safely saved', () => {
  observeBackendWorkspace(state(1, 1));
  const captured = captureWorkspaceRevision();
  expect(markWorkspaceSaved(captured, state(1))).toBe(false);
  expect(getWorkspaceChanges().pending).toBe(true);
  observeBackendWorkspace(state(2, 0));
  expect(getWorkspaceChanges()).toMatchObject({ dirty: true, pending: false });
});

it('drops old-epoch requests while preserving newly submitted work', () => {
  const finishOld = beginWorkspaceRequest(1);
  const finishNew = beginWorkspaceRequest(2);
  forgetBackendWorkspace(2);
  finishOld();
  expect(getWorkspaceChanges().pending).toBe(true);
  finishNew();
  expect(getWorkspaceChanges().pending).toBe(false);
});

it('invalidates a discard approval when an edit happens while the prompt is open', () => {
  markWorkspaceChanged('first');
  const captured = captureWorkspaceRevision();
  markWorkspaceChanged('unseen edit');
  expect(discardWorkspaceChanges(captured)).toBe(false);
  expect(getWorkspaceChanges().dirty).toBe(true);
  expect(discardWorkspaceChanges(captureWorkspaceRevision())).toBe(true);
  expect(getWorkspaceChanges().dirty).toBe(false);
});

it('restores a persisted snapshot and guards edits made during project import', () => {
  observeBackendWorkspace(state(0));
  const captured = captureWorkspaceRevision();
  observeBackendWorkspace(state(1));
  expect(isWorkspaceCaptureCurrent(captured, state(1))).toBe(true);
  markWorkspaceChanged('draft during import');
  expect(isWorkspaceCaptureCurrent(captured, state(1))).toBe(false);
  markWorkspaceRestored(state(1));
  expect(getWorkspaceChanges().dirty).toBe(false);
});

it('acknowledges an executed discard without hiding edits made after approval', () => {
  markWorkspaceChanged('approved draft');
  const approved = captureWorkspaceRevision();
  // A failed/rejected native operation does not call the acknowledgement.
  expect(getWorkspaceChanges().dirty).toBe(true);
  markWorkspaceChanged('later draft');
  expect(acknowledgeWorkspaceDiscarded(approved)).toBe(false);
  expect(getWorkspaceChanges().dirty).toBe(true);
  const latest = captureWorkspaceRevision();
  forgetBackendWorkspace(2);
  expect(acknowledgeWorkspaceDiscarded(latest)).toBe(true);
});
