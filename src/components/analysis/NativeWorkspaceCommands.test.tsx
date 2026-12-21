import { act, cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import { useUIStore } from '@/store/uiStore';
import { renderWithProviders } from '@/test/testUtils';
import type { ElectronAPI } from '@/types/electron';
import type { WorkspaceActionRequest, WorkspaceActionResponse, WorkspaceState } from '@/types/workspaceCommands';
import NativeWorkspaceCommands from './NativeWorkspaceCommands';

// Genuine native command and acknowledgement success/cancellation coverage is
// retained in the packaged and mission workflows. Exercise the negative IPC
// responses deterministically at the renderer's actual Electron API boundary.
const previousAPI = window.electronAPI;
const ready = { generation: 1, phase: 'ready' as const, isReady: true, error: null, port: 54321 };

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.electronAPI = previousAPI;
  publishBackendEpoch(null, true);
  useUIStore.getState().clearNotifications();
});

describe('native workspace command exceptional responses', () => {
  it('keeps dirty work when the desktop declines or loses an explicit discard acknowledgement', async () => {
    publishBackendEpoch(ready.generation, true);
    vi.spyOn(apiClient, 'get').mockResolvedValue({
      success: true,
      data: { backend_session_id: 'session-one', state_revision: 0, has_data: false, counts: {}, active_jobs: 0 },
      message: '', error: null,
    });
    let requestAction!: (request: WorkspaceActionRequest) => void;
    const setWorkspaceState = vi.fn<(state: WorkspaceState) => Promise<void>>().mockResolvedValue(undefined);
    const respond = vi.fn<(response: WorkspaceActionResponse) => Promise<boolean>>()
      .mockResolvedValueOnce(false)
      .mockRejectedValueOnce(new Error('IPC acknowledgement lost'))
      .mockResolvedValue(true);
    window.electronAPI = {
      onWorkspaceActionRequested: (callback) => { requestAction = callback; return () => undefined; },
      setWorkspaceState,
      respondToWorkspaceAction: respond,
    } as Partial<ElectronAPI> as ElectronAPI;

    setWorkspaceFields({ draft: 'unsaved project settings' });
    renderWithProviders(<BackendContext.Provider value={ready}>
      <NativeWorkspaceCommands onToggleSidebar={() => undefined} preferencesOpen={false} onPreferencesOpenChange={() => undefined} />
    </BackendContext.Provider>);
    act(() => requestAction({ id: 'request-one', action: 'restart', revision: getWorkspaceChanges().revision }));
    const dialog = await screen.findByRole('dialog', { name: 'Unsaved analysis work' });
    const approvedRevision = getWorkspaceChanges().revision;
    const savedRevision = getWorkspaceChanges().savedRevision;
    const discard = screen.getByRole('button', { name: 'Discard changes and continue' });
    const expected = { id: 'request-one', allow: true, discard: true, revision: approvedRevision };
    const expectedState = { revision: approvedRevision, dirty: true, busy: false };
    const user = userEvent.setup();

    await user.click(discard);
    expect(await screen.findByText(/workspace action was cancelled/)).toBeInTheDocument();
    expect(respond).toHaveBeenNthCalledWith(1, expected);
    expect(setWorkspaceState).toHaveBeenNthCalledWith(1, expectedState);
    expect(getWorkspaceChanges()).toMatchObject({ ...expectedState, savedRevision });
    expect(workspaceSession().fields).toEqual({ draft: 'unsaved project settings' });

    await user.click(discard);
    await waitFor(() => {
      expect(respond).toHaveBeenCalledTimes(2);
      expect(discard).toBeEnabled();
      expect(useUIStore.getState().notifications[0]).toMatchObject({
        type: 'error', title: 'Workspace action cancelled',
        message: 'The desktop action could not be confirmed. Your workspace was kept.',
      });
    });
    expect(respond).toHaveBeenNthCalledWith(2, expected);
    expect(setWorkspaceState).toHaveBeenNthCalledWith(2, expectedState);
    expect(getWorkspaceChanges()).toMatchObject({ ...expectedState, savedRevision });
    expect(workspaceSession().fields).toEqual({ draft: 'unsaved project settings' });
    expect(dialog).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(respond).toHaveBeenNthCalledWith(3, { id: 'request-one', allow: false, revision: approvedRevision });
    expect(getWorkspaceChanges()).toMatchObject({ ...expectedState, savedRevision });
  });
});
