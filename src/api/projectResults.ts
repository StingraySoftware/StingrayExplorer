import type { Job } from '@/types/job';
import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch, type BackendEpoch } from './backendEpoch';
import { beginWorkspaceRequest, markWorkspaceChanged } from './workspaceChanges';
import { isDiagnosticRecordKey, restoreDiagnostics, savedDiagnostics } from './diagnosticResults';

export interface SavedAnalysis {
  result: unknown;
  resultInputs: Readonly<Record<string, unknown>> | null;
  resultIdentity: { resultId: string | null; backendGeneration: number | null; backendSessionId: string | null; completedAt: string } | null;
  warnings: string[];
  stale: boolean;
}
interface AnalysisSnapshot {
  record: SavedAnalysis;
  epoch: ReturnType<typeof captureBackendEpoch>;
}

export type AnalysisProgress = Pick<Job, 'id' | 'status' | 'progress' | 'progress_message'>;

export interface AnalysisRuntimeState {
  job?: AnalysisProgress;
  result: unknown | null;
  resultInputs: Readonly<Record<string, unknown>> | null;
  resultIdentity: Readonly<NonNullable<SavedAnalysis['resultIdentity']>> | null;
  resultEpoch: BackendEpoch | null;
  running: boolean;
  error: string | null;
  warnings: string[];
  resultWarnings: string[];
  previous: boolean;
  stale: boolean;
}

export interface AnalysisRequest {
  readonly label: string;
  readonly sequence: number;
  readonly epoch: BackendEpoch;
}

const results = new Map<string, AnalysisSnapshot>();
const runtimeStates = new Map<string, AnalysisRuntimeState>();
const requests = new Map<string, AnalysisRequest>();
const requestFinalizers = new Map<AnalysisRequest, () => void>();
const analysisListeners = new Map<string, Set<() => void>>();
let requestSequence = 0;
const listeners = new Set<() => void>();

function finishRequest(request: AnalysisRequest | undefined): void {
  if (!request) return;
  if (requests.get(request.label) === request) requests.delete(request.label);
  const finish = requestFinalizers.get(request);
  requestFinalizers.delete(request);
  finish?.();
}

function emptyRuntimeState(): AnalysisRuntimeState {
  return {
    result: null, resultInputs: null, resultIdentity: null, resultEpoch: null,
    running: false, error: null, warnings: [], resultWarnings: [], previous: false, stale: false,
  };
}

function freezeInputs<T>(value: T): T {
  if (value !== null && typeof value === 'object' && !Object.isFrozen(value)) {
    for (const child of Object.values(value)) freezeInputs(child);
    Object.freeze(value);
  }
  return value;
}

function runtimeState(record: SavedAnalysis, epoch: BackendEpoch): AnalysisRuntimeState {
  // The renderer owns its view copy; plotting libraries may mutate numeric
  // arrays, but that cannot rewrite the separately stored project snapshot.
  const result = structuredClone(record.result);
  const embedded = result !== null && typeof result === 'object' && 'warnings' in result
    ? (result as { warnings?: unknown }).warnings : [];
  const embeddedWarnings = Array.isArray(embedded) ? embedded : [];
  const warnings = [...new Set(record.warnings ?? [])]
    .filter((warning) => !embeddedWarnings.includes(warning));
  return {
    ...emptyRuntimeState(), result,
    resultInputs: freezeInputs(structuredClone(record.resultInputs ?? null)),
    resultIdentity: record.resultIdentity ? Object.freeze(structuredClone(record.resultIdentity)) : null,
    resultEpoch: { ...epoch }, warnings, resultWarnings: warnings,
    stale: record.stale || !isBackendEpochCurrent(epoch),
  };
}

function notifyAnalysis(label: string): void {
  for (const listener of [...(analysisListeners.get(label) ?? [])]) listener();
}

function publishResult(label: string, record: SavedAnalysis, epoch: BackendEpoch): void {
  const copy = structuredClone(record);
  const state = runtimeState(copy, epoch);
  results.set(label, { record: copy, epoch: { ...epoch } });
  runtimeStates.set(label, state);
  markWorkspaceChanged('Analysis result');
  finishRequest(requests.get(label));
  notifyAnalysis(label);
}

export function rememberAnalysis(label: string, record: SavedAnalysis): void {
  publishResult(label, record, captureBackendEpoch());
}

/** Stable shared snapshot: a view can detach without abandoning its request. */
export function analysisRuntimeState(label: string): AnalysisRuntimeState {
  let state = runtimeStates.get(label);
  if (!state) {
    const saved = results.get(label);
    state = saved ? runtimeState(saved.record, saved.epoch) : emptyRuntimeState();
    runtimeStates.set(label, state);
  }
  const pending = requests.get(label);
  const invalidRequest = pending !== undefined && !isBackendEpochCurrent(pending.epoch);
  const invalidResult = state.result !== null && state.resultEpoch !== null &&
    !isBackendEpochCurrent(state.resultEpoch);
  if (invalidRequest || (invalidResult && !state.stale)) {
    state = {
      ...state, job: invalidRequest ? undefined : state.job, running: invalidRequest ? false : state.running,
      error: invalidRequest ? null : state.error, stale: state.stale || invalidResult,
    };
    runtimeStates.set(label, state);
    if (invalidRequest) finishRequest(pending);
  }
  return state;
}

export function subscribeAnalysis(label: string, listener: () => void): () => void {
  let subscribers = analysisListeners.get(label);
  if (!subscribers) {
    subscribers = new Set();
    analysisListeners.set(label, subscribers);
  }
  subscribers.add(listener);
  return () => {
    subscribers.delete(listener);
    if (!subscribers.size) analysisListeners.delete(label);
  };
}

export function beginAnalysisRequest(label: string): AnalysisRequest {
  const current = analysisRuntimeState(label);
  const request = { label, sequence: ++requestSequence, epoch: captureBackendEpoch() };
  const previous = requests.get(label);
  // Track the complete shared lifetime, including SSE waits and result reads
  // between the API client's individual requests. Detaching a view leaves it
  // pending; superseding this request ends only this ownership token.
  requestFinalizers.set(request, beginWorkspaceRequest(request.epoch.version));
  requests.set(label, request);
  // The failure marker belongs to the attempt whose error we are clearing.
  // Keep the last result, its warnings and its original backend lifetime.
  runtimeStates.set(label, {
    ...current, job: undefined, running: true, error: null, previous: false, warnings: current.resultWarnings,
  });
  finishRequest(previous);
  notifyAnalysis(label);
  return request;
}

export function isAnalysisRequestCurrent(request: AnalysisRequest): boolean {
  if (requests.get(request.label) === request && !isBackendEpochCurrent(request.epoch)) {
    analysisRuntimeState(request.label);
  }
  return requests.get(request.label) === request && isBackendEpochCurrent(request.epoch);
}

/** Polls follow their original request across navigation, never a later run. */
export function reportAnalysisJob(request: AnalysisRequest, job: AnalysisProgress): void {
  if (!isAnalysisRequestCurrent(request)) return;
  const current = analysisRuntimeState(request.label);
  const { id, status, progress, progress_message } = job;
  const previous = current.job;
  if (previous?.id === id && previous.status === status &&
      previous.progress === progress && previous.progress_message === progress_message) return;
  runtimeStates.set(request.label, { ...current, job: { id, status, progress, progress_message } });
  notifyAnalysis(request.label);
}

export function acceptAnalysisResult(request: AnalysisRequest, record: SavedAnalysis): boolean {
  if (!isAnalysisRequestCurrent(request)) return false;
  publishResult(request.label, record, request.epoch);
  return true;
}

export function failAnalysisRequest(request: AnalysisRequest, error: string, warnings: string[] = []): boolean {
  if (!isAnalysisRequestCurrent(request)) return false;
  const current = analysisRuntimeState(request.label);
  runtimeStates.set(request.label, {
    ...current, job: undefined, running: false, error, previous: current.result !== null,
    warnings: [...new Set([...current.resultWarnings, ...warnings])],
  });
  finishRequest(request);
  notifyAnalysis(request.label);
  return true;
}

export function analysisBackendUnavailable(label: string, error: string): void {
  const pending = requests.get(label);
  const current = analysisRuntimeState(label);
  runtimeStates.set(label, {
    ...current, job: undefined, running: false, error, previous: current.result !== null,
    warnings: current.resultWarnings,
  });
  finishRequest(pending);
  notifyAnalysis(label);
}
export function forgetAnalysis(label: string): void {
  const pending = requests.get(label);
  runtimeStates.set(label, emptyRuntimeState());
  if (results.delete(label)) markWorkspaceChanged('Analysis result removed');
  finishRequest(pending);
  notifyAnalysis(label);
}
export function savedAnalyses(): Record<string, SavedAnalysis> {
  return {
    ...Object.fromEntries([...results].map(([label, { record, epoch }]) => [label, {
      ...structuredClone(record), stale: record.stale || !isBackendEpochCurrent(epoch),
    }])),
    ...savedDiagnostics(),
  };
}
/** A detached runtime snapshot retains its original backend lifetime on remount. */
export function rememberedAnalysisSnapshot(label: string): AnalysisSnapshot | undefined {
  const item = results.get(label);
  if (!item) return undefined;
  return {
    record: { ...structuredClone(item.record), stale: item.record.stale || !isBackendEpochCurrent(item.epoch) },
    epoch: { ...item.epoch },
  };
}
export function restoredAnalysis(label: string): SavedAnalysis | undefined {
  return rememberedAnalysisSnapshot(label)?.record;
}

function normalizeAnalysisRecord(record: SavedAnalysis): SavedAnalysis {
  if ((record.resultInputs !== undefined && record.resultInputs !== null &&
    (typeof record.resultInputs !== 'object' || Array.isArray(record.resultInputs))) ||
    (record.warnings !== undefined && (!Array.isArray(record.warnings) ||
      record.warnings.some((warning) => typeof warning !== 'string'))) ||
    (record.stale !== undefined && typeof record.stale !== 'boolean')) {
    throw new Error('Invalid saved analysis metadata');
  }
  const identity = record.resultIdentity;
  if (identity !== undefined && identity !== null) {
    if (typeof identity !== 'object' || Array.isArray(identity) ||
      [identity.resultId, identity.backendSessionId].some((value) =>
        value !== undefined && value !== null && typeof value !== 'string') ||
      (identity.backendGeneration !== undefined && identity.backendGeneration !== null &&
        (!Number.isSafeInteger(identity.backendGeneration) || identity.backendGeneration < 0)) ||
      (identity.completedAt !== undefined && typeof identity.completedAt !== 'string')) {
      throw new Error('Invalid saved analysis identity');
    }
  }
  return {
    ...record,
    resultInputs: record.resultInputs ?? null,
    resultIdentity: identity ? {
      ...identity,
      resultId: identity.resultId ?? null,
      backendGeneration: identity.backendGeneration ?? null,
      backendSessionId: identity.backendSessionId ?? null,
      completedAt: identity.completedAt ?? '',
    } : null,
    warnings: record.warnings ?? [],
    stale: record.stale ?? false,
  };
}

export function restoreAnalyses(records: Record<string, SavedAnalysis>): void {
  if (!records || typeof records !== 'object' || Array.isArray(records)) {
    throw new Error('Invalid saved analysis records');
  }
  const next = new Map<string, AnalysisSnapshot>();
  const nextRuntime = new Map<string, AnalysisRuntimeState>();
  const diagnostics: Record<string, SavedAnalysis> = {};
  const epoch = captureBackendEpoch();
  for (const [label, record] of Object.entries(records)) {
    if (!record || typeof record !== 'object' || Array.isArray(record) ||
      !Object.prototype.hasOwnProperty.call(record, 'result')) throw new Error('Invalid saved analysis record');
    let copy = structuredClone(record);
    if (isDiagnosticRecordKey(label)) {
      diagnostics[label] = copy;
      continue;
    }
    copy = normalizeAnalysisRecord(copy);
    if (copy.resultIdentity) copy.resultIdentity.backendGeneration = epoch.generation;
    // A project preserves historical calculations. Reopening displays their
    // original values without granting old result handles authority to run
    // new derivations; current loaded inputs remain available for new runs.
    copy.stale = true;
    next.set(label, { record: copy, epoch: { ...epoch } });
    // Prepare view copies and frozen metadata before swapping either store.
    // Even malformed legacy metadata must leave the live workspace intact.
    nextRuntime.set(label, runtimeState(copy, epoch));
  }
  restoreDiagnostics(diagnostics);
  const previousRequests = [...requests.values()];
  requests.clear();
  results.clear();
  runtimeStates.clear();
  for (const [label, snapshot] of next) {
    results.set(label, snapshot);
  }
  for (const [label, state] of nextRuntime) runtimeStates.set(label, state);
  for (const request of previousRequests) finishRequest(request);
  for (const label of [...analysisListeners.keys()]) notifyAnalysis(label);
  for (const notify of [...listeners]) notify();
}
export function onProjectRestored(notify: () => void): () => void {
  listeners.add(notify);
  return () => { listeners.delete(notify); };
}

subscribeBackendEpoch(() => {
  // Backend changes can arrive while every analysis page is unmounted. End
  // obsolete shared ownership immediately, rather than wait for a view read.
  for (const label of new Set([...runtimeStates.keys(), ...requests.keys()])) {
    const previous = runtimeStates.get(label);
    if (analysisRuntimeState(label) !== previous) notifyAnalysis(label);
  }
});
