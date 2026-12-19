/**
 * Type definitions for Electron API exposed via preload script
 */
import type { BackendStatus } from './backendStatus';
import type { MenuCommand, WorkspaceActionRequest, WorkspaceActionResponse, WorkspaceState } from './workspaceCommands';

export interface ElectronAPI {
  // File System Operations
  openGrantedFile: (options?: {
    title?: string;
    defaultPath?: string;
    filters?: { name: string; extensions: string[] }[];
    multiple?: boolean;
  }) => Promise<{ path: string; grant: string }[] | null>;

  saveGrantedFile: (options?: {
    title?: string;
    defaultPath?: string;
    filters?: { name: string; extensions: string[] }[];
  }) => Promise<{ path: string; grant: string } | null>;

  // Python Backend Communication
  getBackendPort: () => Promise<number>;

  isPythonRunning: () => Promise<boolean>;

  getBackendStatus: () => Promise<BackendStatus>;

  onBackendStatus: (callback: (status: BackendStatus) => void) => () => void;

  restartPython: () => Promise<void>;

  setWorkspaceState: (state: WorkspaceState) => Promise<void>;

  onMenuCommand: (callback: (command: MenuCommand) => void) => () => void;

  onWorkspaceActionRequested: (callback: (request: WorkspaceActionRequest) => void) => () => void;

  respondToWorkspaceAction: (response: WorkspaceActionResponse) => Promise<boolean>;

  onPythonReady: (callback: (port: number) => void) => () => void;

  onPythonStarting: (callback: () => void) => () => void;

  onPythonError: (callback: (error: string) => void) => () => void;

  // Application Info
  getAppVersion: () => Promise<string>;

  getAppName: () => Promise<string>;

  getPlatform: () => Promise<string>;

  isDev: () => Promise<boolean>;

  // Window Controls
  minimizeWindow: () => void;

  maximizeWindow: () => void;

  closeWindow: () => void;

  quitApplication: () => void;

  toggleFullscreen: () => void;

  openDevTools: () => void;

  // Shell Operations
  openExternal: (url: string) => Promise<void>;

  // Clipboard Operations
  copyToClipboard: (text: string) => void;

  readFromClipboard: () => Promise<string>;

  // Log Events
  onLog: (
    callback: (log: {
      level: 'info' | 'warn' | 'error' | 'debug';
      source: 'python' | 'electron';
      message: string;
    }) => void
  ) => () => void;

  sendLog: (log: { level: 'info' | 'warn' | 'error' | 'debug'; message: string }) => void;

  signalLogReady: () => void;

  // Resource Monitoring
  getElectronResources: () => Promise<{
    main: {
      memory_mb: number;
      heap_used_mb: number;
      heap_total_mb: number;
      cpu_percent?: number;
    };
    renderer: {
      memory_mb: number;
      cpu_percent: number;
    } | null;
    timestamp: number;
  }>;
}

declare global {
  interface Window {
    electronAPI: ElectronAPI;
  }
}

export {};
