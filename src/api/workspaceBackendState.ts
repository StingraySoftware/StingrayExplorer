import { apiClient } from './client';
import { captureBackendEpoch, isBackendEpochCurrent } from './backendEpoch';
import { observeBackendWorkspace, type BackendWorkspaceState } from './workspaceChanges';

let requestSequence = 0;
let acceptedSequence = 0;
let acceptedState: { epochVersion: number; state: BackendWorkspaceState } | null = null;

export function detachedBackendWorkspaceState(state: BackendWorkspaceState): BackendWorkspaceState {
  return Object.freeze({
    backend_session_id: state.backend_session_id,
    state_revision: state.state_revision,
    has_data: state.has_data,
    active_jobs: state.active_jobs ?? 0,
    counts: Object.freeze({ ...state.counts }),
  });
}

export function sameBackendWorkspaceState(first: BackendWorkspaceState, second: BackendWorkspaceState): boolean {
  const keys = Object.keys(first.counts);
  return first.backend_session_id === second.backend_session_id &&
    first.state_revision === second.state_revision && first.has_data === second.has_data &&
    (first.active_jobs ?? 0) === (second.active_jobs ?? 0) &&
    keys.length === Object.keys(second.counts).length &&
    keys.every((key) => Object.hasOwn(second.counts, key) && first.counts[key] === second.counts[key]);
}

/** Validate authority metadata before it can affect the workspace guard. */
export function validateBackendWorkspaceState(state: BackendWorkspaceState): void {
  if (typeof state.backend_session_id !== 'string' || !state.backend_session_id.trim() ||
    !Number.isSafeInteger(state.state_revision) || state.state_revision < 0 || typeof state.has_data !== 'boolean' ||
    (state.active_jobs !== undefined && (!Number.isSafeInteger(state.active_jobs) || state.active_jobs < 0)) ||
    !state.counts || typeof state.counts !== 'object' || Array.isArray(state.counts) ||
    Object.values(state.counts).some((count) => !Number.isSafeInteger(count) || count < 0)) {
    throw new Error('The backend returned an invalid workspace status.');
  }
}

/** Always check before a destructive action; polling alone is insufficient. */
export async function refreshWorkspaceBackendState(): Promise<BackendWorkspaceState> {
  const epoch = captureBackendEpoch();
  const request = ++requestSequence;
  const response = await apiClient.get<BackendWorkspaceState>('/api/projects/status');
  if (!isBackendEpochCurrent(epoch)) throw new Error('The backend changed while checking unsaved work.');
  if (!response.success || !response.data) throw new Error(response.message || 'The workspace could not be checked.');
  const state = response.data;
  validateBackendWorkspaceState(state);
  if (request < acceptedSequence) {
    // Request order does not establish when the server captured its state.
    // Reuse only an identical validated observation from this same lifetime;
    // any disagreement, including newer publications, still fails closed.
    if (acceptedState?.epochVersion === epoch.version && sameBackendWorkspaceState(state, acceptedState.state)) {
      return detachedBackendWorkspaceState(acceptedState.state);
    }
    throw new Error('A newer workspace check completed. Try again.');
  }
  acceptedSequence = request;
  const snapshot = detachedBackendWorkspaceState(state);
  acceptedState = { epochVersion: epoch.version, state: snapshot };
  observeBackendWorkspace(snapshot);
  return detachedBackendWorkspaceState(snapshot);
}
