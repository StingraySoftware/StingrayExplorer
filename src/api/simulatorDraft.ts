import { useCallback, useSyncExternalStore } from 'react';
import { readWorkspaceField, setWorkspaceFields, subscribeWorkspaceFields } from './workspaceSession';
import { OBSERVATION_WORKSPACE_KEY, RECOVERY_WORKSPACE_KEY } from './simulatorSession';

export const OBSERVATION_DRAFT_KEY = `${OBSERVATION_WORKSPACE_KEY}:draft`;
export const RECOVERY_DRAFT_KEY = `${RECOVERY_WORKSPACE_KEY}:draft`;

const OBSERVATION_DEFAULTS = {
  outputName: 'simulated_observation', duration: '64', dt: '0.015625', meanRate: '200',
  redRms: '0.1', redTimescale: '2', qpoRms: '0.2', qpoFrequency: '8', qpoFwhm: '1',
  gtiText: '', segmentSize: '8', generateEvents: false, seed: '20261116',
};
export const RECOVERY_PARAMETER_DEFAULTS = {
  noise: { value: '2', lower: '0.1', upper: '100', fixed: false },
  continuum_amplitude: { value: '0', lower: '0', upper: '1000', fixed: true },
  continuum_index: { value: '1', lower: '-5', upper: '10', fixed: true },
  lorentzian_amplitude: { value: '0', lower: '0', upper: '100', fixed: false },
  lorentzian_frequency: { value: '8', lower: '4', upper: '12', fixed: false },
  lorentzian_fwhm: { value: '1', lower: '0.125', upper: '4', fixed: false },
};
const RECOVERY_DEFAULTS = {
  selectedObservation: '', outputName: 'injection_recovery', calibrationTrials: '64',
  nullTrials: '32', injectionTrials: '32', injectionRms: '0.1, 0.25', alpha: '0.05',
  localizationTolerance: '',
  seed: '20261117', minFreq: '2', maxFreq: '16', maxIterations: '500', starts: '3',
  parameters: RECOVERY_PARAMETER_DEFAULTS,
};

export function simulatorDraftRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function useRawSimulatorDraft<Defaults extends Record<string, unknown>>(key: string, defaults: Defaults) {
  const snapshot = useCallback(() => readWorkspaceField(key), [key]);
  const saved = useSyncExternalStore(subscribeWorkspaceFields, snapshot, snapshot);
  const record: Record<string, unknown> = saved === undefined ? defaults : simulatorDraftRecord(saved) ? saved : {};
  const malformed = saved !== undefined && (!simulatorDraftRecord(saved) || Object.keys(defaults).some((field) =>
    typeof record[field] !== typeof defaults[field] || Array.isArray(record[field]) !== Array.isArray(defaults[field]) || record[field] === null));
  const text = (field: keyof Defaults): string => typeof record[field as string] === 'string' ? record[field as string] as string : '';
  const flag = (field: keyof Defaults): boolean => record[field as string] === true;
  const value = (field: keyof Defaults): unknown => record[field as string];
  const update = useCallback((field: keyof Defaults, next: unknown) => {
    const previous = snapshot();
    setWorkspaceFields({ [key]: { ...(simulatorDraftRecord(previous) ? previous : defaults), [field]: next } });
  }, [key, snapshot, defaults]);
  const isCurrent = useCallback(() => Object.is(snapshot(), saved), [saved, snapshot]);
  return { text, flag, value, update, isCurrent, malformed };
}

export function useObservationDraft() { return useRawSimulatorDraft(OBSERVATION_DRAFT_KEY, OBSERVATION_DEFAULTS); }
export function useRecoveryDraft() { return useRawSimulatorDraft(RECOVERY_DRAFT_KEY, RECOVERY_DEFAULTS); }
