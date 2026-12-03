import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch, type BackendEpoch } from './backendEpoch';
import { onProjectRestored } from './projectResults';
import type { Job } from '@/types/job';

export const PSD_FIT_ANALYSIS_LABEL = 'PSD Fitting';
export const PSD_FIT_WORKSPACE_KEY = 'Modeling/PSD Fitting';

let sourceKey = '';
let sourceRevision = 0;
let runSequence = 0;
let activeRun = 0;
let job: Job | null = null;
const listeners = new Set<() => void>();

/** Selecting A → B → A must not revive a request submitted for the first A. */
export function selectModelingSource(key: string): number {
  if (sourceKey !== key) {
    sourceKey = key;
    sourceRevision += 1;
  }
  return sourceRevision;
}
export function captureModelingSource(key: string): { key: string; revision: number } {
  return { key, revision: sourceRevision };
}
export function isModelingSourceCurrent(source: { key: string; revision: number }): boolean {
  return source.key === sourceKey && source.revision === sourceRevision;
}
export function invalidateModelingSource(): void { sourceRevision += 1; }
function publishJob(next: Job | null): void {
  job = next;
  for (const listener of [...listeners]) listener();
}
export function modelingJob(): Job | null { return job; }
export function subscribeModelingJob(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export function beginModelingJob(): { sequence: number; epoch: BackendEpoch } {
  activeRun = ++runSequence;
  publishJob(null);
  return { sequence: activeRun, epoch: captureBackendEpoch() };
}
export function updateModelingJob(run: { sequence: number; epoch: BackendEpoch }, next: Job): void {
  if (run.sequence === activeRun && isBackendEpochCurrent(run.epoch)) publishJob(next);
}
function invalidate(): void {
  sourceRevision += 1;
  activeRun = ++runSequence;
  publishJob(null);
}
subscribeBackendEpoch(invalidate);
onProjectRestored(invalidate);
