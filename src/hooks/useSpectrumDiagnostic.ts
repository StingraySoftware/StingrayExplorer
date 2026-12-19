import { useCallback, useEffect, useInsertionEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { ApiResponse } from '@/api/client';
import { analysisFailure } from '@/api/analysisFailure';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { beginWorkspaceRequest } from '@/api/workspaceChanges';
import {
  diagnosticKey, diagnosticEntry, diagnosticRestorationRevision,
  rememberDiagnostic, subscribeDiagnostics, type DiagnosticKind,
} from '@/api/diagnosticResults';

interface DiagnosticSource {
  workspaceKey: string;
  kind: DiagnosticKind;
  spectrumName: string;
  resultId?: string;
  available: boolean;
}

/** Bind every diagnostic request and saved annotation to an immutable parent. */
export function useSpectrumDiagnostic<T extends { name: string; result_id: string }>(source: DiagnosticSource) {
  const restoration = useSyncExternalStore(subscribeDiagnostics,
    diagnosticRestorationRevision, diagnosticRestorationRevision);
  const epoch = captureBackendEpoch();
  const key = source.resultId
    ? diagnosticKey(source.workspaceKey, source.kind, source.spectrumName, source.resultId)
    : '';
  const [storedContext, setStoredContext] = useState({ key, available: source.available, lifetime: 0 });
  let context = storedContext;
  if (context.key !== key || context.available !== source.available) {
    context = { key, available: source.available, lifetime: storedContext.lifetime + 1 };
    setStoredContext(context);
  }
  const latest = useRef(context);
  const sequence = useRef(0);
  const mounted = useRef(true);
  useInsertionEffect(() => {
    if (latest.current !== context) {
      sequence.current += 1;
      latest.current = context;
    }
  }, [context]);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; sequence.current += 1; };
  }, []);

  const [attempt, setAttempt] = useState<{
    key: string; lifetime: number; restoration: number; epochVersion: number; loading: boolean; error: string | null;
  } | null>(null);
  const readEntry = useCallback(() => diagnosticEntry(key), [key]);
  const entry = useSyncExternalStore(subscribeDiagnostics, readEntry, readEntry);
  const record = useMemo(() => entry ? {
    result: structuredClone(entry.record.result) as { data: T; inputs: Readonly<Record<string, unknown>> },
    warnings: [...entry.record.warnings],
  } : null, [entry]);
  const currentAttempt = attempt?.key === key && attempt?.lifetime === context.lifetime &&
    attempt?.restoration === restoration && attempt?.epochVersion === epoch.version && epoch.isReady;

  const run = useCallback(async (
    call: () => Promise<ApiResponse<T>>,
    inputs: Record<string, unknown>,
    fallbackError: string,
  ): Promise<boolean> => {
    if (!mounted.current || !source.available || !source.resultId || !key ||
      latest.current.key !== key || !latest.current.available) return false;
    const epoch = captureBackendEpoch();
    if (!isBackendEpochCurrent(epoch)) return false;
    const request = ++sequence.current;
    const lifetime = latest.current.lifetime;
    const restoreVersion = diagnosticRestorationRevision();
    const submittedInputs = structuredClone(inputs);
    const isCurrent = (): boolean => mounted.current && request === sequence.current &&
      latest.current.key === key && latest.current.available && latest.current.lifetime === lifetime &&
      restoreVersion === diagnosticRestorationRevision() && isBackendEpochCurrent(epoch);
    const attemptIdentity = { key, lifetime, restoration: restoreVersion, epochVersion: epoch.version };
    setAttempt({ ...attemptIdentity, loading: true, error: null });
    const finishRequest = beginWorkspaceRequest(epoch.version);
    try {
      const response = await call();
      if (!isCurrent()) return false;
      if (response.success && response.data) {
        if (response.data.name !== source.spectrumName || response.data.result_id !== source.resultId) {
          throw new Error('The diagnostic response belongs to a different spectrum. Run it again for the displayed result.');
        }
        rememberDiagnostic({
          workspaceKey: source.workspaceKey, kind: source.kind,
          parentName: source.spectrumName, parentResultId: source.resultId,
          data: response.data, inputs: submittedInputs,
        }, response.warnings ?? []);
        setAttempt({ ...attemptIdentity, loading: false, error: null });
        return true;
      }
      setAttempt({ ...attemptIdentity, loading: false,
        error: analysisFailure(response, fallbackError) });
    } catch (error) {
      if (!isCurrent()) return false;
      setAttempt({ ...attemptIdentity, loading: false,
        error: error instanceof Error ? error.message : String(error) });
    } finally {
      finishRequest();
    }
    return false;
  }, [key, source.available, source.resultId, source.spectrumName, source.workspaceKey, source.kind]);

  return {
    data: record?.result.data ?? null,
    inputs: record?.result.inputs ?? null,
    warnings: record?.warnings ?? [],
    stale: entry ? entry.record.stale || !isBackendEpochCurrent(entry.epoch) : false,
    loading: currentAttempt && source.available ? attempt.loading : false,
    error: currentAttempt ? attempt.error : null,
    run,
  };
}
