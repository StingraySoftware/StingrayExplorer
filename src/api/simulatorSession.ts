import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch, type BackendEpoch } from './backendEpoch';
import { onProjectRestored } from './projectResults';
import type { Job } from '@/types/job';

export const OBSERVATION_ANALYSIS_LABEL = 'Simulated Observation';
export const OBSERVATION_WORKSPACE_KEY = 'Simulator/Observation';
export const RECOVERY_ANALYSIS_LABEL = 'Injection Recovery';
export const RECOVERY_WORKSPACE_KEY = 'Simulator/Injection Recovery';

function createSimulatorSession() {
  let sourceKey = '';
  let revision = 0;
  let sequence = 0;
  let activeRun = 0;
  let job: Job | null = null;
  const listeners = new Set<() => void>();
  const publishJob = (next: Job | null) => {
    job = next;
    for (const listener of [...listeners]) listener();
  };
  return {
    selectSource(key: string): void {
      if (key !== sourceKey) { sourceKey = key; revision += 1; }
    },
    captureSource(key: string): { key: string; revision: number } { return { key, revision }; },
    isSourceCurrent(source: { key: string; revision: number }): boolean {
      return source.key === sourceKey && source.revision === revision;
    },
    invalidateSource(): void { revision += 1; },
    job: () => job,
    subscribe(listener: () => void): () => void {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    begin(): { sequence: number; epoch: BackendEpoch } {
      activeRun = ++sequence;
      publishJob(null);
      return { sequence: activeRun, epoch: captureBackendEpoch() };
    },
    updateJob(run: { sequence: number; epoch: BackendEpoch }, next: Job): void {
      if (run.sequence === activeRun && isBackendEpochCurrent(run.epoch)) publishJob(next);
    },
    invalidate(): void {
      revision += 1;
      activeRun = ++sequence;
      publishJob(null);
    },
  };
}

export const observationSession = createSimulatorSession();
export const recoverySession = createSimulatorSession();
function invalidateSessions(): void { observationSession.invalidate(); recoverySession.invalidate(); }
subscribeBackendEpoch(invalidateSessions);
onProjectRestored(invalidateSessions);
