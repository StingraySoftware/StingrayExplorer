import { contextBridge, ipcRenderer } from 'electron';
import type { BackendStatus } from '../src/types/backendStatus';
import type { MenuCommand, WorkspaceActionRequest, WorkspaceActionResponse, WorkspaceState } from '../src/types/workspaceCommands';

let workspaceGuardListeners = 0;

/**
 * Electron API exposed to the renderer process via context bridge
 * All communication between renderer and main process goes through here
 */
const electronAPI = {
  // ============================================
  // File System Operations
  // ============================================

  /** Open native-selected files with short-lived backend-verifiable grants. */
  openGrantedFile: (options?: {
    title?: string;
    defaultPath?: string;
    filters?: { name: string; extensions: string[] }[];
    multiple?: boolean;
  }): Promise<{ path: string; grant: string }[] | null> =>
    ipcRenderer.invoke('dialog:openGrantedFile', options),

  /** Select an export destination and bind a write grant to that exact path. */
  saveGrantedFile: (options?: {
    title?: string;
    defaultPath?: string;
    filters?: { name: string; extensions: string[] }[];
  }): Promise<{ path: string; grant: string } | null> =>
    ipcRenderer.invoke('dialog:saveGrantedFile', options),

  // ============================================
  // Python Backend Communication
  // ============================================

  /**
   * Get the port the Python backend is running on
   */
  getBackendPort: (): Promise<number> => ipcRenderer.invoke('python:getPort'),

  /**
   * Check if Python backend is running
   */
  isPythonRunning: (): Promise<boolean> => ipcRenderer.invoke('python:isRunning'),

  /** Get the atomic main-process backend lifecycle snapshot. */
  getBackendStatus: (): Promise<BackendStatus> => ipcRenderer.invoke('python:getStatus'),

  /** Subscribe to revisioned backend lifecycle snapshots. */
  onBackendStatus: (callback: (status: BackendStatus) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, status: BackendStatus): void =>
      callback(status);
    ipcRenderer.on('python:status', handler);
    return () => ipcRenderer.removeListener('python:status', handler);
  },

  /**
   * Restart the Python backend
   */
  restartPython: (): Promise<void> => ipcRenderer.invoke('python:restart'),

  setWorkspaceState: (state: WorkspaceState): Promise<void> => ipcRenderer.invoke('workspace:state', state),

  onMenuCommand: (callback: (command: MenuCommand) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, command: MenuCommand): void => callback(command);
    ipcRenderer.on('menu:command', handler);
    return () => ipcRenderer.removeListener('menu:command', handler);
  },

  onWorkspaceActionRequested: (callback: (request: WorkspaceActionRequest) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, request: WorkspaceActionRequest): void => callback(request);
    ipcRenderer.on('workspace:action', handler);
    workspaceGuardListeners += 1;
    ipcRenderer.send('workspace:guardReady', true);
    let active = true;
    return () => {
      if (!active) return;
      active = false;
      ipcRenderer.removeListener('workspace:action', handler);
      workspaceGuardListeners -= 1;
      if (workspaceGuardListeners === 0) ipcRenderer.send('workspace:guardReady', false);
    };
  },

  respondToWorkspaceAction: (response: WorkspaceActionResponse): Promise<boolean> =>
    ipcRenderer.invoke('workspace:respond', response),

  /** @deprecated Use onBackendStatus for revision-safe lifecycle updates. */
  onPythonReady: (callback: (port: number) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, port: number): void => callback(port);
    ipcRenderer.on('python:ready', handler);
    return () => ipcRenderer.removeListener('python:ready', handler);
  },

  /** @deprecated Use onBackendStatus for revision-safe lifecycle updates. */
  onPythonStarting: (callback: () => void): (() => void) => {
    const handler = (): void => callback();
    ipcRenderer.on('python:starting', handler);
    return () => ipcRenderer.removeListener('python:starting', handler);
  },

  /** @deprecated Use onBackendStatus for revision-safe lifecycle updates. */
  onPythonError: (callback: (error: string) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, error: string): void => callback(error);
    ipcRenderer.on('python:error', handler);
    return () => ipcRenderer.removeListener('python:error', handler);
  },

  // ============================================
  // Application Info
  // ============================================

  /**
   * Get the application version
   */
  getAppVersion: (): Promise<string> => ipcRenderer.invoke('app:getVersion'),

  /**
   * Get the application name
   */
  getAppName: (): Promise<string> => ipcRenderer.invoke('app:getName'),

  /**
   * Get platform information
   */
  getPlatform: (): Promise<string> => ipcRenderer.invoke('app:getPlatform'),

  /**
   * Check if running in development mode
   */
  isDev: (): Promise<boolean> => ipcRenderer.invoke('app:isDev'),

  // ============================================
  // Window Controls
  // ============================================

  /**
   * Minimize the window
   */
  minimizeWindow: (): void => ipcRenderer.send('window:minimize'),

  /**
   * Maximize/restore the window
   */
  maximizeWindow: (): void => ipcRenderer.send('window:maximize'),

  /**
   * Close the window
   */
  closeWindow: (): void => ipcRenderer.send('window:close'),

  /** Request a protected application quit on every platform. */
  quitApplication: (): void => ipcRenderer.send('app:quit'),

  /**
   * Toggle fullscreen mode
   */
  toggleFullscreen: (): void => ipcRenderer.send('window:toggleFullscreen'),

  /**
   * Open Chrome DevTools
   */
  openDevTools: (): void => ipcRenderer.send('window:openDevTools'),

  // ============================================
  // Shell Operations
  // ============================================

  /**
   * Open a URL in the default browser
   */
  openExternal: (url: string): Promise<void> => ipcRenderer.invoke('shell:openExternal', url),

  // ============================================
  // Clipboard Operations
  // ============================================

  /**
   * Copy text to clipboard
   */
  copyToClipboard: (text: string): void => ipcRenderer.send('clipboard:copy', text),

  /**
   * Read text from clipboard
   */
  readFromClipboard: (): Promise<string> => ipcRenderer.invoke('clipboard:read'),

  // ============================================
  // Log Events
  // ============================================

  /**
   * Subscribe to log messages from main process
   */
  onLog: (
    callback: (log: { level: 'info' | 'warn' | 'error' | 'debug'; source: 'python' | 'electron'; message: string }) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      log: { level: 'info' | 'warn' | 'error' | 'debug'; source: 'python' | 'electron'; message: string }
    ): void => callback(log);
    ipcRenderer.on('log:message', handler);
    return () => ipcRenderer.removeListener('log:message', handler);
  },

  /**
   * Send a log message from renderer to main (for aggregation)
   */
  sendLog: (log: { level: 'info' | 'warn' | 'error' | 'debug'; message: string }): void => {
    ipcRenderer.send('log:fromRenderer', log);
  },

  /**
   * Signal that the renderer is ready to receive logs
   */
  signalLogReady: (): void => {
    ipcRenderer.send('log:rendererReady');
  },

  // ============================================
  // Resource Monitoring
  // ============================================

  /**
   * Get Electron process resource usage (main + renderer)
   */
  getElectronResources: (): Promise<{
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
  }> => ipcRenderer.invoke('resources:getElectronUsage'),
};

// Expose the API to the renderer process
contextBridge.exposeInMainWorld('electronAPI', electronAPI);

// Type declaration for the exposed API
export type ElectronAPI = typeof electronAPI;
