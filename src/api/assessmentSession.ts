import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch, type BackendEpoch } from './backendEpoch';
import { onProjectRestored } from './projectResults';
import type { Job } from '@/types/job';

export const PSD_ASSESSMENT_ANALYSIS_LABEL = 'PSD Assessment';
export const PSD_ASSESSMENT_WORKSPACE_KEY = 'Modeling/PSD Assessment';

let sourceKey = '';
let sourceRevision = 0;
let runSequence = 0;
let activeRun = 0;
let job: Job | null = null;
const listeners = new Set<() => void>();

/** All three selected scientific parents jointly authorize an assessment. */
export function selectAssessmentSource(key: string): void {
  if (key !== sourceKey) { sourceKey = key; sourceRevision += 1; }
}
export function captureAssessmentSource(key: string): { key: string; revision: number } {
  return { key, revision: sourceRevision };
}
export function isAssessmentSourceCurrent(source: { key: string; revision: number }): boolean {
  return source.key === sourceKey && source.revision === sourceRevision;
}
export function invalidateAssessmentSource(): void { sourceRevision += 1; }
function publishJob(next: Job | null): void {
  job = next;
  for (const listener of [...listeners]) listener();
}
export function assessmentJob(): Job | null { return job; }
export function subscribeAssessmentJob(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export function beginAssessmentJob(): { sequence: number; epoch: BackendEpoch } {
  activeRun = ++runSequence;
  publishJob(null);
  return { sequence: activeRun, epoch: captureBackendEpoch() };
}
export function updateAssessmentJob(run: { sequence: number; epoch: BackendEpoch }, next: Job): void {
  if (run.sequence === activeRun && isBackendEpochCurrent(run.epoch)) publishJob(next);
}
function invalidate(): void {
  sourceRevision += 1;
  activeRun = ++runSequence;
  publishJob(null);
}
subscribeBackendEpoch(invalidate);
onProjectRestored(invalidate);
