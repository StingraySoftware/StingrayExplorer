import { useEffect, useInsertionEffect, useRef } from 'react';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { pulsarSessions } from '@/api/pulsarSession';

type Session = typeof pulsarSessions.search;
type Source = ReturnType<Session['captureSource']>;

/** Callbacks retain authority only for their committed draft, source and epoch. */
export function usePulsarAuthority(session: Session, key: string, missing: boolean, draftCurrent: () => boolean) {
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
    return mounted.current && isBackendEpochCurrent(epoch) && draftCurrent() && value?.token === token && session.isSourceCurrent(value.source) ? value.source : null;
  };
  return { capture, canCancel: () => mounted.current && isBackendEpochCurrent(epoch) };
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value !== null && typeof value === 'object') return Object.fromEntries(Object.entries(value)
    .filter(([, item]) => item !== undefined).sort(([left], [right]) => left.localeCompare(right)).map(([name, item]) => [name, canonical(item)]));
  return value;
}
export const samePulsarRequest = (first: unknown, second: unknown): boolean => JSON.stringify(canonical(first)) === JSON.stringify(canonical(second));
