/** Unsaved edits and backend publications, independent of mounted pages. */
export interface BackendWorkspaceReceipt {
  backend_session_id: string;
  state_revision: number;
}

export interface BackendWorkspaceState extends BackendWorkspaceReceipt {
  has_data: boolean;
  counts: Record<string, number>;
  active_jobs?: number;
}

export interface WorkspaceChanges {
  revision: number;
  savedRevision: number;
  dirty: boolean;
  /** A project save/open is in progress and cannot be discarded midway. */
  busy: boolean;
  /** Analyses or loads may still produce results; finish them before saving. */
  pending: boolean;
}

let revision = 0;
let editRevision = 0;
let savedEditRevision = 0;
let savedRevision = 0;
let backendSession: string | null = null;
let backendRevision = 0;
let savedBackendRevision = 0;
let activeJobs = 0;
const operations = new Set<object>();
const requests = new Set<{ epochVersion?: number }>();
const captures = new Map<number, number>();
const listeners = new Set<() => void>();
let snapshot: WorkspaceChanges = {
  revision: 0, savedRevision: 0, dirty: false, busy: false, pending: false,
};

function publish(): void {
  const pending = requests.size > 0 || activeJobs > 0;
  const next: WorkspaceChanges = {
    revision,
    savedRevision,
    dirty: editRevision !== savedEditRevision || backendRevision !== savedBackendRevision || pending,
    busy: operations.size > 0,
    pending,
  };
  if (Object.keys(next).every((key) => next[key as keyof WorkspaceChanges] === snapshot[key as keyof WorkspaceChanges])) return;
  snapshot = Object.freeze(next);
  for (const listener of listeners) listener();
}

export function getWorkspaceChanges(): WorkspaceChanges { return snapshot; }

export function subscribeWorkspaceChanges(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function markWorkspaceChanged(_reason?: string): void {
  editRevision += 1;
  revision += 1;
  publish();
}

export function captureWorkspaceRevision(): number {
  captures.set(revision, editRevision);
  // Only a bounded number of concurrent saves/confirmation dialogs is useful.
  while (captures.size > 256) captures.delete(captures.keys().next().value!);
  return revision;
}

/** An import may advance the backend, but must not replace newer UI edits. */
export function isWorkspaceCaptureCurrent(capturedRevision: number, receipt?: BackendWorkspaceReceipt): boolean {
  if (captures.get(capturedRevision) !== editRevision || requests.size > 0 || activeJobs > 0) return false;
  if (!receipt) return capturedRevision === revision;
  return Number.isSafeInteger(receipt.state_revision) && receipt.state_revision >= 0 &&
    (backendSession === null || backendSession === receipt.backend_session_id) &&
    backendRevision <= receipt.state_revision;
}

function acknowledgeBackend(receipt: BackendWorkspaceReceipt): boolean {
  if (!Number.isSafeInteger(receipt.state_revision) || receipt.state_revision < 0 || !receipt.backend_session_id) return false;
  if (backendSession !== null && backendSession !== receipt.backend_session_id) return false;
  backendSession = receipt.backend_session_id;
  backendRevision = Math.max(backendRevision, receipt.state_revision);
  savedBackendRevision = receipt.state_revision;
  return true;
}

/** A save acknowledges its captured edits, never edits made while it ran. */
export function markWorkspaceSaved(capturedRevision: number, receipt?: BackendWorkspaceReceipt): boolean {
  const capturedEdits = captures.get(capturedRevision);
  if (capturedEdits === undefined || (receipt && !acknowledgeBackend(receipt))) return false;
  savedEditRevision = Math.max(savedEditRevision, capturedEdits);
  savedRevision = Math.max(savedRevision, capturedRevision);
  captures.delete(capturedRevision);
  publish();
  return !snapshot.dirty;
}

/** Call only after a project has been successfully restored without new edits. */
export function markWorkspaceRestored(receipt?: BackendWorkspaceReceipt): void {
  if (receipt && !acknowledgeBackend(receipt)) {
    markWorkspaceChanged('Project restored into another backend');
    return;
  }
  editRevision += 1;
  savedEditRevision = editRevision;
  revision += 1;
  savedRevision = revision;
  captures.clear();
  publish();
}

export function discardWorkspaceChanges(capturedRevision: number): boolean {
  if (capturedRevision !== revision) return false;
  savedEditRevision = editRevision;
  savedBackendRevision = backendRevision;
  savedRevision = revision;
  captures.delete(capturedRevision);
  publish();
  return true;
}

/** Acknowledge only approved edits after main confirms execution succeeded. */
export function acknowledgeWorkspaceDiscarded(capturedRevision: number): boolean {
  const capturedEdits = captures.get(capturedRevision);
  if (capturedEdits === undefined) return false;
  savedEditRevision = Math.max(savedEditRevision, capturedEdits);
  savedRevision = Math.max(savedRevision, capturedRevision);
  captures.delete(capturedRevision);
  publish();
  return !snapshot.dirty;
}

function begin<T extends object>(tracked: Set<T>, token: T): () => void {
  tracked.add(token);
  revision += 1;
  publish();
  return () => {
    if (!tracked.delete(token)) return;
    revision += 1;
    publish();
  };
}

export function beginWorkspaceOperation(_reason?: string): () => void {
  return begin(operations, {});
}

export function beginWorkspaceRequest(epochVersion?: number): () => void {
  return begin(requests, { epochVersion });
}

/** Ignore out-of-order polling responses within one backend session. */
export function observeBackendWorkspace(state: BackendWorkspaceState): void {
  if (!state.backend_session_id || !Number.isSafeInteger(state.state_revision) || state.state_revision < 0) return;
  const jobs = Math.max(0, state.active_jobs ?? 0);
  if (backendSession !== state.backend_session_id) {
    backendSession = state.backend_session_id;
    backendRevision = state.state_revision;
    savedBackendRevision = state.has_data ? -1 : state.state_revision;
  } else {
    if (state.state_revision < backendRevision) return;
    if (state.state_revision === backendRevision && jobs === activeJobs) return;
    backendRevision = state.state_revision;
  }
  activeJobs = jobs;
  revision += 1;
  publish();
}

/** Old requests have no authority or pending work in a replacement process. */
export function forgetBackendWorkspace(currentEpochVersion?: number): void {
  backendSession = null;
  backendRevision = 0;
  savedBackendRevision = 0;
  activeJobs = 0;
  for (const request of requests) {
    if (currentEpochVersion === undefined || request.epochVersion !== currentEpochVersion) requests.delete(request);
  }
  revision += 1;
  publish();
}

/** Test/session initialization; production restoration uses the methods above. */
export function resetWorkspaceChanges(): void {
  revision = 0;
  editRevision = 0;
  savedEditRevision = 0;
  savedRevision = 0;
  backendSession = null;
  backendRevision = 0;
  savedBackendRevision = 0;
  activeJobs = 0;
  operations.clear();
  requests.clear();
  captures.clear();
  publish();
}
