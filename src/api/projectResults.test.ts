import { afterEach, expect, it } from 'vitest';
import powerCapture from '@/test/rxtePower.json';
import identityCapture from '@/test/rxteIdentity.json';
import dynamicalCapture from '@/test/rxteDynamical.json';
import lifecycleCapture from '@/test/rxteJobLifecycle.json';
import { captureBackendEpoch, publishBackendEpoch, subscribeBackendEpoch } from './backendEpoch';
import {
  acceptAnalysisResult, analysisRuntimeState, reportAnalysisJob, beginAnalysisRequest, failAnalysisRequest,
  forgetAnalysis, rememberAnalysis, restoredAnalysis, restoreAnalyses, savedAnalyses, onProjectRestored, type AnalysisProgress,
} from './projectResults';
import { beginWorkspaceRequest, captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from './workspaceChanges';
import { diagnosticKey, diagnosticResult, rememberDiagnostic } from './diagnosticResults';
// Products and job updates were captured through the real routes for the
// measured RXTE M82 observation and independently checked by backend tests.
const powerLabel = 'Averaged Power Spectrum';
const dynamicLabel = 'Dynamical Power Spectrum';
const power = powerCapture.averaged;
const dynamical = dynamicalCapture.data;
const record = {
  result: power,
  resultInputs: { operation: power.operation, ...powerCapture.request },
  resultIdentity: {
    resultId: power.result_id, backendGeneration: 1,
    backendSessionId: power.backend_session_id, completedAt: power.created_at,
  },
  warnings: power.warnings, stale: false,
};
const dynamicRecord = {
  result: dynamical,
  resultInputs: { operation: dynamical.operation, ...dynamicalCapture.request },
  resultIdentity: {
    resultId: dynamical.result_id, backendGeneration: 4,
    backendSessionId: dynamical.backend_session_id, completedAt: dynamical.created_at,
  },
  warnings: dynamicalCapture.warnings, stale: false,
};
const band = powerCapture['band-rms'];
const bandWarnings = [
  'All power spectral bins have M<30. The error bars on the rms might be wrong. ' +
  'In some cases one might try to increase the number of segments, for example ' +
  'by reducing the segment size, in order to obtain at least 30 segments.',
];
const bandKey = diagnosticKey(powerLabel, 'band-rms', band.name, band.result_id);
const failureMessage = lifecycleCapture.jobs.failed.at(-1)?.job.error;
if (!failureMessage) throw new Error('Missing captured analysis failure');
const cancelledMessage = lifecycleCapture.jobs.cancelled.at(-1)?.job.progress_message;
if (!cancelledMessage) throw new Error('Missing captured analysis cancellation');

function rememberBand() {
  rememberDiagnostic({
    workspaceKey: powerLabel, kind: 'band-rms', parentName: band.name, parentResultId: band.result_id,
    data: band,
    inputs: { name: band.name, expected_result_id: band.result_id, min_freq: band.band[0], max_freq: band.band[1], noise: band.noise },
  }, bandWarnings);
}
afterEach(() => { restoreAnalyses({}); publishBackendEpoch(null, true); });
it('owns input/result snapshots and marks records stale across a backend restart', () => {
  publishBackendEpoch(1, true);
  rememberAnalysis(powerLabel, record);
  const exported = savedAnalyses();
  (exported[powerLabel].result as typeof power).power[0] = power.power[1];
  (exported[powerLabel].resultInputs as { dt: number }).dt = identityCapture.products.original.request.dt;
  expect(savedAnalyses()[powerLabel].result).toEqual(power);
  expect(savedAnalyses()[powerLabel].resultInputs).toEqual(record.resultInputs);
  publishBackendEpoch(2, true);
  expect(savedAnalyses()[powerLabel].stale).toBe(true);
});
it('reopens records as read-only while preserving scientific result identity', () => {
  publishBackendEpoch(3, true);
  let notified = 0;
  const stop = onProjectRestored(() => { notified++; });
  restoreAnalyses({ [powerLabel]: record });
  const restored = restoredAnalysis(powerLabel);
  expect(restored?.resultInputs).toEqual(record.resultInputs);
  expect(restored?.resultIdentity).toEqual({ ...record.resultIdentity, backendGeneration: captureBackendEpoch().generation });
  expect(restored?.stale).toBe(true);
  expect(notified).toBe(1);
  stop();
});

it('hydrates current successful snapshots and retains old snapshots as stale after a same-generation restart', () => {
  publishBackendEpoch(1, true);
  rememberAnalysis(powerLabel, record);
  expect(restoredAnalysis(powerLabel)?.stale).toBe(false);
  publishBackendEpoch(1, false);
  publishBackendEpoch(1, true);
  const old = restoredAnalysis(powerLabel);
  expect(old?.stale).toBe(true);
  expect(old?.resultIdentity?.backendSessionId).toBe(power.backend_session_id);
  expect(old?.resultInputs).toEqual(record.resultInputs);
  expect(analysisRuntimeState(powerLabel).stale).toBe(true);
});

it('uses shared request ownership so a newer view supersedes an earlier pending computation', () => {
  publishBackendEpoch(1, true);
  const old = beginAnalysisRequest(powerLabel);
  const latest = beginAnalysisRequest(powerLabel);
  expect(analysisRuntimeState(powerLabel).running).toBe(true);
  expect(acceptAnalysisResult(old, record)).toBe(false);
  expect(acceptAnalysisResult(latest, record)).toBe(true);
  expect(analysisRuntimeState(powerLabel).running).toBe(false);
  expect(restoredAnalysis(powerLabel)?.resultIdentity?.resultId).toBe(power.result_id);
});

it('rejects old pending completions after reset, restoration or backend replacement', () => {
  publishBackendEpoch(1, true);
  const reset = beginAnalysisRequest(powerLabel);
  forgetAnalysis(powerLabel);
  expect(acceptAnalysisResult(reset, record)).toBe(false);
  const restore = beginAnalysisRequest(powerLabel);
  restoreAnalyses({});
  expect(acceptAnalysisResult(restore, record)).toBe(false);
  const restart = beginAnalysisRequest(powerLabel);
  publishBackendEpoch(2, true);
  expect(failAnalysisRequest(restart, failureMessage)).toBe(false);
  expect(acceptAnalysisResult(restart, record)).toBe(false);
  expect(analysisRuntimeState(powerLabel).running).toBe(false);
  expect(savedAnalyses()).toEqual({});
});

it('marks accepted results and explicit removal as edits, but hydration, failures and restore stay clean', () => {
  publishBackendEpoch(1, true);
  resetWorkspaceChanges();
  restoreAnalyses({ [powerLabel]: record });
  expect(getWorkspaceChanges().dirty).toBe(false);
  restoredAnalysis(powerLabel);
  analysisRuntimeState(powerLabel);
  expect(getWorkspaceChanges().dirty).toBe(false);
  const failed = beginAnalysisRequest(powerLabel);
  failAnalysisRequest(failed, failureMessage);
  expect(getWorkspaceChanges().dirty).toBe(false);
  const accepted = beginAnalysisRequest(powerLabel);
  acceptAnalysisResult(accepted, record);
  expect(getWorkspaceChanges().dirty).toBe(true);
  markWorkspaceSaved(captureWorkspaceRevision());
  forgetAnalysis(powerLabel);
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('round trips diagnostic records separately and restores them before regular analysis listeners', () => {
  publishBackendEpoch(1, true);
  rememberAnalysis(powerLabel, record);
  rememberBand();
  const saved = savedAnalyses();
  expect(saved[bandKey].warnings).toEqual(bandWarnings);
  let diagnosticAtNotification: unknown;
  const stop = onProjectRestored(() => { diagnosticAtNotification = diagnosticResult(bandKey); });
  restoreAnalyses(saved);
  expect(diagnosticAtNotification).toEqual(expect.objectContaining({
    result: expect.objectContaining({ data: band, inputs: saved[bandKey].resultInputs }),
    warnings: bandWarnings, stale: true,
  }));
  expect(diagnosticResult(bandKey)?.result.parentResultId).toBe(power.result_id);
  expect(restoredAnalysis(powerLabel)?.stale).toBe(true);
  expect(restoredAnalysis(bandKey)).toBeUndefined();
  stop();
});

it.each([
  { description: 'invalid schema', key: bandKey, corruption: { schema: 'invalid diagnostic' } },
  { description: 'mismatched parent result', key: bandKey, corruption: { parentResultId: identityCapture.products.original.product.result_id } },
  { description: 'invalid key', key: '__diagnostic__:invalid', corruption: {} },
])('does not partially restore or cancel pending work for a diagnostic with $description', ({key, corruption}) => {
  publishBackendEpoch(1, true);
  rememberAnalysis(powerLabel, record);
  rememberBand();
  const saved = savedAnalyses();
  const pending = beginAnalysisRequest(powerLabel);
  const invalid = { ...saved[bandKey], result: { ...(saved[bandKey].result as object), ...corruption } };
  expect(() => restoreAnalyses({
    [dynamicLabel]: dynamicRecord,
    [key]: invalid,
  })).toThrow('Invalid saved diagnostic record');
  expect(restoredAnalysis(dynamicLabel)).toBeUndefined();
  expect(restoredAnalysis(powerLabel)?.result).toEqual(record.result);
  expect(diagnosticResult(bandKey)?.result.data).toEqual(band);
  expect(getWorkspaceChanges().pending).toBe(true);
  expect(acceptAnalysisResult(pending, record)).toBe(true);
});

it('tracks the whole shared request between background submission and final-result reads', () => {
  publishBackendEpoch(1, true);
  const submissionFinished = beginWorkspaceRequest(captureBackendEpoch().version);
  const pending = beginAnalysisRequest(powerLabel);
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
  beginAnalysisRequest(powerLabel);
  expect(getWorkspaceChanges().pending).toBe(true);
  forgetAnalysis(powerLabel);
  expect(getWorkspaceChanges().pending).toBe(false);
  beginAnalysisRequest(powerLabel);
  restoreAnalyses({});
  expect(getWorkspaceChanges().pending).toBe(false);
  const old = beginAnalysisRequest(powerLabel);
  publishBackendEpoch(1, false);
  expect(getWorkspaceChanges().pending).toBe(false);
  publishBackendEpoch(1, true);
  const current = beginAnalysisRequest(powerLabel);
  expect(acceptAnalysisResult(old, record)).toBe(false);
  expect(getWorkspaceChanges().pending).toBe(true);
  expect(failAnalysisRequest(current, failureMessage)).toBe(true);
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
  { resultIdentity: { ...record.resultIdentity, resultId: {} } },
  { resultIdentity: { ...record.resultIdentity, backendSessionId: [] } },
  { resultIdentity: { ...record.resultIdentity, backendGeneration: -1 } },
  { resultIdentity: { ...record.resultIdentity, completedAt: {} } },
  { stale: 'no' },
])('rejects invalid normal metadata atomically: %j', (metadata) => {
  publishBackendEpoch(1, true);
  rememberAnalysis(powerLabel, record);
  const pending = beginAnalysisRequest(powerLabel);
  expect(() => restoreAnalyses({
    [dynamicLabel]: dynamicRecord,
    Invalid: { ...record, ...metadata } as never,
  })).toThrow(/Invalid saved analysis/);
  expect(restoredAnalysis(dynamicLabel)).toBeUndefined();
  expect(restoredAnalysis(powerLabel)?.resultIdentity?.resultId).toBe(power.result_id);
  expect(getWorkspaceChanges().pending).toBe(true);
  expect(acceptAnalysisResult(pending, record)).toBe(true);
});

it('normalizes missing legacy wrapper metadata before restoring a read-only view', () => {
  restoreAnalyses({ [powerLabel]: { result: power } as never });
  expect(analysisRuntimeState(powerLabel)).toEqual(expect.objectContaining({
    result: power, resultInputs: null, resultIdentity: null,
    warnings: [], resultWarnings: [], stale: true, running: false,
  }));
});

it('keeps progress with the live request across remounts, never in the saved result', () => {
  const [update, nextUpdate] = [lifecycleCapture.jobs.completed, lifecycleCapture.jobs.completed_alt].map((events): AnalysisProgress => {
    const job = events.find(event => event.type === 'job_progress' && event.job.progress === 0.3)?.job;
    if (!job || job.status !== 'running') throw new Error('Missing captured running job update');
    const { id, status, progress, progress_message } = job;
    return { id, status, progress, progress_message };
  });
  const label = dynamicLabel;
  publishBackendEpoch(4, true);
  rememberAnalysis(label, dynamicRecord);
  const old = beginAnalysisRequest(label);
  reportAnalysisJob(old, update);
  expect(analysisRuntimeState(label).job).toEqual(update);
  expect(savedAnalyses()[label]).not.toHaveProperty('job');
  const current = beginAnalysisRequest(label);
  expect(analysisRuntimeState(label).job).toBeUndefined();
  reportAnalysisJob(current, nextUpdate);
  reportAnalysisJob(old, update);
  expect(analysisRuntimeState(label).job).toEqual(nextUpdate);
  failAnalysisRequest(current, cancelledMessage);
  expect(analysisRuntimeState(label).job).toBeUndefined();
  expect(analysisRuntimeState(label).result).toEqual(dynamicRecord.result);
  expect(analysisRuntimeState(label).previous).toBe(true);
  const last = beginAnalysisRequest(label);
  reportAnalysisJob(last, update);
  publishBackendEpoch(5, true);
  reportAnalysisJob(last, update);
  expect(analysisRuntimeState(label).job).toBeUndefined();
  expect(analysisRuntimeState(label).stale).toBe(true);
});
