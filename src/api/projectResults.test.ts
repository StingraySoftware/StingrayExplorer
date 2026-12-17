import { afterEach, expect, it } from 'vitest';
import { captureBackendEpoch, publishBackendEpoch, subscribeBackendEpoch } from './backendEpoch';
import {
  acceptAnalysisResult, analysisRuntimeState, reportAnalysisJob, beginAnalysisRequest, failAnalysisRequest,
  forgetAnalysis, rememberAnalysis, restoredAnalysis, restoreAnalyses, savedAnalyses, onProjectRestored,
} from './projectResults';
import { beginWorkspaceRequest, captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from './workspaceChanges';
import { diagnosticKey, diagnosticResult, rememberDiagnostic } from './diagnosticResults';
const record = { result: { power: [1, 2], parameters: { dt: .1 } }, resultInputs: { name: 'source', dt: .1 }, resultIdentity: { resultId: 'saved-id', backendGeneration: 1, backendSessionId: 'historical-session', completedAt: 'original-time' }, warnings: [], stale: false };
afterEach(() => { restoreAnalyses({}); publishBackendEpoch(null, true); });
it('owns input/result snapshots and marks records stale across a backend restart', () => {
  publishBackendEpoch(1, true);
  rememberAnalysis('Power spectrum', record);
  const exported = savedAnalyses();
  (exported['Power spectrum'].result as {power: number[]}).power[0] = 99;
  expect((savedAnalyses()['Power spectrum'].result as {power: number[]}).power[0]).toBe(1);
  publishBackendEpoch(2, true);
  expect(savedAnalyses()['Power spectrum'].stale).toBe(true);
});
it('reopens records as read-only while preserving scientific result identity', () => {
  publishBackendEpoch(3, true);
  let notified = 0;
  const stop = onProjectRestored(() => { notified++; });
  restoreAnalyses({ 'Power spectrum': record });
  const restored = restoredAnalysis('Power spectrum');
  expect(restored?.resultInputs).toEqual(record.resultInputs);
  expect(restored?.resultIdentity).toEqual({ ...record.resultIdentity, backendGeneration: captureBackendEpoch().generation });
  expect(restored?.stale).toBe(true);
  expect(notified).toBe(1);
  stop();
});

it('hydrates current successful snapshots and retains old snapshots as stale after a same-generation restart', () => {
  publishBackendEpoch(1, true);
  rememberAnalysis('Power spectrum', record);
  expect(restoredAnalysis('Power spectrum')?.stale).toBe(false);
  publishBackendEpoch(1, false);
  publishBackendEpoch(1, true);
  const old = restoredAnalysis('Power spectrum');
  expect(old?.stale).toBe(true);
  expect(old?.resultIdentity?.backendSessionId).toBe('historical-session');
  expect(old?.resultInputs).toEqual(record.resultInputs);
  expect(analysisRuntimeState('Power spectrum').stale).toBe(true);
});

it('uses shared request ownership so a newer view supersedes an earlier pending computation', () => {
  publishBackendEpoch(1, true);
  const old = beginAnalysisRequest('Power spectrum');
  const latest = beginAnalysisRequest('Power spectrum');
  expect(analysisRuntimeState('Power spectrum').running).toBe(true);
  expect(acceptAnalysisResult(old, record)).toBe(false);
  expect(acceptAnalysisResult(latest, record)).toBe(true);
  expect(analysisRuntimeState('Power spectrum').running).toBe(false);
  expect(restoredAnalysis('Power spectrum')?.resultIdentity?.resultId).toBe('saved-id');
});

it('rejects old pending completions after reset, restoration or backend replacement', () => {
  publishBackendEpoch(1, true);
  const reset = beginAnalysisRequest('Power spectrum');
  forgetAnalysis('Power spectrum');
  expect(acceptAnalysisResult(reset, record)).toBe(false);
  const restore = beginAnalysisRequest('Power spectrum');
  restoreAnalyses({});
  expect(acceptAnalysisResult(restore, record)).toBe(false);
  const restart = beginAnalysisRequest('Power spectrum');
  publishBackendEpoch(2, true);
  expect(failAnalysisRequest(restart, 'obsolete failure')).toBe(false);
  expect(acceptAnalysisResult(restart, record)).toBe(false);
  expect(analysisRuntimeState('Power spectrum').running).toBe(false);
  expect(savedAnalyses()).toEqual({});
});

it('marks accepted results and explicit removal as edits, but hydration, failures and restore stay clean', () => {
  publishBackendEpoch(1, true);
  resetWorkspaceChanges();
  restoreAnalyses({ 'Power spectrum': record });
  expect(getWorkspaceChanges().dirty).toBe(false);
  restoredAnalysis('Power spectrum');
  analysisRuntimeState('Power spectrum');
  expect(getWorkspaceChanges().dirty).toBe(false);
  const failed = beginAnalysisRequest('Power spectrum');
  failAnalysisRequest(failed, 'bad settings');
  expect(getWorkspaceChanges().dirty).toBe(false);
  const accepted = beginAnalysisRequest('Power spectrum');
  acceptAnalysisResult(accepted, record);
  expect(getWorkspaceChanges().dirty).toBe(true);
  markWorkspaceSaved(captureWorkspaceRevision());
  forgetAnalysis('Power spectrum');
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('round trips diagnostic records separately and restores them before regular analysis listeners', () => {
  publishBackendEpoch(1, true);
  rememberAnalysis('Power spectrum', record);
  rememberDiagnostic({
    workspaceKey: 'Power spectrum', kind: 'band-rms',
    parentName: 'ps', parentResultId: 'saved-id',
    data: { name: 'ps', result_id: 'saved-id', rms: 0.1 },
    inputs: { min_freq: 1, max_freq: 2 },
  }, ['Band advisory']);
  const key = diagnosticKey('Power spectrum', 'band-rms', 'ps', 'saved-id');
  const saved = savedAnalyses();
  expect(saved[key].warnings).toEqual(['Band advisory']);
  let diagnosticAtNotification: unknown;
  const stop = onProjectRestored(() => { diagnosticAtNotification = diagnosticResult(key); });
  restoreAnalyses(saved);
  expect(diagnosticAtNotification).toEqual(expect.objectContaining({
    warnings: ['Band advisory'], stale: true,
  }));
  expect(diagnosticResult(key)?.result.parentResultId).toBe('saved-id');
  expect(restoredAnalysis('Power spectrum')?.stale).toBe(true);
  expect(restoredAnalysis(key)).toBeUndefined();
  stop();
});

it('does not partially restore or cancel pending work when a diagnostic record is invalid', () => {
  publishBackendEpoch(1, true);
  rememberAnalysis('Power spectrum', record);
  const pending = beginAnalysisRequest('Power spectrum');
  const invalid = { ...record, result: { schema: 'invalid diagnostic' } };
  expect(() => restoreAnalyses({
    Replacement: { ...record, result: { power: [99] } },
    '__diagnostic__:invalid': invalid,
  })).toThrow('Invalid saved diagnostic record');
  expect(restoredAnalysis('Replacement')).toBeUndefined();
  expect(restoredAnalysis('Power spectrum')?.result).toEqual(record.result);
  expect(acceptAnalysisResult(pending, record)).toBe(true);
});

it('tracks the whole shared request between background submission and final-result reads', () => {
  publishBackendEpoch(1, true);
  const submissionFinished = beginWorkspaceRequest(captureBackendEpoch().version);
  const pending = beginAnalysisRequest('Power spectrum');
  submissionFinished();
  // No individual API request remains while an SSE wrapper awaits a result.
  expect(getWorkspaceChanges().pending).toBe(true);
  expect(acceptAnalysisResult(pending, record)).toBe(true);
  expect(getWorkspaceChanges().pending).toBe(false);
  expect(acceptAnalysisResult(pending, record)).toBe(false);
  expect(getWorkspaceChanges().pending).toBe(false);
});

it('releases pending ownership immediately after reset, project restore and an epoch change without a mounted reader', () => {
  publishBackendEpoch(1, true);
  beginAnalysisRequest('Power spectrum');
  expect(getWorkspaceChanges().pending).toBe(true);
  forgetAnalysis('Power spectrum');
  expect(getWorkspaceChanges().pending).toBe(false);
  beginAnalysisRequest('Power spectrum');
  restoreAnalyses({});
  expect(getWorkspaceChanges().pending).toBe(false);
  const old = beginAnalysisRequest('Power spectrum');
  publishBackendEpoch(1, false);
  expect(getWorkspaceChanges().pending).toBe(false);
  publishBackendEpoch(1, true);
  const current = beginAnalysisRequest('Power spectrum');
  expect(acceptAnalysisResult(old, record)).toBe(false);
  expect(getWorkspaceChanges().pending).toBe(true);
  expect(failAnalysisRequest(current, 'Rejected')).toBe(true);
  expect(getWorkspaceChanges().pending).toBe(false);
});

it('publishes actual backend epoch changes once and supports listener cleanup', () => {
  publishBackendEpoch(1, true);
  let calls = 0;
  const stop = subscribeBackendEpoch(() => { calls += 1; });
  publishBackendEpoch(1, true);
  expect(calls).toBe(0);
  publishBackendEpoch(2, false);
  expect(calls).toBe(1);
  stop();
  publishBackendEpoch(2, true);
  expect(calls).toBe(1);
});

it.each([
  { warnings: [{}] },
  { warnings: null },
  { resultInputs: [] },
  { resultIdentity: { resultId: {} } },
  { resultIdentity: { backendSessionId: [] } },
  { resultIdentity: { backendGeneration: -1 } },
  { resultIdentity: { completedAt: {} } },
  { stale: 'no' },
])('rejects invalid normal metadata atomically: %j', (metadata) => {
  publishBackendEpoch(1, true);
  rememberAnalysis('Power spectrum', record);
  const pending = beginAnalysisRequest('Power spectrum');
  expect(() => restoreAnalyses({
    Replacement: { ...record, result: { power: [99] } },
    Invalid: { ...record, ...metadata } as never,
  })).toThrow(/Invalid saved analysis/);
  expect(restoredAnalysis('Replacement')).toBeUndefined();
  expect(restoredAnalysis('Power spectrum')?.resultIdentity?.resultId).toBe('saved-id');
  expect(getWorkspaceChanges().pending).toBe(true);
  expect(acceptAnalysisResult(pending, record)).toBe(true);
});

it('normalizes missing legacy wrapper metadata before restoring a read-only view', () => {
  restoreAnalyses({ Legacy: { result: { power: [1] } } as never });
  expect(analysisRuntimeState('Legacy')).toEqual(expect.objectContaining({
    result: { power: [1] }, resultInputs: null, resultIdentity: null,
    warnings: [], resultWarnings: [], stale: true, running: false,
  }));
});

it('keeps progress with the live request across remounts, never in the saved result', () => {
  const label = 'Averaged Power Spectrum';
  publishBackendEpoch(4, true);
  rememberAnalysis(label, record);
  const old = beginAnalysisRequest(label);
  const update = { id: 'one', progress: 0.3, status: 'running' as const, progress_message: 'FFT' };
  reportAnalysisJob(old, update);
  expect(analysisRuntimeState(label).job).toEqual(update);
  expect(savedAnalyses()[label]).not.toHaveProperty('job');
  const current = beginAnalysisRequest(label);
  expect(analysisRuntimeState(label).job).toBeUndefined();
  reportAnalysisJob(current, { ...update, id: 'two' });
  reportAnalysisJob(old, update);
  expect(analysisRuntimeState(label).job?.id).toBe('two');
  failAnalysisRequest(current, 'Cancelled');
  expect(analysisRuntimeState(label).job).toBeUndefined();
  expect(analysisRuntimeState(label).result).toEqual(record.result);
  expect(analysisRuntimeState(label).previous).toBe(true);
  const last = beginAnalysisRequest(label);
  reportAnalysisJob(last, update);
  publishBackendEpoch(5, true);
  reportAnalysisJob(last, update);
  expect(analysisRuntimeState(label).job).toBeUndefined();
  expect(analysisRuntimeState(label).stale).toBe(true);
});
