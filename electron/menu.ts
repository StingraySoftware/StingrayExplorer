import { app, Menu, shell, BrowserWindow, MenuItemConstructorOptions } from 'electron';
import type { MenuCommand } from '../src/types/workspaceCommands';

const isMac = process.platform === 'darwin';

/**
 * Create the application menu
 */
export function createAppMenu(
  mainWindow: BrowserWindow,
  onCommand: (command: MenuCommand) => void,
  reloadWindow: (ignoreCache?: boolean) => void,
  allowDevTools: boolean
): void {
  const dispatch = (command: MenuCommand): void => {
    if (!mainWindow.isDestroyed()) onCommand(command);
  };
  const template: MenuItemConstructorOptions[] = [
    // App menu (macOS only)
    ...(isMac
      ? [
          {
            label: app.name,
            submenu: [
              { role: 'about' as const },
              { type: 'separator' as const },
              {
                label: 'Preferences...',
                accelerator: 'CmdOrCtrl+,',
                click: (): void => {
                  dispatch({ type: 'preferences' });
                },
              },
              { type: 'separator' as const },
              { role: 'services' as const },
              { type: 'separator' as const },
              { role: 'hide' as const },
              { role: 'hideOthers' as const },
              { role: 'unhide' as const },
              { type: 'separator' as const },
              { role: 'quit' as const },
            ],
          },
        ]
      : []),

    // File menu
    {
      label: 'File',
      submenu: [
        {
          label: 'Open Data File...',
          accelerator: 'CmdOrCtrl+O',
          click: (): void => {
            dispatch({ type: 'open-data' });
          },
        },
        {
          label: 'Open Project...',
          accelerator: 'CmdOrCtrl+Shift+O',
          click: (): void => dispatch({ type: 'open-project' }),
        },
        {
          label: 'Open Recent',
          click: (): void => dispatch({ type: 'open-recent' }),
        },
        { type: 'separator' },
        {
          label: 'Save',
          accelerator: 'CmdOrCtrl+S',
          click: (): void => {
            dispatch({ type: 'save-project' });
          },
        },
        {
          label: 'Save As...',
          accelerator: 'CmdOrCtrl+Shift+S',
          click: (): void => {
            dispatch({ type: 'save-project-as' });
          },
        },
        {
          label: 'Export...',
          accelerator: 'CmdOrCtrl+E',
          click: (): void => {
            dispatch({ type: 'export' });
          },
        },
        { type: 'separator' },
        isMac ? { role: 'close' as const } : { role: 'quit' as const },
      ],
    },

    // Edit menu
    {
      label: 'Edit',
      submenu: [
        { role: 'undo' },
        { role: 'redo' },
        { type: 'separator' },
        { role: 'cut' },
        { role: 'copy' },
        { role: 'paste' },
        ...(isMac
          ? [
              { role: 'pasteAndMatchStyle' as const },
              { role: 'delete' as const },
              { role: 'selectAll' as const },
            ]
          : [{ role: 'delete' as const }, { type: 'separator' as const }, { role: 'selectAll' as const },
            { type: 'separator' as const }, { label: 'Preferences...', accelerator: 'CmdOrCtrl+,', click: (): void => dispatch({ type: 'preferences' }) }]),
      ],
    },

    // View menu
    {
      label: 'View',
      submenu: [
        { label: 'Reload', accelerator: 'CmdOrCtrl+R', click: (): void => reloadWindow() },
        { label: 'Force Reload', accelerator: 'CmdOrCtrl+Shift+R', click: (): void => reloadWindow(true) },
        ...(allowDevTools ? [{ role: 'toggleDevTools' as const }] : []),
        { type: 'separator' },
        { role: 'resetZoom' },
        { role: 'zoomIn' },
        { role: 'zoomOut' },
        { type: 'separator' },
        { role: 'togglefullscreen' },
        { type: 'separator' },
        {
          label: 'Toggle Sidebar',
          accelerator: 'CmdOrCtrl+B',
          click: (): void => {
            dispatch({ type: 'toggle-sidebar' });
          },
        },
      ],
    },

    // Analysis menu
    {
      label: 'Analysis',
      submenu: [
        {
          label: 'QuickLook',
          submenu: [
            {
              label: 'Dashboard',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/quicklook/dashboard' });
              },
            },
            {
              label: 'Power Spectrum',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/quicklook/power-spectrum' });
              },
            },
            {
              label: 'Light Curve',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/quicklook/light-curve' });
              },
            },
            {
              label: 'Cross Spectrum',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/quicklook/cross-spectrum' });
              },
            },
          ],
        },
        {
          label: 'Pulsar',
          submenu: [
            {
              label: 'Period Search',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/pulsar/search' });
              },
            },
            {
              label: 'Phase Folding',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/pulsar/folding' });
              },
            },
            {
              label: 'Phaseogram',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/pulsar/phaseogram' });
              },
            },
          ],
        },
        {
          label: 'Modeling',
          submenu: [
            {
              label: 'Model Builder',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/modeling/builder' });
              },
            },
            {
              label: 'MCMC Fitting',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/modeling/mcmc' });
              },
            },
            {
              label: 'Model Comparison',
              click: (): void => {
                dispatch({ type: 'navigate', path: '/modeling/comparison' });
              },
            },
          ],
        },
        { type: 'separator' },
        {
          label: 'Simulator',
          click: (): void => {
            dispatch({ type: 'navigate', path: '/simulator' });
          },
        },
      ],
    },

    // Window menu
    {
      label: 'Window',
      submenu: [
        { role: 'minimize' },
        { role: 'zoom' },
        ...(isMac
          ? [{ type: 'separator' as const }, { role: 'front' as const }, { type: 'separator' as const }, { role: 'window' as const }]
          : [{ role: 'close' as const }]),
      ],
    },

    // Help menu
    {
      role: 'help',
      submenu: [
        {
          label: 'Stingray Documentation',
          click: async (): Promise<void> => {
            await shell.openExternal('https://docs.stingray.science/');
          },
        },
        {
          label: 'Stingray Explorer Wiki',
          click: async (): Promise<void> => {
            await shell.openExternal('https://stingrayexplorer.readthedocs.io/');
          },
        },
        { type: 'separator' },
        {
          label: 'Report Issue',
          click: async (): Promise<void> => {
            await shell.openExternal('https://github.com/StingraySoftware/StingrayExplorer/issues');
          },
        },
        { type: 'separator' },
        {
          label: 'About Stingray',
          click: async (): Promise<void> => {
            await shell.openExternal('https://stingray.science/');
          },
        },
      ],
    },
  ];

  const menu = Menu.buildFromTemplate(template);
  Menu.setApplicationMenu(menu);
}
