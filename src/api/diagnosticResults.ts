import { captureBackendEpoch, isBackendEpochCurrent, type BackendEpoch } from './backendEpoch';
import type { SavedAnalysis } from './projectResults';
import { markWorkspaceChanged } from './workspaceChanges';

export const DIAGNOSTIC_RECORD_PREFIX = '__diagnostic__:';
export type DiagnosticKind = 'white-noise' | 'band-rms' | 'significance' | 'modulation-upper-limit';

export interface DiagnosticResult<T = unknown> {
  schema: 'stingray-explorer.diagnostic.v1';
  workspaceKey: string;
  kind: DiagnosticKind;
  parentName: string;
  parentResultId: string;
  data: T;
  inputs: Readonly<Record<string, unknown>>;
  completedAt: string;
}

export interface DiagnosticEntry {
  record: SavedAnalysis;
  epoch: BackendEpoch;
}

const kinds = new Set<DiagnosticKind>(['white-noise', 'band-rms', 'significance', 'modulation-upper-limit']);
let entries = new Map<string, DiagnosticEntry>();
let revision = 0;
let restoration = 0;
const listeners = new Set<() => void>();

export function diagnosticKey(workspaceKey: string, kind: DiagnosticKind, parentName: string, parentResultId: string): string {
  return DIAGNOSTIC_RECORD_PREFIX + JSON.stringify([workspaceKey, kind, parentName, parentResultId]);
}

export function isDiagnosticRecordKey(key: string): boolean {
  return key.startsWith(DIAGNOSTIC_RECORD_PREFIX);
}

export function diagnosticRevision(): number { return revision; }
export function diagnosticRestorationRevision(): number { return restoration; }
/** Stable external-store snapshot; consumers clone before presenting data. */
export function diagnosticEntry(key: string): Readonly<DiagnosticEntry> | null { return entries.get(key) ?? null; }
export function subscribeDiagnostics(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function notify(): void {
  revision += 1;
  for (const listener of listeners) listener();
}

export function diagnosticResult<T>(key: string): { result: DiagnosticResult<T>; warnings: string[]; stale: boolean } | null {
  const entry = entries.get(key);
  if (!entry) return null;
  return {
    result: structuredClone(entry.record.result) as DiagnosticResult<T>,
    warnings: [...entry.record.warnings],
    stale: entry.record.stale || !isBackendEpochCurrent(entry.epoch),
  };
}

export function rememberDiagnostic<T>(
  result: Omit<DiagnosticResult<T>, 'schema' | 'completedAt'>,
  warnings: string[],
): void {
  const completedAt = new Date().toISOString();
  const epoch = captureBackendEpoch();
  const key = diagnosticKey(result.workspaceKey, result.kind, result.parentName, result.parentResultId);
  entries.set(key, {
    epoch,
    record: {
      result: structuredClone({ ...result, schema: 'stingray-explorer.diagnostic.v1', completedAt }),
      resultInputs: structuredClone(result.inputs),
      resultIdentity: {
        resultId: crypto.randomUUID(), backendGeneration: epoch.generation,
        backendSessionId: null, completedAt,
      },
      warnings: [...new Set(warnings)],
      stale: false,
    },
  });
  markWorkspaceChanged('Scientific diagnostic completed');
  notify();
}

export function savedDiagnostics(): Record<string, SavedAnalysis> {
  return Object.fromEntries([...entries].map(([key, entry]) => [key, {
    ...structuredClone(entry.record),
    stale: entry.record.stale || !isBackendEpochCurrent(entry.epoch),
  }]));
}

/** Validate the entire restored batch before replacing any live record. */
export function restoreDiagnostics(records: Record<string, SavedAnalysis>): void {
  const restored = new Map<string, DiagnosticEntry>();
  const epoch = captureBackendEpoch();
  for (const [key, record] of Object.entries(records)) {
    const result = record?.result as Partial<DiagnosticResult> | undefined;
    const data = result?.data as { name?: unknown; result_id?: unknown } | null | undefined;
    if (!isDiagnosticRecordKey(key) || !result || result.schema !== 'stingray-explorer.diagnostic.v1' ||
      typeof result.workspaceKey !== 'string' || typeof result.parentName !== 'string' ||
      typeof result.parentResultId !== 'string' || !result.parentResultId ||
      !kinds.has(result.kind as DiagnosticKind) || !result.inputs || Array.isArray(result.inputs) ||
      typeof result.inputs !== 'object' || !data || typeof data !== 'object' ||
      data.name !== result.parentName || data.result_id !== result.parentResultId ||
      typeof result.completedAt !== 'string' ||
      !Array.isArray(record.warnings) || record.warnings.some((warning) => typeof warning !== 'string') ||
      key !== diagnosticKey(result.workspaceKey, result.kind as DiagnosticKind, result.parentName, result.parentResultId)) {
      throw new Error('Invalid saved diagnostic record');
    }
    const copy = structuredClone(record);
    // Saved diagnostics describe the frozen parent, rather than authority to
    // calculate with an object in the current scientific backend.
    copy.stale = true;
    restored.set(key, { record: copy, epoch });
  }
  entries = restored;
  restoration += 1;
  notify();
}

export function clearDiagnostics(): void { restoreDiagnostics({}); }
