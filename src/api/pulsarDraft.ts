import { useCallback, useSyncExternalStore } from 'react';
import { readWorkspaceField, setWorkspaceFields, subscribeWorkspaceFields } from './workspaceSession';
import { PULSAR_WORKSPACE_KEYS, type PulsarOperation } from './pulsarSession';

export const PULSAR_DRAFT_KEYS = {
  search: `${PULSAR_WORKSPACE_KEYS.search}:draft`,
  fold: `${PULSAR_WORKSPACE_KEYS.fold}:draft`,
  phaseogram: `${PULSAR_WORKSPACE_KEYS.phaseogram}:draft`,
} as const;

export interface PulsarDraft {
  selectedSource: string;
  outputName: string;
  referenceTime: string;
  spinEphemeris: string;
  frequency: string;
  fdot: string;
  fddot: string;
  nbin: string;
  nt: string;
  frequencyMin: string;
  frequencyMax: string;
  frequencyCount: string;
  method: string;
  nharm: string;
  measureArrivals: string;
  refinePeak: string;
  calibration: string;
  simulations: string;
  seed: string;
}
const optionalControls = { spinEphemeris: '', fdot: '0', fddot: '0', calibration: 'off', refinePeak: 'off', measureArrivals: 'off', simulations: '99', seed: '1' };
export const PULSAR_DEFAULTS: Record<PulsarOperation, PulsarDraft> = {
  search: { selectedSource: '', outputName: 'pulsar_search', referenceTime: '', ...optionalControls, frequency: '1', nbin: '32', nt: '32', frequencyMin: '0.9', frequencyMax: '1.1', frequencyCount: '101', method: 'epoch_folding', nharm: '2' },
  fold: { selectedSource: '', outputName: 'pulsar_fold', referenceTime: '', ...optionalControls, frequency: '1', nbin: '32', nt: '32', frequencyMin: '0.9', frequencyMax: '1.1', frequencyCount: '101', method: 'epoch_folding', nharm: '2' },
  phaseogram: { selectedSource: '', outputName: 'pulsar_phaseogram', referenceTime: '', ...optionalControls, frequency: '1', nbin: '32', nt: '32', frequencyMin: '0.9', frequencyMax: '1.1', frequencyCount: '101', method: 'epoch_folding', nharm: '2' },
};
export function pulsarDraftRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** Preserve malformed saved fields until the user deliberately repairs them. */
export function usePulsarDraft(operation: PulsarOperation) {
  const key = PULSAR_DRAFT_KEYS[operation];
  const defaults = PULSAR_DEFAULTS[operation];
  const snapshot = useCallback(() => readWorkspaceField(key), [key]);
  const saved = useSyncExternalStore(subscribeWorkspaceFields, snapshot, snapshot);
  const record: Record<string, unknown> = saved === undefined ? { ...defaults } : pulsarDraftRecord(saved) ? { ...optionalControls, ...saved } : {};
  const malformed = saved !== undefined && (!pulsarDraftRecord(saved) || Object.keys(defaults).some((field) => typeof record[field] !== 'string'));
  const text = (field: keyof PulsarDraft): string => typeof record[field] === 'string' ? record[field] as string : '';
  const update = useCallback((field: keyof PulsarDraft, value: string) => {
    const previous = snapshot();
    const detach = ['selectedSource', 'referenceTime', 'frequency', 'fdot', 'fddot'].includes(field);
    setWorkspaceFields({ [key]: { ...(pulsarDraftRecord(previous) ? previous : defaults),
      ...(detach ? { spinEphemeris: '' } : {}), [field]: value } });
  }, [key, defaults, snapshot]);
  const isCurrent = useCallback(() => Object.is(snapshot(), saved), [snapshot, saved]);
  return { text, update, isCurrent, malformed };
}

export function prefillPulsarDraft(operation: PulsarOperation, values: Partial<PulsarDraft>): void {
  const key = PULSAR_DRAFT_KEYS[operation];
  const previous = readWorkspaceField(key);
  setWorkspaceFields({ [key]: { ...(pulsarDraftRecord(previous) ? previous : PULSAR_DEFAULTS[operation]), ...values } });
}
