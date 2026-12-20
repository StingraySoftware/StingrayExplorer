import { app, BrowserWindow, dialog, shell, ipcMain, Menu, MenuItem, type IpcMainEvent, type IpcMainInvokeEvent } from 'electron';
import path from 'path';
import { PythonManager, LogLevel, LogSource, LogMessage } from './pythonManager';
import { setupIpcHandlers } from './ipcHandlers';
import { projectArgument, projectFileHint } from './projectFile';
import { createAppMenu } from './menu';
import {
  BackendStatusStore,
  type BackendStatusTransition,
} from './backendStatus';
import {
  isTrustedRendererLocation,
  shouldAuthenticateBackendRequest,
  withBackendSessionHeader,
} from './backendSessionPolicy';
import { BackendLifecycle } from './backendLifecycle';
import { WorkspaceActionGate, validatedWorkspaceState } from './workspaceActionGate';
import { watchWorkspaceDocument } from './workspaceDocument';
import { rendererEntry } from './rendererEntry';
import { devToolsAllowed, isAllowedExternalUrl } from './securityPolicy';
import type { MenuCommand, WorkspaceAction, WorkspaceActionResponse, WorkspaceState } from '../src/types/workspaceCommands';

let mainWindow: BrowserWindow | null = null;
let rendererReady = false;
let rendererEntryUrl = '';
let workspaceRendererReady = false;
let workspaceGuardRegistered = false;
let pendingWorkspaceState: WorkspaceState | null = null;
let allowQuit = false;
let quitting = false;
let executionBlocked = false;
let lockedWindow: BrowserWindow | null = null;
let lockedWindowWasEnabled = true;
let lockedMenuItems: { item: MenuItem; enabled: boolean }[] = [];
const approvedWindowClose = new WeakSet<BrowserWindow>();
const approvedReload = new WeakSet<BrowserWindow>();
const pendingMenuCommands: MenuCommand[] = [];
const logHistory: LogMessage[] = [];  // Persistent history for replay
const MAX_LOG_HISTORY = 100;

const backendStatusStore = new BackendStatusStore((status) => {
  if (!mainWindow || mainWindow.isDestroyed()) return;

  mainWindow.webContents.send('python:status', status);

  // Retain the existing public bridge events for compatibility. The renderer
  // application uses only the atomic python:status contract below.
  switch (status.phase) {
    case 'starting':
      mainWindow.webContents.send('python:starting');
      break;
    case 'ready':
      mainWindow.webContents.send('python:ready', status.port);
      break;
    case 'error':
      mainWindow.webContents.send('python:error', status.error);
      break;
    case 'stopping':
    case 'stopped':
      break;
  }
});

function publishBackendStatus(transition: BackendStatusTransition): void {
  backendStatusStore.publish(transition);
}

const backendLifecycle = new BackendLifecycle<PythonManager>({
  create: () => {
    const manager = new PythonManager();
    manager.setLogCallback((level, message, source) => sendLog(level, message, source));
    manager.setUnexpectedExitCallback(({ code, signal }) => {
      if (!backendLifecycle.isCurrent(manager)) return;
      const reason = getUnexpectedExitReason(code, signal);
      sendLog('error', `Python backend exited unexpectedly with ${reason}`);
      publishBackendStatus({ phase: 'error', error: `The Python backend exited unexpectedly (${reason}). Restart the backend to continue.` });
    });
    return manager;
  },
  publish: publishBackendStatus,
  onError: (error) => {
    sendLog('error', `Failed to start Python backend: ${getSafeBackendError(error)}`);
    dialog.showErrorBox('Python Backend Error', `Failed to start the Python backend.\n\n${getSafeBackendError(error)}`);
  },
});

const workspaceActionGate = new WorkspaceActionGate({
  setExecutionBlocked: (blocked) => setWorkspaceInputBlocked(blocked),
  sendRequest: (request) => {
    if (!mainWindow || mainWindow.isDestroyed() || !workspaceRendererReady) throw new Error('The workspace renderer is unavailable');
    mainWindow.webContents.send('workspace:action', request);
  },
  confirmUnavailable: async (action, state) => {
    if (state.busy) {
      const options = {
        type: 'warning' as const,
        title: 'Project operation in progress',
        message: 'A project save or reopen operation is still in progress.',
        detail: 'Keep the application open until that operation finishes before closing, restarting, or reloading the workspace.',
        buttons: ['Keep Application Open'],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      };
      if (mainWindow && !mainWindow.isDestroyed()) await dialog.showMessageBox(mainWindow, options);
      else await dialog.showMessageBox(options);
      return false;
    }
    const options = {
      type: 'warning' as const,
      title: 'Unsaved analysis workspace',
      message: `The workspace cannot respond before ${action === 'quit' ? 'quitting' : action === 'close' ? 'closing' : action === 'reload' ? 'reloading' : 'restarting'}.`,
      detail: `${state.dirty ? 'There may be unsaved analysis data or edits. ' : ''}${state.busy ? 'Scientific work is still running. ' : ''}Cancel to keep the backend available, or explicitly discard this work and continue.`,
      buttons: ['Discard Changes and Continue', 'Cancel'],
      defaultId: 1,
      cancelId: 1,
      noLink: true,
    };
    const result = mainWindow && !mainWindow.isDestroyed()
      ? await dialog.showMessageBox(mainWindow, options)
      : await dialog.showMessageBox(options);
    return result.response === 0;
  },
});

function isTrustedWorkspaceSender(event: IpcMainEvent | IpcMainInvokeEvent): boolean {
  if (!mainWindow || mainWindow.isDestroyed() || event.sender !== mainWindow.webContents) return false;
  const frame = event.senderFrame;
  return frame !== null && frame === mainWindow.webContents.mainFrame &&
    isTrustedRendererLocation(frame.url, rendererEntryUrl);
}

function dispatchMenuCommand(command: MenuCommand): void {
  if (executionBlocked || quitting) return;
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (!workspaceRendererReady) {
    if (pendingMenuCommands.length < 10) pendingMenuCommands.push(command);
    return;
  }
  mainWindow.webContents.send('menu:command', command);
}

function setWorkspaceInputBlocked(blocked: boolean): void {
  if (executionBlocked === blocked) return;
  executionBlocked = blocked;
  if (blocked) {
    lockedWindow = mainWindow && !mainWindow.isDestroyed() ? mainWindow : null;
    lockedWindowWasEnabled = lockedWindow?.isEnabled() ?? true;
    lockedWindow?.setEnabled(false);
    const visit = (items: MenuItem[]): void => {
      for (const item of items) {
        lockedMenuItems.push({ item, enabled: item.enabled });
        item.enabled = false;
        if (item.submenu) visit(item.submenu.items);
      }
    };
    const menu = Menu.getApplicationMenu();
    if (menu) visit(menu.items);
  } else {
    if (lockedWindow && !lockedWindow.isDestroyed()) lockedWindow.setEnabled(lockedWindowWasEnabled);
    lockedWindow = null;
    for (const { item, enabled } of lockedMenuItems) item.enabled = enabled;
    lockedMenuItems = [];
  }
}

function protectedAction(action: WorkspaceAction, perform: () => Promise<void> | void): Promise<boolean> {
  return workspaceActionGate.run(action, perform).catch((error) => {
    sendLog('error', `Could not ${action} the workspace: ${getSafeBackendError(error)}`);
    dialog.showErrorBox('Workspace operation failed', getSafeBackendError(error));
    return false;
  });
}

async function restartBackend(): Promise<void> {
  await protectedAction('restart', () => backendLifecycle.restart());
}

function reloadWindow(ignoreCache = false): void {
  const window = mainWindow;
  if (!window || window.isDestroyed()) return;
  void protectedAction('reload', () => {
    if (window.isDestroyed()) return;
    approvedReload.add(window);
    if (ignoreCache) window.webContents.reloadIgnoringCache();
    else window.webContents.reload();
  });
}

async function finishQuit(): Promise<void> {
  quitting = true;
  try { await backendLifecycle.stop(); }
  catch (error) { quitting = false; throw error; }
  allowQuit = true;
  if (mainWindow && !mainWindow.isDestroyed()) approvedWindowClose.add(mainWindow);
  app.quit();
}

function getSafeBackendError(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function getUnexpectedExitReason(code: number | null, signal: NodeJS.Signals | null): string {
  if (signal) return `signal ${signal}`;
  return `exit code ${code ?? 'unknown'}`;
}

const isDev = !app.isPackaged;
const allowDevTools = devToolsAllowed(app.isPackaged);

/**
 * Send a log message to the renderer process
 * Always stores in history for replay on new connections
 */
function sendLog(level: LogLevel, message: string, source: LogSource = 'electron'): void {
  console.log(`[${source}] ${message}`);
  const logMessage: LogMessage = { level, source, message };

  // Always store in history for replay
  logHistory.push(logMessage);
  if (logHistory.length > MAX_LOG_HISTORY) {
    logHistory.shift();
  }

  // Send immediately if renderer ready
  if (rendererReady && mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('log:message', logMessage);
  }
}

async function createWindow(): Promise<void> {
  if (quitting || allowQuit) return;
  const entry = rendererEntry(app.isPackaged, __dirname, process.env.ELECTRON_RENDERER_URL);
  rendererEntryUrl = entry.url;
  rendererReady = false;
  workspaceRendererReady = false;
  workspaceGuardRegistered = false;
  pendingWorkspaceState = null;
  workspaceActionGate.setRendererReady(false);
  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 1024,
    minHeight: 768,
    show: false, // Don't show until ready
    webPreferences: {
      // .cjs extension is load-bearing: see the preload output comment in
      // electron.vite.config.ts ("type": "module" + Electron >= ~29).
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      // The bundled preload needs only contextBridge and ipcRenderer, both of
      // which a sandboxed preload may use, so the renderer runs in the OS
      // sandbox with no Node.js access at all.
      sandbox: true,
      devTools: allowDevTools,
      webviewTag: false,
    },
    titleBarStyle: process.platform === 'darwin' ? 'hiddenInset' : 'default',
    // Pin the traffic lights (y:24 centers them in the 64px app header) and
    // enable the Window Controls Overlay API so the renderer can size its
    // titlebar inset from env(titlebar-area-x) — which tracks page zoom and
    // fullscreen, unlike any fixed pixel offset.
    trafficLightPosition: { x: 16, y: 24 },
    titleBarOverlay: true,
    icon: isDev
      ? path.join(__dirname, '../resources/icon.png')
      : path.join(process.resourcesPath, 'icon.png'),
    backgroundColor: '#ffffff',
  });

  // Set up the application menu
  createAppMenu(mainWindow, dispatchMenuCommand, reloadWindow, allowDevTools);

  const ownedWindow = mainWindow;
  ownedWindow.webContents.on('before-input-event', (event) => {
    if (executionBlocked) event.preventDefault();
  });
  ownedWindow.webContents.on('before-mouse-event', (event) => {
    if (executionBlocked) event.preventDefault();
  });
  ownedWindow.on('close', (event) => {
    if (allowQuit || approvedWindowClose.has(ownedWindow)) return;
    event.preventDefault();
    if (process.platform !== 'darwin') {
      void protectedAction('quit', finishQuit);
    } else {
      void protectedAction('close', () => {
        if (ownedWindow.isDestroyed()) return;
        approvedWindowClose.add(ownedWindow);
        ownedWindow.close();
      });
    }
  });
  ownedWindow.webContents.on('will-prevent-unload', (event) => {
    if (allowQuit || approvedWindowClose.has(ownedWindow) || approvedReload.has(ownedWindow)) {
      // Electron intentionally reverses the usual meaning for this event:
      // preventDefault overrides the renderer's beforeunload cancellation.
      event.preventDefault();
    } else {
      reloadWindow();
    }
  });
  const rendererUnavailable = () => {
    workspaceRendererReady = false;
    workspaceActionGate.setRendererReady(false);
  };
  const documentUnavailable = () => {
    workspaceGuardRegistered = false;
    pendingWorkspaceState = null;
    rendererUnavailable();
  };
  const stopWatchingDocument = watchWorkspaceDocument(ownedWindow.webContents, documentUnavailable);
  ownedWindow.webContents.on('unresponsive', rendererUnavailable);
  ownedWindow.webContents.on('responsive', () => {
    if (workspaceGuardRegistered) {
      if (pendingWorkspaceState) {
        workspaceActionGate.updateState(pendingWorkspaceState);
        pendingWorkspaceState = null;
      }
      workspaceRendererReady = true;
      workspaceActionGate.setRendererReady(true);
    }
  });
  ownedWindow.webContents.on('did-finish-load', () => approvedReload.delete(ownedWindow));

  // Show window when ready
  mainWindow.once('ready-to-show', () => {
    mainWindow?.show();
    // In development DevTools open from the View menu (Ctrl+Shift+I).
  });

  // Handle external links: the application never opens a second window, and
  // only https and mailto links are passed on to the operating system.
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedExternalUrl(url)) void shell.openExternal(url);
    else sendLog('warn', 'Refused to open a link that is not https or mailto');
    return { action: 'deny' };
  });
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isTrustedRendererLocation(url, rendererEntryUrl)) event.preventDefault();
  });

  // Authenticate only requests issued by this trusted top-level application
  // document to the exact Electron-managed backend. Renderer JavaScript never
  // receives the per-launch credential, and child/navigated pages are excluded.
  const trustedWindow = mainWindow;
  trustedWindow.webContents.session.webRequest.onBeforeSendHeaders(
    { urls: ['http://127.0.0.1/*'] },
    (details, callback) => {
      const manager = backendLifecycle.getManager();
      const authenticate =
        manager !== null &&
        shouldAuthenticateBackendRequest({
          requestUrl: details.url,
          method: details.method,
          backendPort: manager.getPort(),
          requestWebContentsId: details.webContentsId,
          trustedWebContentsId: trustedWindow.webContents.id,
          isMainFrame:
            details.frame?.frameTreeNodeId ===
            trustedWindow.webContents.mainFrame.frameTreeNodeId,
          frameUrl: details.frame?.url ?? '',
          rendererEntryUrl,
        });
      let secret: string | undefined;
      if (authenticate) {
        try {
          secret = manager.getBackendSessionSecret();
        } catch {
          secret = undefined;
        }
      }
      callback({
        requestHeaders: withBackendSessionHeader(details.requestHeaders, secret),
      });
    }
  );

  // Add right-click context menu for copy/paste
  mainWindow.webContents.on('context-menu', (_event, params) => {
    const menu = new Menu();

    // Add "Copy" if text is selected
    if (params.selectionText) {
      menu.append(new MenuItem({
        label: 'Copy',
        role: 'copy',
      }));
    }

    // Add "Paste" if in an editable field
    if (params.isEditable) {
      menu.append(new MenuItem({
        label: 'Paste',
        role: 'paste',
      }));
    }

    // Add "Cut" if text is selected and in editable field
    if (params.selectionText && params.isEditable) {
      menu.insert(0, new MenuItem({
        label: 'Cut',
        role: 'cut',
      }));
    }

    // Add "Select All" for editable fields
    if (params.isEditable) {
      menu.append(new MenuItem({
        label: 'Select All',
        role: 'selectAll',
      }));
    }

    // Only show menu if it has items
    if (menu.items.length > 0) {
      menu.popup();
    }
  });

  // Load the app
  if (entry.kind === 'packaged') await mainWindow.loadFile(entry.filePath);
  else await mainWindow.loadURL(entry.url);

  mainWindow.on('closed', () => {
    stopWatchingDocument();
    documentUnavailable();
    pendingMenuCommands.length = 0;
    mainWindow = null;
  });
}

// Handle renderer ready signal
ipcMain.on('log:rendererReady', (event) => {
  if (!isTrustedWorkspaceSender(event)) return;
  rendererReady = true;
  // Note: We no longer replay log history here to avoid duplicate logs.
  // Early startup logs are visible in the terminal.
  // Real-time logs come through the Python SSE stream once the backend is ready.
});

ipcMain.handle('workspace:state', (event, state: WorkspaceState) => {
  if (!isTrustedWorkspaceSender(event)) throw new Error('Workspace state is not from the trusted application frame');
  const value = validatedWorkspaceState(state);
  // A new document may start its local revision at zero. Do not clear the
  // last-known dirty fail-safe until its action handler has completed setup.
  if (workspaceRendererReady) workspaceActionGate.updateState(value);
  else pendingWorkspaceState = value;
});
ipcMain.on('workspace:guardReady', (event, ready: boolean) => {
  if (!isTrustedWorkspaceSender(event) || typeof ready !== 'boolean') return;
  workspaceGuardRegistered = ready;
  workspaceRendererReady = ready;
  if (ready && pendingWorkspaceState) {
    workspaceActionGate.updateState(pendingWorkspaceState);
    pendingWorkspaceState = null;
  }
  workspaceActionGate.setRendererReady(ready);
  if (ready) {
    for (const command of pendingMenuCommands.splice(0)) dispatchMenuCommand(command);
  }
});
ipcMain.handle('workspace:respond', (event, response: WorkspaceActionResponse) => {
  if (!isTrustedWorkspaceSender(event)) throw new Error('Workspace response is not from the trusted application frame');
  return workspaceActionGate.respond(response);
});

// One instance per user profile. A second instance cannot share the first
// one's authenticated backend and would refuse the backend it finds on the
// port, so it hands focus to the running window and exits. app.exit skips
// 'before-quit', whose unsaved-work gate would wait for a renderer that a
// second instance never starts.
const sandboxUnavailable = app.isPackaged && process.platform === 'linux' && app.commandLine.hasSwitch('no-sandbox');
const primaryInstance = !sandboxUnavailable && app.requestSingleInstanceLock();
if (sandboxUnavailable) {
  const title = 'Chromium sandbox unavailable';
  const message = 'Stingray Explorer requires the Chromium sandbox. Install the native DEB or RPM package, or ask your system administrator to configure the extracted AppImage with application-specific AppArmor user namespace permissions. See the packaging guide.';
  console.error(`${title}: ${message}`);
  // Wait only for the native error dialog. Do not admit a second instance,
  // start a scientific process or create a renderer without the sandbox.
  void app.whenReady().then(() => {
    dialog.showErrorBox(title, message);
    app.exit(1);
  }).catch(() => app.exit(1));
} else if (!primaryInstance) {
  app.exit(0);
} else {
  const requestProject = (file: string): void => {
    const command: MenuCommand = { type: 'open-project-file', path: file };
    if (!mainWindow || mainWindow.isDestroyed()) {
      if (pendingMenuCommands.length < 10) pendingMenuCommands.push(command);
    } else dispatchMenuCommand(command);
  };
  if (process.platform === 'darwin') {
    app.on('open-file', (event, file) => {
      event.preventDefault();
      const hint = projectFileHint(file);
      if (!hint || quitting || allowQuit) return;
      requestProject(hint);
      if (app.isReady()) void showMainWindow();
    });
  } else {
    const file = projectArgument(process.argv);
    if (file) requestProject(file);
  }
  app.on('second-instance', (_event, argv) => {
    const file = projectArgument(argv);
    if (file && process.platform !== 'darwin') requestProject(file);
    void showMainWindow();
  });
}

async function showMainWindow(): Promise<void> {
  if (!app.isReady() || quitting || allowQuit) return;
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
    return;
  }
  if (BrowserWindow.getAllWindows().length > 0) return;
  // On macOS the app outlives its last window; reopen it as the dock does.
  await createWindow();
  if (quitting || allowQuit) return;
  // The freshly-loaded renderer subscribes and reads the authoritative
  // snapshot, so a ready notification does not need to be timed around its
  // mount. Reinitialize only if the process is no longer running.
  if (!backendLifecycle.getManager()?.getIsRunning()) {
    await backendLifecycle.start();
  }
}

// App lifecycle
app.whenReady().then(async () => {
  if (!primaryInstance) return;
  // Set the application name (important for Linux desktop integration)
  app.setName('Stingray Explorer');

  // Set up IPC handlers before creating window
  setupIpcHandlers(
    () => backendLifecycle.getManager(),
    restartBackend,
    () => backendStatusStore.getSnapshot(),
    isTrustedWorkspaceSender,
    allowDevTools
  );

  await createWindow();
  if (!quitting && !allowQuit) await backendLifecycle.start();

  app.on('activate', async () => {
    if (quitting || allowQuit) return;
    // On macOS, re-create the window when the dock icon is clicked.
    if (BrowserWindow.getAllWindows().length === 0) await showMainWindow();
  });
});

app.on('window-all-closed', () => {
  // On macOS the app (and its Python backend) stays alive when all windows are
  // closed — the user reopens via the dock and we want the backend still there
  // to reconnect to. Tearing it down here meant a reopened window had no backend
  // and got stuck on "Starting...". Only fully shut down on platforms where
  // closing the last window means quitting; final cleanup lives in 'before-quit'.
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

app.on('before-quit', (event) => {
  if (allowQuit) return;
  event.preventDefault();
  void protectedAction('quit', finishQuit);
});

// Handle uncaught exceptions
process.on('uncaughtException', (error) => {
  sendLog('error', `Uncaught exception: ${error.message}`);
  dialog.showErrorBox('Unexpected Error', `An unexpected error occurred:\n\n${error.message}`);
});

process.on('unhandledRejection', (reason) => {
  sendLog('error', `Unhandled rejection: ${reason}`);
});
