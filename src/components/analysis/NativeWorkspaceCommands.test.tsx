import { useState } from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useLocation } from 'react-router';
import { renderWithProviders } from '@/test/testUtils';
import { BackendContext } from '@/context/BackendContext';
import type { BackendState } from '@/hooks/useBackendStatus';
import { apiClient } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceChanged, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreAnalyses } from '@/api/projectResults';
import { clearRecentProjects, rememberProject, recentProjects } from '@/api/recentProjects';
import { workspaceSession } from '@/api/workspaceSession';
import type { MenuCommand, WorkspaceActionRequest } from '@/types/workspaceCommands';
import NativeWorkspaceCommands from './NativeWorkspaceCommands';

vi.mock('@/api/client', () => ({ apiClient: { get: vi.fn(), post: vi.fn() } }));
vi.mock('@/App', async () => {
  const { createContext } = await import('react');
  return { ThemeContext: createContext({ darkMode: true, toggleDarkMode: () => undefined }) };
});

const receipt = { backend_session_id: 'session-one', state_revision: 0 };
const ready: BackendState = { generation: 1, phase: 'ready', isReady: true, error: null, port: 54321 };
let menu: (command: MenuCommand) => void;
let action: (request: WorkspaceActionRequest) => void;
const toggleSidebar = vi.fn();

function Harness({ backend = ready }: { backend?: BackendState }) {
  const [preferencesOpen, setPreferencesOpen] = useState(false);
  const location = useLocation();
  return <BackendContext.Provider value={backend}>
    <output data-testid="route">{location.pathname} {JSON.stringify(location.state)}</output>
    <NativeWorkspaceCommands onToggleSidebar={toggleSidebar} preferencesOpen={preferencesOpen} onPreferencesOpenChange={setPreferencesOpen} />
  </BackendContext.Provider>;
}

beforeEach(() => {
  publishBackendEpoch(1, true);
  restoreAnalyses({}); resetWorkspaceChanges(); toggleSidebar.mockReset();
  vi.mocked(apiClient.get).mockReset().mockResolvedValue({ success: true, data: { ...receipt, has_data: false, counts: {}, active_jobs: 0 }, message: '', error: null });
  vi.mocked(apiClient.post).mockReset().mockResolvedValue({ success: true, data: { ...receipt, renderer: {} }, message: 'Project saved', error: null });
  window.electronAPI = {
    onMenuCommand: vi.fn((callback) => { menu = callback; return vi.fn(); }),
    onWorkspaceActionRequested: vi.fn((callback) => { action = callback; return vi.fn(); }),
    setWorkspaceState: vi.fn().mockResolvedValue(undefined),
    respondToWorkspaceAction: vi.fn().mockResolvedValue(true),
    saveGrantedFile: vi.fn().mockResolvedValue({ path: '/saved.srproj', grant: 'write-grant' }),
    openGrantedFile: vi.fn().mockResolvedValue([{ path: '/saved.srproj', grant: 'read-grant' }]),
  } as unknown as typeof window.electronAPI;
});

async function requestDirtyAction(id = 'request-one') {
  act(() => { action({ id, action: 'restart', revision: captureWorkspaceRevision() }); });
  await screen.findByRole('dialog', { name: 'Unsaved analysis work' });
}

describe('native command integration', () => {
  it('opens real import/export handoffs, navigation, sidebar and preferences', async () => {
    renderWithProviders(<Harness />);
    act(() => menu({ type: 'open-data' }));
    expect(screen.getByTestId('route')).toHaveTextContent('/data-ingestion');
    expect(screen.getByTestId('route')).toHaveTextContent('nativeImportRequest');
    act(() => menu({ type: 'export' }));
    expect(screen.getByTestId('route')).toHaveTextContent('/utilities/io');
    expect(workspaceSession().fields['Utilities/IO/index.tsx:tab:6']).toBe(2);
    act(() => menu({ type: 'navigate', path: '/quicklook/light-curve' }));
    expect(screen.getByTestId('route')).toHaveTextContent('/quicklook/light-curve');
    act(() => menu({ type: 'toggle-sidebar' }));
    expect(toggleSidebar).toHaveBeenCalledOnce();
    act(() => menu({ type: 'preferences' }));
    expect(await screen.findByRole('dialog', { name: 'Preferences' })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Dark appearance' })).toBeChecked();
    await userEvent.click(screen.getByRole('button', { name: 'Done' }));
  });

  it('uses the shared save command for both native Save and Save As', async () => {
    renderWithProviders(<Harness />);
    act(() => menu({ type: 'save-project' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledOnce());
    await waitFor(() => expect(getWorkspaceChanges().busy).toBe(false));
    act(() => menu({ type: 'save-project-as' }));
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledTimes(2));
    expect(window.electronAPI?.saveGrantedFile).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(getWorkspaceChanges().busy).toBe(false));
  });

  it('offers recent projects as picker hints and accepts only the new native selection', async () => {
    clearRecentProjects();
    rememberProject('/original.srproj');
    renderWithProviders(<Harness />);
    act(() => menu({ type: 'open-recent' }));
    await userEvent.click(await screen.findByRole('button', { name: '/original.srproj' }));
    await waitFor(() => expect(window.electronAPI?.openGrantedFile).toHaveBeenCalledWith(
      expect.objectContaining({ defaultPath: '/original.srproj' })));
    expect(apiClient.post).toHaveBeenCalledWith('/api/projects/open', {
      file_path: '/saved.srproj', file_grant: 'read-grant',
    });
    expect(recentProjects()).toEqual(['/saved.srproj', '/original.srproj']);
    act(() => menu({ type: 'open-recent' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Clear recent projects' }));
    expect(recentProjects()).toEqual([]);
  });

  it('waits for the backend and protects unsaved work on a file association request', async () => {
    const view = renderWithProviders(<Harness backend={{ ...ready, isReady: false, phase: 'starting' }} />);
    act(() => menu({ type: 'open-project-file', path: '/external.srproj' }));
    expect(apiClient.get).not.toHaveBeenCalled();
    markWorkspaceChanged('unsaved draft');
    view.rerender(<Harness />);
    await screen.findByRole('dialog', { name: 'Unsaved analysis work' });
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(window.electronAPI?.openGrantedFile).not.toHaveBeenCalled();
    expect(apiClient.post).not.toHaveBeenCalled();
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('cancels a native destructive action without clearing dirty work', async () => {
    markWorkspaceChanged('unsaved draft');
    renderWithProviders(<Harness />);
    await requestDirtyAction();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(window.electronAPI?.respondToWorkspaceAction).toHaveBeenCalledWith(expect.objectContaining({ id: 'request-one', allow: false })));
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('keeps the guard connected when a native navigation command changes the route', async () => {
    markWorkspaceChanged('unsaved draft');
    renderWithProviders(<Harness />);
    await requestDirtyAction();
    act(() => menu({ type: 'navigate', path: '/quicklook/power-spectrum' }));
    expect(screen.getByTestId('route')).toHaveTextContent('/quicklook/power-spectrum');
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(window.electronAPI?.respondToWorkspaceAction).toHaveBeenCalledWith(expect.objectContaining({ id: 'request-one', allow: false })));
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('requires a fresh discard choice after edits arrive while confirmation is open', async () => {
    markWorkspaceChanged('original');
    renderWithProviders(<Harness />);
    await requestDirtyAction();
    act(() => markWorkspaceChanged('new result')); 
    await userEvent.click(screen.getByRole('button', { name: 'Discard changes and continue' }));
    expect(window.electronAPI?.respondToWorkspaceAction).not.toHaveBeenCalled();
    expect(await screen.findByText(/workspace changed while this question was open/)).toBeInTheDocument();
    expect(getWorkspaceChanges().dirty).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Discard changes and continue' }));
    await waitFor(() => expect(window.electronAPI?.respondToWorkspaceAction).toHaveBeenCalledWith(expect.objectContaining({ id: 'request-one', allow: true, discard: true })));
    expect(getWorkspaceChanges().dirty).toBe(false);
  });

  it('keeps dirty work when main rejects or fails an explicit discard action', async () => {
    markWorkspaceChanged('original');
    vi.mocked(window.electronAPI!.respondToWorkspaceAction).mockResolvedValueOnce(false);
    renderWithProviders(<Harness />);
    await requestDirtyAction();
    await userEvent.click(screen.getByRole('button', { name: 'Discard changes and continue' }));
    expect(await screen.findByText(/workspace action was cancelled/)).toBeInTheDocument();
    expect(getWorkspaceChanges().dirty).toBe(true);
    vi.mocked(window.electronAPI!.respondToWorkspaceAction).mockRejectedValueOnce(new Error('IPC failed'));
    await userEvent.click(screen.getByRole('button', { name: 'Discard changes and continue' }));
    await waitFor(() => expect(window.electronAPI?.respondToWorkspaceAction).toHaveBeenCalledTimes(2));
    expect(getWorkspaceChanges().dirty).toBe(true);
    expect(screen.getByRole('dialog', { name: 'Unsaved analysis work' })).toBeInTheDocument();
  });

  it('keeps the action blocked when saving is cancelled or rejected', async () => {
    markWorkspaceChanged('original');
    vi.mocked(window.electronAPI!.saveGrantedFile).mockResolvedValueOnce(null);
    renderWithProviders(<Harness />);
    await requestDirtyAction();
    await userEvent.click(screen.getByRole('button', { name: 'Save project and continue' }));
    expect(await screen.findByText('Project save cancelled.')).toBeInTheDocument();
    expect(window.electronAPI?.respondToWorkspaceAction).not.toHaveBeenCalled();
    vi.mocked(apiClient.post).mockResolvedValueOnce({ success: false, data: null, message: 'Destination already exists', error: null });
    await userEvent.click(screen.getByRole('button', { name: 'Save project and continue' }));
    expect(await screen.findByText('Destination already exists')).toBeInTheDocument();
    expect(window.electronAPI?.respondToWorkspaceAction).not.toHaveBeenCalled();
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('approves Save and continue using the latest acknowledged revision', async () => {
    markWorkspaceChanged('original');
    renderWithProviders(<Harness />);
    await requestDirtyAction();
    const promptRevision = captureWorkspaceRevision();
    await userEvent.click(screen.getByRole('button', { name: 'Save project and continue' }));
    await waitFor(() => expect(window.electronAPI?.respondToWorkspaceAction).toHaveBeenCalledWith({ id: 'request-one', allow: true, revision: captureWorkspaceRevision() }));
    expect(captureWorkspaceRevision()).toBeGreaterThan(promptRevision);
    expect(getWorkspaceChanges().dirty).toBe(false);
  });

  it('fails closed on an unavailable ready-backend status but allows clean startup restart recovery', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({ success: false, data: null, message: 'Backend check unavailable', error: null });
    const view = renderWithProviders(<Harness />);
    act(() => action({ id: 'ready-check', action: 'quit', revision: captureWorkspaceRevision() }));
    await screen.findByRole('dialog', { name: 'Unsaved analysis work' });
    expect(window.electronAPI?.respondToWorkspaceAction).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    view.unmount();
    vi.mocked(window.electronAPI!.respondToWorkspaceAction).mockClear();
    renderWithProviders(<Harness backend={{ ...ready, phase: 'starting', isReady: false }} />);
    act(() => action({ id: 'recover', action: 'restart', revision: captureWorkspaceRevision() }));
    await waitFor(() => expect(window.electronAPI?.respondToWorkspaceAction).toHaveBeenCalledWith(expect.objectContaining({ id: 'recover', allow: true })));
  });

  it('prevents unguarded renderer unload while work is dirty', () => {
    markWorkspaceChanged('unsaved');
    renderWithProviders(<Harness />);
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
  });
});
