import { createRoot } from 'react-dom/client';
import { apiClient } from '@/api/client';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields, useWorkspaceState, workspaceSession } from '@/api/workspaceSession';
import { BackendStatusProvider } from '@/context/BackendContext';
import { BackendStatusStore } from '../electron/backendStatus';
import type { BackendStatus } from '@/types/backendStatus';
import LogPanel from '@/components/common/LogPanel';
import { useLogStore } from '@/store/logStore';

function AnalysisDraft() {
  const [segment, setSegment] = useWorkspaceState('LogPanelRegression:segmentSize', '16');
  return <input aria-label="Analysis segment size" value={segment} onChange={event => setSegment(event.target.value)} />;
}

async function mount() {
  // The actual loopback backend is reached through Vite's same-origin proxy.
  const port = Number(location.port);
  await apiClient.setPort(port);
  const installed = await apiClient.get<{ installed: boolean }>('/api/logs/status');
  if (!installed.success || !installed.data?.installed) throw new Error('Actual log stream is unavailable');
  const listeners = new Set<(status: BackendStatus) => void>();
  const status = new BackendStatusStore(snapshot => {
    for (const listener of listeners) listener(snapshot);
  });
  status.publish({ phase: 'starting' });
  status.publish({ phase: 'ready', port });
  const source = {
    getBackendStatus: async () => status.getSnapshot(),
    onBackendStatus: (listener: (status: BackendStatus) => void) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
  restoreWorkspaceSession(); resetWorkspaceChanges();
  const root = createRoot(document.getElementById('root')!);
  root.render(<BackendStatusProvider source={source}><AnalysisDraft /><LogPanel /></BackendStatusProvider>);
  Object.assign(window, {
    stingrayLogQualification: {
      saveCapture() {
        if (!markWorkspaceSaved(captureWorkspaceRevision())) throw new Error('Could not establish saved workspace');
        return captureWorkspaceRevision();
      },
      acknowledge: markWorkspaceSaved,
      snapshot: () => ({ workspace: workspaceSession(), changes: getWorkspaceChanges(),
        following: workspaceSession().fields.$logAutoScroll ?? true, count: useLogStore.getState().logs.length,
        last: useLogStore.getState().logs.at(-1)?.message }),
      follow() { setWorkspaceFields({ $logAutoScroll: true }); },
      unmount() { root.unmount(); },
    },
  });
}

void mount();
