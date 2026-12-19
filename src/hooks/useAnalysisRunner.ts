import { useCallback, useEffect, useInsertionEffect, useRef, useSyncExternalStore } from 'react';
import {
  acceptAnalysisResult,
  analysisBackendUnavailable,
  analysisRuntimeState,
  beginAnalysisRequest,
  failAnalysisRequest,
  forgetAnalysis,
  isAnalysisRequestCurrent,
  reportAnalysisJob,
  type AnalysisProgress,
  subscribeAnalysis,
} from '@/api/projectResults';
import { ApiResponse } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { useBackendContext } from '@/context/BackendContext';
import { useUIStore } from '@/store/uiStore';

export type AnalysisResultStatus = 'empty' | 'current' | 'previous' | 'stale';

export interface AnalysisResultIdentity {
  resultId: string | null;
  backendGeneration: number | null;
  backendSessionId: string | null;
  completedAt: string;
}

function freezeSnapshot<T>(value: T): T {
  if (value !== null && typeof value === 'object' && !Object.isFrozen(value)) {
    for (const child of Object.values(value)) freezeSnapshot(child);
    Object.freeze(value);
  }
  return value;
}

function originalInputs(inputs?: Record<string, unknown>): Readonly<Record<string, unknown>> | null {
  return inputs === undefined ? null : freezeSnapshot(structuredClone(inputs));
}

function resultField(value: unknown, key: string): string | null {
  if (value === null || typeof value !== 'object') return null;
  const record = value as Record<string, unknown>;
  if (typeof record[key] === 'string') return record[key];
  for (const nested of ['identity', 'provenance']) {
    const block = record[nested];
    if (block !== null && typeof block === 'object' &&
        typeof (block as Record<string, unknown>)[key] === 'string') {
      return (block as Record<string, string>)[key];
    }
  }
  return null;
}

function provenanceInputs(value: unknown): Readonly<Record<string, unknown>> | null {
  if (value === null || typeof value !== 'object' || !('provenance' in value)) return null;
  const provenance = (value as { provenance: unknown }).provenance;
  return provenance !== null && typeof provenance === 'object' && !Array.isArray(provenance)
    ? originalInputs(provenance as Record<string, unknown>)
    : null;
}

/** Share each result and pending request across views of the same analysis. */
export function useAnalysisRunner<T>(label: string) {
  const addNotification = useUIStore((state) => state.addNotification);
  const backend = useBackendContext();
  const latestBackend = useRef(backend);
  useInsertionEffect(() => {
    latestBackend.current = backend;
  });
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const subscribe = useCallback((listener: () => void) => subscribeAnalysis(label, listener), [label]);
  const read = useCallback(() => analysisRuntimeState(label), [label]);
  const state = useSyncExternalStore(subscribe, read, read);

  const runWithProgress = useCallback(async (
    call: (onJob: (job: AnalysisProgress) => void) => Promise<ApiResponse<T>>,
    inputs?: Record<string, unknown>
  ): Promise<void> => {
    // Pending work belongs to the shared workspace, but a detached view must
    // not start a new request or cancel work owned by a replacement view.
    if (!mounted.current) return;
    const source = latestBackend.current;
    const epoch = captureBackendEpoch();
    const managed = source.generation !== null;
    const available = !managed || (source.isReady && epoch.isReady &&
      (epoch.generation === null || epoch.generation === source.generation));
    if (!available) {
      analysisBackendUnavailable(label, 'The backend is not ready. Wait for it to reconnect before running an analysis.');
      return;
    }
    const request = beginAnalysisRequest(label);
    try {
      // Request ownership lives in the shared store. Leaving the page detaches
      // only its view; a valid completion still belongs to this workspace.
      const submittedInputs = originalInputs(inputs);
      const response = await call((job) => reportAnalysisJob(request, job));
      if (!isAnalysisRequestCurrent(request)) return;
      if (response.success && response.data != null) {
        // A result stored under an output name carries the stored record's
        // identity beside its data, so pages can tell that record from a later
        // one stored under the same name.
        const stored = response.stored_result;
        const identity = {
          resultId: resultField(response.data, 'result_id') ?? stored?.result_id ?? crypto.randomUUID(),
          backendGeneration: source.generation,
          backendSessionId: resultField(response.data, 'backend_session_id') ??
            stored?.backend_session_id ?? null,
          completedAt: resultField(response.data, 'created_at') ?? stored?.created_at ??
            new Date().toISOString(),
        };
        const accepted = acceptAnalysisResult(request, {
          result: response.data,
          resultInputs: submittedInputs ?? provenanceInputs(response.data),
          resultIdentity: identity,
          warnings: response.warnings ?? [],
          stale: false,
        });
        if (accepted && mounted.current) addNotification({
          type: 'success', title: label, message: response.message || 'Done',
        });
      } else {
        // ErrorHandler returns a user message alongside a diagnostic string
        // containing exception type, request context and dataset names.
        // Other endpoints may put the actionable detail only in error.
        const message = response.error?.startsWith('Exception:') && response.message
          ? response.message
          : response.error || response.message || 'Operation failed';
        const accepted = failAnalysisRequest(request, message, response.warnings ?? []);
        if (accepted && mounted.current) addNotification({ type: 'error', title: label, message });
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      const accepted = failAnalysisRequest(request, message);
      if (accepted && mounted.current) addNotification({ type: 'error', title: label, message });
    }
  }, [label, addNotification]);

  const run = useCallback((
    call: () => Promise<ApiResponse<T>>, inputs?: Record<string, unknown>
  ) => runWithProgress(() => call(), inputs), [runWithProgress]);

  const reset = useCallback((): void => { forgetAnalysis(label); }, [label]);
  const epoch = captureBackendEpoch();
  const backendAvailable = backend.generation === null || (backend.isReady && epoch.isReady &&
    (epoch.generation === null || epoch.generation === backend.generation));
  const resultStale = state.result !== null && (state.stale ||
    (state.resultIdentity?.backendGeneration !== null &&
      (!backend.isReady || state.resultIdentity?.backendGeneration !== backend.generation ||
        (state.resultEpoch !== null && !isBackendEpochCurrent(state.resultEpoch)))));
  const resultStatus: AnalysisResultStatus = state.result === null ? 'empty'
    : resultStale ? 'stale' : state.previous ? 'previous' : 'current';

  return {
    result: state.result as T | null,
    resultInputs: state.resultInputs,
    resultIdentity: state.resultIdentity,
    resultStatus,
    resultStale,
    stale: resultStale,
    backendAvailable,
    running: state.running,
    error: state.error,
    warnings: state.warnings,
    run,
    runWithProgress,
    job: state.job,
    reset,
  };
}
