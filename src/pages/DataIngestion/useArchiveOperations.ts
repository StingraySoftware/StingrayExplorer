import { useCallback, useEffect, useRef } from 'react';
import { subscribeBackendEpoch } from '@/api/backendEpoch';
import { onWorkspaceRestored } from '@/api/workspaceSession';

/** A disconnected stream can lose the receipt after the exclusive save. */
export function archiveDownloadNotice(error: unknown, signal: AbortSignal, terminal: boolean) {
  const message = error instanceof Error ? error.message : 'Download failed';
  if (terminal) {
    return message === 'Download cancelled'
      ? { type: 'info', title: 'Download cancelled', message } as const
      : { type: 'error', title: 'Download Failed', message } as const;
  }
  const cancelled = signal.aborted || (error instanceof DOMException && error.name === 'AbortError');
  return {
    type: 'warning',
    title: cancelled ? 'Cancellation requested' : 'Download unconfirmed',
    message: (cancelled ? 'Cancellation requested. The file may already have been saved.' : message) +
      ' Check the destination before retrying. Existing files will not be overwritten.',
  } as const;
}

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
