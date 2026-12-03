import { useEffect, useRef } from 'react';
import { captureBackendEpoch } from '@/api/backendEpoch';
import { refreshWorkspaceBackendState } from '@/api/workspaceBackendState';
import {
  forgetBackendWorkspace, getWorkspaceChanges, subscribeWorkspaceChanges,
} from '@/api/workspaceChanges';
import { useBackendContext } from '@/context/BackendContext';

/** Keep the main-process close guard aware even when no analysis page exists. */
export default function WorkspaceChangesBridge() {
  const { generation, isReady, port } = useBackendContext();
  const previousEpoch = useRef<number | null>(null);
  useEffect(() => {
    const synchronize = () => {
      const { revision, dirty, busy } = getWorkspaceChanges();
      void Promise.resolve(window.electronAPI?.setWorkspaceState?.({ revision, dirty, busy })).catch(() => undefined);
    };
    synchronize();
    return subscribeWorkspaceChanges(synchronize);
  }, []);

  useEffect(() => {
    const epoch = captureBackendEpoch();
    if (previousEpoch.current !== epoch.version) {
      previousEpoch.current = epoch.version;
      forgetBackendWorkspace(epoch.version);
    }
    if (!isReady || generation === null) return;
    let disposed = false;
    let pending = false;
    const check = async () => {
      if (disposed || pending) return;
      pending = true;
      try {
        await refreshWorkspaceBackendState();
      } catch {
        // Destructive commands check again and fail closed if unavailable.
      } finally {
        pending = false;
      }
    };
    void check();
    const timer = window.setInterval(() => { void check(); }, 1000);
    return () => { disposed = true; window.clearInterval(timer); };
  }, [generation, isReady, port]);
  return null;
}
