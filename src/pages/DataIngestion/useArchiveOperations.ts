import { useCallback, useEffect, useRef } from 'react';
import { subscribeBackendEpoch } from '@/api/backendEpoch';
import { onWorkspaceRestored } from '@/api/workspaceSession';

/** A listing, native destination picker and download share one dialog lifetime. */
export function useArchiveOperations() {
  const operationId = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const invalidate = useCallback(() => {
    operationId.current += 1;
    controller.current?.abort();
    controller.current = null;
  }, []);

  useEffect(() => {
    // Drop grants immediately, before the parent commits the new open state.
    const unsubscribe = subscribeBackendEpoch(invalidate);
    const stopRestore = onWorkspaceRestored(invalidate);
    return () => {
      unsubscribe();
      stopRestore();
      invalidate();
    };
  }, [invalidate]);

  const beginListing = useCallback(() => {
    invalidate();
    controller.current = new AbortController();
    return { id: operationId.current, signal: controller.current.signal };
  }, [invalidate]);

  return { operationId, controller, invalidate, beginListing };
}
