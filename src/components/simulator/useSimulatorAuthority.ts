import { useEffect, useInsertionEffect, useRef } from 'react';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { observationSession } from '@/api/simulatorSession';
import type { GenerateObservationRequest, InjectionRecoveryRequest, InjectionRecoveryView, ObservationInput, SimulatedObservationView } from '@/types/simulator';

type Session = typeof observationSession;
type Source = ReturnType<Session['captureSource']>;

/** Bind callbacks to their committed render, source identity and raw draft. */
export function useSimulatorAuthority(session: Session, key: string, missing: boolean, draftCurrent: () => boolean) {
  const epoch = captureBackendEpoch();
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const token = {};
  const committed = useRef<{ token: object; source: Source } | null>(null);
  useInsertionEffect(() => {
    session.selectSource(key);
    if (missing) session.invalidateSource();
  }, [session, key, missing]);
  useInsertionEffect(() => { committed.current = { token, source: session.captureSource(key) }; });
  const capture = (): Source | null => {
    const value = committed.current;
    return mounted.current && isBackendEpochCurrent(epoch) && draftCurrent() && value?.token === token && session.isSourceCurrent(value.source)
      ? value.source : null;
  };
  return { epoch, capture, canCancel: () => mounted.current && isBackendEpochCurrent(epoch) };
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value !== null && typeof value === 'object') return Object.fromEntries(Object.entries(value)
    .filter(([, item]) => item !== undefined).sort(([left], [right]) => left.localeCompare(right)).map(([name, item]) => [name, canonical(item)]));
  return value;
}
export function sameSimulatorRequest(first: unknown, second: unknown): boolean {
  return JSON.stringify(canonical(first)) === JSON.stringify(canonical(second));
}

export function observationResponseMatches(result: SimulatedObservationView, submitted: Omit<GenerateObservationRequest, 'background'>): boolean {
  return result.schema === 'stingray-explorer.simulated-observation-view.v1' &&
    result.name === submitted.output_name && sameSimulatorRequest(result.settings.requested, submitted);
}

export function recoveryResponseMatches(result: InjectionRecoveryView, submitted: Omit<InjectionRecoveryRequest, 'background'>, source: ObservationInput): boolean {
  return result.schema === 'stingray-explorer.qpo-recovery-view.v1' && result.name === submitted.output_name &&
    result.parent_observation.name === source.name && result.parent_observation.result_id === source.result_id &&
    result.parent_observation.backend_session_id === source.backend_session_id && sameSimulatorRequest(result.settings.requested, submitted);
}
