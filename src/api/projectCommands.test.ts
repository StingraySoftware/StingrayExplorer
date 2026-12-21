import { afterEach, describe, expect, it, vi } from 'vitest';
import { captureBackendEpoch, publishBackendEpoch } from './backendEpoch';
import { apiClient, type ApiResponse } from './client';
import { saveAnalysisProject } from './projectCommands';
import { clearRecentProjects, recentProjects, rememberProject } from './recentProjects';
import { refreshWorkspaceBackendState } from './workspaceBackendState';
import { forgetBackendWorkspace, getWorkspaceChanges } from './workspaceChanges';
import { setWorkspaceFields, workspaceSession } from './workspaceSession';
import type { ElectronAPI } from '@/types/electron';

// Native picker, genuine project and measured archive coverage remains in
// workspace-linux-native.mjs and project-commands.mission.test.tsx. Here the
// command receives a controlled successful receipt at its operation boundary.
const previousAPI = window.electronAPI;

afterEach(() => {
  vi.restoreAllMocks();
  window.electronAPI = previousAPI;
  publishBackendEpoch(null, true);
  clearRecentProjects();
});

describe('project command exceptional responses', () => {
  it('rejects a retained successful save response after a replacement backend becomes ready', async () => {
    const oldReceipt = { backend_session_id: 'old-session', state_revision: 0 };
    const replacement = { backend_session_id: 'replacement-session', state_revision: 0 };
    const status = (receipt: typeof oldReceipt) => ({
      success: true, data: { ...receipt, has_data: false, counts: {}, active_jobs: 0 },
      message: '', error: null,
    });
    const destination = { path: '/old-save.srproj', grant: 'test-write-grant' };
    const saveGrantedFile = vi.fn().mockResolvedValue(destination);
    window.electronAPI = { saveGrantedFile } as unknown as ElectronAPI;
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue(status(oldReceipt));
    let deliver!: (value: ApiResponse<typeof oldReceipt>) => void;
    const retained = new Promise<ApiResponse<typeof oldReceipt>>((resolve) => { deliver = resolve; });
    const post = vi.spyOn(apiClient, 'post').mockReturnValueOnce(retained);
    const successfulReceipt = { success: true, data: oldReceipt, message: 'Project saved.', error: null };

    clearRecentProjects();
    rememberProject('/previous-project.srproj');
    publishBackendEpoch(1, true);
    setWorkspaceFields({ draft: 'unfinished before save' });
    const savedRevision = getWorkspaceChanges().savedRevision;
    const saving = saveAnalysisProject();
    try {
      await vi.waitFor(() => expect(post).toHaveBeenCalledOnce());
      expect(saveGrantedFile).toHaveBeenCalledOnce();
      expect(post).toHaveBeenCalledWith('/api/projects/save', {
        destination_path: destination.path, destination_grant: destination.grant,
        renderer: {}, workspace: expect.objectContaining({ fields: { draft: 'unfinished before save' } }),
      });
      expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: true });

      // Deliver the normal lost/replacement lifecycle before releasing the
      // old operation's successful acknowledgement. No scientific payload is
      // created and no actual backend is interrupted.
      publishBackendEpoch(1, false);
      publishBackendEpoch(2, true);
      forgetBackendWorkspace(captureBackendEpoch().version);
      get.mockResolvedValue(status(replacement));
      await refreshWorkspaceBackendState();
      setWorkspaceFields({ draft: 'replacement workspace draft' });
      deliver(successfulReceipt);

      expect(await saving).toMatchObject({ status: 'stale' });
      expect(getWorkspaceChanges()).toMatchObject({ dirty: true, busy: false, savedRevision });
      expect(workspaceSession().fields).toEqual({ draft: 'replacement workspace draft' });
      expect(recentProjects()).toEqual(['/previous-project.srproj']);
      expect(post).toHaveBeenCalledOnce();
    } finally {
      deliver(successfulReceipt);
      await saving;
    }
  });
});
