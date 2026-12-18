import { useSyncExternalStore } from 'react';
import type { QueryClient } from '@tanstack/react-query';
import { rememberProject } from './recentProjects';
import { apiClient } from './client';
import { captureBackendEpoch, isBackendEpochCurrent } from './backendEpoch';
import { savedAnalyses, restoreAnalyses, type SavedAnalysis } from './projectResults';
import { workspaceSession, restoreWorkspaceSession, type WorkspaceSession } from './workspaceSession';
import {
  beginWorkspaceOperation,
  captureWorkspaceRevision,
  getWorkspaceChanges,
  isWorkspaceCaptureCurrent,
  markWorkspaceChanged,
  markWorkspaceRestored,
  markWorkspaceSaved,
} from './workspaceChanges';
import { refreshWorkspaceBackendState } from './workspaceBackendState';
import type { GrantedFileSelection } from '@/components/utilities/GrantedFileField';

export type ProjectCommandStatus = 'saved' | 'opened' | 'cancelled' | 'failed' | 'stale' | 'busy';
export interface ProjectCommandResult {
  status: ProjectCommandStatus;
  message: string;
  savedRevision?: number;
  fullySaved?: boolean;
}

interface ProjectReceipt {
  warnings?: string[];
  backend_session_id: string;
  state_revision: number;
}
interface OpenProjectData extends ProjectReceipt {
  renderer: Record<string, SavedAnalysis>;
  workspace?: WorkspaceSession;
  was_empty?: boolean;
  merged?: boolean;
}
export interface ProjectOpenApproval {
  allow: boolean;
  revision: number;
}

type OpenConfirmation = () => Promise<ProjectOpenApproval>;
let confirmOpen: OpenConfirmation | null = null;
let operation: 'save' | 'open' | null = null;
let pendingSave: Promise<ProjectCommandResult> | null = null;
let pendingOpen: Promise<ProjectCommandResult> | null = null;
const listeners = new Set<() => void>();

function publishOperation(value: typeof operation): void {
  operation = value;
  for (const listener of listeners) listener();
}

export function useProjectCommandState(): typeof operation {
  return useSyncExternalStore(
    (listener) => { listeners.add(listener); return () => { listeners.delete(listener); }; },
    () => operation,
    () => null,
  );
}

/** The application layout supplies the one shared Save/Discard/Cancel dialog. */
export function registerProjectOpenConfirmation(handler: OpenConfirmation): () => void {
  confirmOpen = handler;
  return () => { if (confirmOpen === handler) confirmOpen = null; };
}

function staleResult(): ProjectCommandResult {
  return {
    status: 'stale',
    message: 'The backend changed during the project operation. Your current workspace was kept.',
  };
}

function failure(error: unknown): ProjectCommandResult {
  return { status: 'failed', message: error instanceof Error ? error.message : String(error) };
}

/** One save operation shared by the header, project tools, menu and quit guard. */
export function saveAnalysisProject(): Promise<ProjectCommandResult> {
  if (pendingSave) return pendingSave;
  if (operation !== null) return Promise.resolve({ status: 'busy', message: 'A project is already being opened.' });
  const epoch = captureBackendEpoch();
  const finish = beginWorkspaceOperation('save-project');
  publishOperation('save');
  const completion = (async (): Promise<ProjectCommandResult> => {
    try {
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      await refreshWorkspaceBackendState();
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (getWorkspaceChanges().pending) {
        return failure('Wait for running calculations or imports to finish before saving the project.');
      }
      if (!window.electronAPI?.saveGrantedFile) throw new Error('The native save dialog is unavailable.');
      const destination = await window.electronAPI.saveGrantedFile({
        title: 'Save analysis project',
        defaultPath: 'analysis.srproj',
        filters: [{ name: 'Stingray project', extensions: ['srproj'] }],
      });
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (!destination) return { status: 'cancelled', message: 'Project save cancelled.' };
      await refreshWorkspaceBackendState();
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (getWorkspaceChanges().pending) {
        return failure('A calculation or import is still running. Wait for it to finish before saving the project.');
      }
      // Capture all renderer state in the same synchronous turn. A later edit
      // receives another revision and cannot be marked saved by this response.
      const revision = captureWorkspaceRevision();
      const renderer = savedAnalyses();
      const workspace = workspaceSession();
      const response = await apiClient.post<ProjectReceipt>('/api/projects/save', {
        destination_path: destination.path,
        destination_grant: destination.grant,
        renderer,
        workspace,
      });
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (!response.success) return failure(response.message || response.error || 'Project save failed.');
      await refreshWorkspaceBackendState();
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      rememberProject(destination.path);
      const fullySaved = markWorkspaceSaved(revision, response.data ?? undefined);
      return {
        status: 'saved', savedRevision: revision, fullySaved,
        message: fullySaved
          ? response.message || 'Project saved.'
          : [
            'Project snapshot saved. Changes made while it was saving are still unsaved.',
            ...(response.data?.warnings ?? []),
          ].join(' '),
      };
    } catch (error) {
      return isBackendEpochCurrent(epoch) ? failure(error) : staleResult();
    } finally {
      finish();
      publishOperation(null);
    }
  })();
  pendingSave = completion;
  void completion.finally(() => { if (pendingSave === completion) pendingSave = null; });
  return completion;
}

/** Reopen is additive; it never silently replaces a scientific backend. */
export function openAnalysisProject(
  queryClient: QueryClient,
  source?: GrantedFileSelection,
  defaultPath?: string,
): Promise<ProjectCommandResult> {
  if (pendingOpen) return pendingOpen;
  if (operation !== null) return Promise.resolve({ status: 'busy', message: 'Wait for the current project operation to finish.' });
  const completion = (async (): Promise<ProjectCommandResult> => {
    const epoch = captureBackendEpoch();
    let finish: (() => void) | null = null;
    try {
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      const backendBeforePicker = await refreshWorkspaceBackendState();
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (getWorkspaceChanges().dirty) {
        if (!confirmOpen) return failure('Save your unsaved work before reopening a project.');
        const approval = await confirmOpen();
        if (!approval.allow) return { status: 'cancelled', message: 'Project opening cancelled.' };
        if (approval.revision !== captureWorkspaceRevision()) {
          return failure('The workspace changed after confirmation. Your current work was kept; reopen the project again.');
        }
      }
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (operation !== null) return { status: 'busy', message: 'Wait for the current project operation to finish.' };
      const revision = captureWorkspaceRevision();
      finish = beginWorkspaceOperation('open-project');
      publishOperation('open');
      if (!source && !window.electronAPI?.openGrantedFile) throw new Error('The native open dialog is unavailable.');
      const selected = source ?? (await window.electronAPI?.openGrantedFile({
        title: 'Open analysis project',
        ...(defaultPath && { defaultPath }),
        filters: [{ name: 'Stingray project', extensions: ['srproj'] }],
      }))?.[0];
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (!selected) return { status: 'cancelled', message: 'Project opening cancelled.' };
      await refreshWorkspaceBackendState();
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (getWorkspaceChanges().pending) {
        return failure('Wait for running calculations or imports to finish before reopening a project.');
      }
      if (!isWorkspaceCaptureCurrent(revision, backendBeforePicker)) {
        return failure('The workspace changed while the file picker was open. Your current work was kept; reopen the project again.');
      }
      const response = await apiClient.post<OpenProjectData>('/api/projects/open', {
        file_path: selected.path, file_grant: selected.grant,
      });
      if (!isBackendEpochCurrent(epoch)) return staleResult();
      if (!response.success || !response.data) return failure(response.message || response.error || 'Project opening failed.');
      if (!isWorkspaceCaptureCurrent(revision, response.data)) {
        markWorkspaceChanged('project-merged-during-edits');
        return failure('Project data were added, but the workspace changed while opening. Your current edits and displayed results were kept. Save a new snapshot before reopening again.');
      }
      // Hydrate synchronously before waiting for queries: no delayed catalog
      // request can overwrite renderer work performed after project restore.
      restoreAnalyses(response.data.renderer);
      restoreWorkspaceSession(response.data.workspace);
      if (response.data.was_empty !== false && response.data.merged !== true) {
        markWorkspaceRestored(response.data);
      } else {
        markWorkspaceChanged('project-merged');
      }
      rememberProject(selected.path);
      void queryClient.invalidateQueries();
      return { status: 'opened', message: response.message || 'Project reopened.' };
    } catch (error) {
      return isBackendEpochCurrent(epoch) ? failure(error) : staleResult();
    } finally {
      finish?.();
      if (finish) publishOperation(null);
    }
  })();
  pendingOpen = completion;
  void completion.finally(() => { if (pendingOpen === completion) pendingOpen = null; });
  return completion;
}
