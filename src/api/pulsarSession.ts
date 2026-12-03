import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch, type BackendEpoch } from './backendEpoch';
import { onProjectRestored } from './projectResults';
import type { Job } from '@/types/job';
import { readWorkspaceField, subscribeWorkspaceFields } from './workspaceSession';

export type PulsarOperation = 'search' | 'fold' | 'phaseogram';
export const PULSAR_LABELS = { search: 'Pulsar Period Search', fold: 'Pulsar Phase Folding', phaseogram: 'Pulsar Phaseogram' } as const;
export const PULSAR_WORKSPACE_KEYS = { search: 'Pulsar/Search', fold: 'Pulsar/Folding', phaseogram: 'Pulsar/Phaseogram' } as const;

function createPulsarSession() {
  let sourceKey = '';
  let revision = 0;
  let sequence = 0;
  let activeRun = 0;
  let job: Job | null = null;
  const listeners = new Set<() => void>();
  const publish = (next: Job | null) => { job = next; for (const listener of [...listeners]) listener(); };
  return {
    selectSource(key: string): void { if (key !== sourceKey) { sourceKey = key; revision += 1; } },
    captureSource(key: string): { key: string; revision: number } { return { key, revision }; },
    isSourceCurrent(source: { key: string; revision: number }): boolean { return source.key === sourceKey && source.revision === revision; },
    invalidateSource(): void { revision += 1; },
    job: () => job,
    subscribe(listener: () => void): () => void { listeners.add(listener); return () => { listeners.delete(listener); }; },
    begin(): { sequence: number; epoch: BackendEpoch } {
      activeRun = ++sequence; publish(null); return { sequence: activeRun, epoch: captureBackendEpoch() };
    },
    updateJob(run: { sequence: number; epoch: BackendEpoch }, next: Job): void {
      if (run.sequence === activeRun && isBackendEpochCurrent(run.epoch)) publish(next);
    },
    invalidate(): void { revision += 1; activeRun = ++sequence; publish(null); },
  };
}

export const pulsarSessions = { search: createPulsarSession(), fold: createPulsarSession(), phaseogram: createPulsarSession() };
const selectedSources: Record<PulsarOperation, string> = { search: '', fold: '', phaseogram: '' };
// Source authority belongs to the workspace even while its page is detached.
// Observe changes directly so an A → B → A draft edit cannot revive a run.
subscribeWorkspaceFields(() => {
  for (const operation of Object.keys(pulsarSessions) as PulsarOperation[]) {
    const draft = readWorkspaceField(`${PULSAR_WORKSPACE_KEYS[operation]}:draft`);
    const selected = draft !== null && typeof draft === 'object' && !Array.isArray(draft)
      ? (draft as Record<string, unknown>).selectedSource : '';
    const value = typeof selected === 'string' ? selected : '';
    if (selectedSources[operation] !== value) {
      selectedSources[operation] = value;
      pulsarSessions[operation].selectSource(JSON.stringify([captureBackendEpoch().version, value]));
    }
  }
});
const invalidate = () => { for (const session of Object.values(pulsarSessions)) session.invalidate(); };
subscribeBackendEpoch(invalidate);
onProjectRestored(invalidate);
