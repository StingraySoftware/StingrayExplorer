/** Commands emitted only by the owned native application menu. */
export type MenuCommand =
  | { type: 'open-data' | 'open-project' | 'open-recent' | 'save-project' | 'save-project-as' | 'export' | 'toggle-sidebar' | 'preferences' }
  | { type: 'open-project-file'; path: string }
  | { type: 'navigate'; path: string };

export type WorkspaceAction = 'restart' | 'close' | 'quit' | 'reload';

export interface WorkspaceState {
  revision: number;
  dirty: boolean;
  busy: boolean;
}

export interface WorkspaceActionRequest {
  id: string;
  action: WorkspaceAction;
  revision: number;
}

export interface WorkspaceActionResponse {
  id: string;
  allow: boolean;
  revision: number;
  /** Only an explicit user decision may discard unsaved analysis changes. */
  discard?: boolean;
}
