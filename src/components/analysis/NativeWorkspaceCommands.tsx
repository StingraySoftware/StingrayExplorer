import { useCallback, useContext, useEffect, useInsertionEffect, useRef, useState } from 'react';
import {
  Alert, Button, CircularProgress, Dialog, DialogActions, DialogContent,
  DialogTitle, FormControlLabel, Stack, Switch, Typography,
} from '@mui/material';
import { useNavigate } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { ThemeContext } from '@/App';
import { useUIStore } from '@/store/uiStore';
import { clearRecentProjects, recentProjects } from '@/api/recentProjects';
import { setExportView } from '@/api/workspaceSession';
import {
  openAnalysisProject, registerProjectOpenConfirmation, saveAnalysisProject,
  useProjectCommandState, type ProjectCommandResult, type ProjectOpenApproval,
} from '@/api/projectCommands';
import {
  acknowledgeWorkspaceDiscarded, captureWorkspaceRevision, getWorkspaceChanges,
} from '@/api/workspaceChanges';
import { refreshWorkspaceBackendState } from '@/api/workspaceBackendState';
import type { MenuCommand, WorkspaceActionRequest } from '@/types/workspaceCommands';
import { useBackendContext } from '@/context/BackendContext';

interface Props {
  onToggleSidebar: () => void;
  preferencesOpen: boolean;
  onPreferencesOpenChange: (open: boolean) => void;
}
interface Confirmation {
  revision: number;
  nativeRequest?: WorkspaceActionRequest;
  resolveOpen?: (approval: ProjectOpenApproval) => void;
  error: string | null;
}

/** Own the one renderer confirmation flow for native destructive actions. */
export default function NativeWorkspaceCommands({
  onToggleSidebar, preferencesOpen, onPreferencesOpenChange,
}: Props) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const operation = useProjectCommandState();
  const [recents, setRecents] = useState<string[] | null>(null);
  // An undefined path requests the ordinary native picker. A path is
  // only a suggestion for that picker, never permission to read a file.
  const [pendingFiles, setPendingFiles] = useState<(string | undefined)[]>([]);
  const notify = useUIStore((state) => state.addNotification);
  const logPanelOpen = useUIStore((state) => state.logPanelOpen);
  const rightToolbarCollapsed = useUIStore((state) => state.rightToolbarCollapsed);
  const toggleRightToolbar = useUIStore((state) => state.toggleRightToolbar);
  const setLogPanelOpen = useUIStore((state) => state.setLogPanelOpen);
  const { darkMode, toggleDarkMode } = useContext(ThemeContext);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const confirmationRef = useRef<Confirmation | null>(null);
  const [saving, setSaving] = useState(false);
  const [continuing, setContinuing] = useState(false);
  const mounted = useRef(true);
  const backend = useBackendContext();
  const currentBackend = useRef(backend);
  useInsertionEffect(() => { currentBackend.current = backend; });

  const updateConfirmation = useCallback((value: Confirmation | null) => {
    confirmationRef.current = value;
    if (mounted.current) setConfirmation(value);
  }, []);

  const respond = useCallback(async (request: WorkspaceActionRequest, allow: boolean, discard = false) => {
    const state = getWorkspaceChanges();
    // Publish and await the exact revision being approved. Main refuses a
    // response if another edit reaches it before the action is performed.
    try {
      await window.electronAPI?.setWorkspaceState?.({
        revision: state.revision, dirty: state.dirty, busy: state.busy,
      });
      const completed = await window.electronAPI?.respondToWorkspaceAction?.({
        id: request.id,
        allow: allow && state.revision === captureWorkspaceRevision(),
        revision: state.revision,
        ...(allow && discard ? { discard: true } : {}),
      });
      return completed === true;
    } catch {
      notify({ type: 'error', title: 'Workspace action cancelled', message: 'The desktop action could not be confirmed. Your workspace was kept.' });
      return false;
    }
  }, [notify]);

  const handleWorkspaceAction = useCallback(async (request: WorkspaceActionRequest) => {
    if (confirmationRef.current) { await respond(request, false); return; }
    let refreshError: string | null = null;
    try { await refreshWorkspaceBackendState(); }
    catch (error) { refreshError = error instanceof Error ? error.message : String(error); }
    if (!mounted.current) { await respond(request, false); return; }
    const changes = getWorkspaceChanges();
    if (changes.busy) {
      notify({ type: 'warning', title: 'Project operation in progress', message: 'Wait for the project save or reopen operation to finish.' });
      await respond(request, false);
      return;
    }
    const recoveryRestart = request.action === 'restart' && !currentBackend.current.isReady &&
      ['starting', 'stopped', 'error'].includes(currentBackend.current.phase);
    if (!changes.dirty && !changes.pending && (!refreshError || recoveryRestart)) { await respond(request, true); return; }
    if (confirmationRef.current) { await respond(request, false); return; }
    updateConfirmation({ revision: captureWorkspaceRevision(), nativeRequest: request, error: refreshError });
  }, [notify, respond, updateConfirmation]);

  const notifyProjectResult = useCallback((result: ProjectCommandResult) => {
    if (result.status === 'cancelled' || result.status === 'stale') return;
    notify({
      type: result.status === 'saved' || result.status === 'opened' ? 'success' : 'error',
      title: 'Analysis project', message: result.message,
    });
  }, [notify]);

  // File associations and menu commands can precede the backend handshake.
  const openingFile = useRef(false);
  useEffect(() => {
    if (!backend.isReady || operation || confirmation || recents || openingFile.current || !pendingFiles.length) return;
    openingFile.current = true;
    void openAnalysisProject(queryClient, undefined, pendingFiles[0]).then(notifyProjectResult).finally(() => {
      openingFile.current = false;
      setPendingFiles((files) => files.slice(1));
    });
  }, [backend.isReady, operation, confirmation, recents, pendingFiles, queryClient, notifyProjectResult]);

  const handleMenu = useCallback((command: MenuCommand) => {
    switch (command.type) {
      case 'open-data':
        navigate('/data-ingestion', { state: { nativeImportRequest: crypto.randomUUID() } });
        break;
      case 'open-recent':
        setRecents(recentProjects());
        break;
      case 'open-project-file':
        setPendingFiles((files) => files.includes(command.path) ? files : [...files, command.path]);
        break;
      case 'open-project':
        if (!currentBackend.current.isReady) {
          if (currentBackend.current.phase === 'starting') {
            setPendingFiles((files) => files.includes(undefined) ? files : [...files, undefined]);
            notify({ type: 'info', title: 'Open project',
              message: 'The file picker will open when the backend is ready.' });
          } else {
            notify({ type: 'warning', title: 'Open project',
              message: 'Start the backend before opening a project.' });
          }
          break;
        }
        void openAnalysisProject(queryClient).then(notifyProjectResult);
        break;
      case 'save-project':
      case 'save-project-as':
        // A later backend generation could have a different workspace.
        // Never replay a save request across the readiness boundary.
        if (!currentBackend.current.isReady) {
          notify({ type: 'warning', title: 'Project not saved',
            message: 'Wait for the backend to be ready and save again.' });
          break;
        }
        void saveAnalysisProject().then(notifyProjectResult);
        break;
      case 'export':
        setExportView({ tab: 2 });
        navigate('/utilities/io');
        break;
      case 'toggle-sidebar': onToggleSidebar(); break;
      case 'preferences': onPreferencesOpenChange(true); break;
      case 'navigate': navigate(command.path); break;
    }
  }, [navigate, notify, notifyProjectResult, onPreferencesOpenChange, onToggleSidebar, queryClient]);

  const handlers = useRef({ handleMenu, handleWorkspaceAction });
  useInsertionEffect(() => { handlers.current = { handleMenu, handleWorkspaceAction }; });

  useEffect(() => {
    mounted.current = true;
    const stopMenu = window.electronAPI?.onMenuCommand?.((command) => handlers.current.handleMenu(command));
    const stopActions = window.electronAPI?.onWorkspaceActionRequested?.((request) => {
      void handlers.current.handleWorkspaceAction(request);
    });
    const stopOpen = registerProjectOpenConfirmation(() => new Promise((resolve) => {
      if (confirmationRef.current) {
        resolve({ allow: false, revision: captureWorkspaceRevision() });
        return;
      }
      updateConfirmation({ revision: captureWorkspaceRevision(), resolveOpen: resolve, error: null });
    }));
    const beforeUnload = (event: BeforeUnloadEvent) => {
      const changes = getWorkspaceChanges();
      if (changes.dirty || changes.busy || changes.pending) {
        event.preventDefault();
        event.returnValue = '';
      }
    };
    window.addEventListener('beforeunload', beforeUnload);
    return () => {
      mounted.current = false;
      stopMenu?.(); stopActions?.(); stopOpen();
      window.removeEventListener('beforeunload', beforeUnload);
      const current = confirmationRef.current;
      confirmationRef.current = null;
      if (current?.resolveOpen) current.resolveOpen({ allow: false, revision: captureWorkspaceRevision() });
      if (current?.nativeRequest) void respond(current.nativeRequest, false);
    };
  }, [respond, updateConfirmation]);

  const complete = async (current: Confirmation, allow: boolean, discard = false) => {
    if (confirmationRef.current !== current) return;
    if (current.nativeRequest) {
      setContinuing(true);
      const acknowledged = await respond(current.nativeRequest, allow, discard);
      if (mounted.current) setContinuing(false);
      if (!acknowledged && allow) {
        updateConfirmation({ ...current, error: 'The workspace action was cancelled or the workspace changed. Your unsaved work was kept.' });
        return;
      }
      if (acknowledged && discard) acknowledgeWorkspaceDiscarded(current.revision);
    }
    updateConfirmation(null);
    if (current.resolveOpen) current.resolveOpen({ allow, revision: captureWorkspaceRevision() });
  };

  const discard = async () => {
    const current = confirmationRef.current;
    if (!current) return;
    const changes = getWorkspaceChanges();
    if (changes.busy || changes.revision !== current.revision) {
      updateConfirmation({
        ...current, revision: captureWorkspaceRevision(),
        error: changes.busy
          ? 'Wait for the project operation to finish.'
          : 'The workspace changed while this question was open. Review the latest work before choosing again.',
      });
      return;
    }
    // Opening may still be cancelled in the native picker or fail to merge.
    // Its dirty baseline is acknowledged only after a successful restore.
    await complete(current, true, true);
  };

  const saveAndContinue = async () => {
    const current = confirmationRef.current;
    if (!current) return;
    setSaving(true);
    const result = await saveAnalysisProject();
    if (!mounted.current || confirmationRef.current !== current) return;
    setSaving(false);
    const changes = getWorkspaceChanges();
    if (result.status !== 'saved' || !result.fullySaved || changes.dirty || changes.busy || changes.pending) {
      updateConfirmation({ ...current, revision: captureWorkspaceRevision(), error: result.message });
      return;
    }
    await complete(current, true);
  };

  return <>
    <Dialog open={recents !== null} onClose={() => setRecents(null)} aria-labelledby="recent-projects-title">
      <DialogTitle id="recent-projects-title">Open recent project</DialogTitle>
      <DialogContent>
        <Typography>Confirm the project in the native file picker before reopening.</Typography>
        {recents?.length === 0 && <Typography>No recent projects.</Typography>}
        <Stack>
          {recents?.map((file) => (
            <Button key={file} disabled={!!operation} sx={{ textTransform: 'none', overflowWrap: 'anywhere' }}
              onClick={() => { setRecents(null); handleMenu({ type: 'open-project-file', path: file }); }}>
              {file}
            </Button>
          ))}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button disabled={!recents?.length} onClick={() => {
          if (clearRecentProjects()) setRecents([]);
          else notify({ type: 'error', title: 'Recent projects', message: 'Could not clear the recent project list.' });
        }}>Clear recent projects</Button>
        <Button onClick={() => setRecents(null)}>Cancel</Button>
      </DialogActions>
    </Dialog>
    <Dialog open={confirmation !== null} onClose={() => { if (!saving && !continuing && confirmation) void complete(confirmation, false); }} aria-labelledby="unsaved-work-title">
      <DialogTitle id="unsaved-work-title">Unsaved analysis work</DialogTitle>
      <DialogContent>
        <Stack spacing={2}>
          <Typography>Save a project snapshot before continuing, or explicitly discard the unsaved work.</Typography>
          <Typography variant="body2">Saving asks for a new filename; existing project files are never overwritten.</Typography>
          {confirmation?.error ? <Alert severity="warning">{confirmation.error}</Alert> : null}
        </Stack>
      </DialogContent>
      <DialogActions sx={{ flexWrap: 'wrap' }}>
        <Button disabled={saving || continuing} onClick={() => { if (confirmation) void complete(confirmation, false); }}>Cancel</Button>
        <Button disabled={saving || continuing} color="warning" onClick={() => void discard()}>Discard changes and continue</Button>
        <Button disabled={saving || continuing} variant="contained" onClick={() => void saveAndContinue()} startIcon={saving ? <CircularProgress size={16} /> : undefined}>Save project and continue</Button>
      </DialogActions>
    </Dialog>
    <Dialog open={operation === 'open' && confirmation === null} aria-labelledby="opening-project-title">
      <DialogTitle id="opening-project-title">Opening analysis project</DialogTitle>
      <DialogContent><Stack direction="row" spacing={2} sx={{ alignItems: 'center' }}><CircularProgress size={24} /><Typography>Checking and restoring the saved workspace…</Typography></Stack></DialogContent>
    </Dialog>
    <Dialog open={preferencesOpen} onClose={() => onPreferencesOpenChange(false)} aria-labelledby="workspace-preferences-title">
      <DialogTitle id="workspace-preferences-title">Preferences</DialogTitle>
      <DialogContent><Stack spacing={1}>
        <FormControlLabel control={<Switch checked={darkMode} onChange={toggleDarkMode} />} label="Dark appearance" />
        <FormControlLabel control={<Switch checked={!rightToolbarCollapsed} onChange={toggleRightToolbar} />} label="Show resource toolbar" />
        <FormControlLabel control={<Switch checked={logPanelOpen} onChange={(_, checked) => setLogPanelOpen(checked)} />} label="Show log panel" />
      </Stack></DialogContent>
      <DialogActions><Button onClick={() => onPreferencesOpenChange(false)}>Done</Button></DialogActions>
    </Dialog>
  </>;
}
