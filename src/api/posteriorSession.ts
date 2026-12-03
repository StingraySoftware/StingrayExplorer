import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch, type BackendEpoch } from './backendEpoch';
import { onProjectRestored } from './projectResults';
import type { Job } from '@/types/job';

export const PSD_POSTERIOR_ANALYSIS_LABEL = 'PSD Posterior';
export const PSD_POSTERIOR_WORKSPACE_KEY = 'Modeling/PSD Posterior';

let sourceKey = '';
let sourceRevision = 0;
let runSequence = 0;
let activeRun = 0;
let job: Job | null = null;
const listeners = new Set<() => void>();

/** Re-selecting A after B creates new authority, even if A has the same ID. */
export function selectPosteriorSource(key: string): void {
  if (key !== sourceKey) { sourceKey = key; sourceRevision += 1; }
}
export function capturePosteriorSource(key: string): { key: string; revision: number } {
  return { key, revision: sourceRevision };
}
export function isPosteriorSourceCurrent(source: { key: string; revision: number }): boolean {
  return source.key === sourceKey && source.revision === sourceRevision;
}
export function invalidatePosteriorSource(): void { sourceRevision += 1; }
function publishJob(next: Job | null): void {
  job = next;
  for (const listener of [...listeners]) listener();
}
export function posteriorJob(): Job | null { return job; }
export function subscribePosteriorJob(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export function beginPosteriorJob(): { sequence: number; epoch: BackendEpoch } {
  activeRun = ++runSequence;
  publishJob(null);
  return { sequence: activeRun, epoch: captureBackendEpoch() };
}
export function updatePosteriorJob(run: { sequence: number; epoch: BackendEpoch }, next: Job): void {
  if (run.sequence === activeRun && isBackendEpochCurrent(run.epoch)) publishJob(next);
}
function invalidate(): void {
  sourceRevision += 1;
  activeRun = ++runSequence;
  publishJob(null);
}
subscribeBackendEpoch(invalidate);
onProjectRestored(invalidate);
