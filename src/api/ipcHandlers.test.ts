import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  handlers: new Map<string, (...args: unknown[]) => unknown>(),
  listeners: new Map<string, (...args: unknown[]) => unknown>(),
  openExternal: vi.fn(),
  writeText: vi.fn(),
  readText: vi.fn(() => 'clipboard text'),
  showOpenDialogSync: vi.fn(() => undefined),
  window: {
    minimize: vi.fn(),
    close: vi.fn(),
    webContents: { openDevTools: vi.fn() },
  },
}));

vi.mock('electron', () => ({
  ipcMain: {
    handle: (channel: string, handler: (...args: unknown[]) => unknown) => mocks.handlers.set(channel, handler),
    on: (channel: string, listener: (...args: unknown[]) => unknown) => mocks.listeners.set(channel, listener),
  },
  dialog: { showOpenDialogSync: mocks.showOpenDialogSync, showSaveDialogSync: vi.fn() },
  app: { getVersion: () => '0.0.0', getName: () => 'Stingray Explorer', isPackaged: true, getAppMetrics: () => [] },
  shell: { openExternal: mocks.openExternal },
  clipboard: { writeText: mocks.writeText, readText: mocks.readText },
  BrowserWindow: { fromWebContents: () => mocks.window },
}));
vi.mock('../../electron/pythonManager', () => ({ PythonManager: class {} }));

import { setupIpcHandlers } from '../../electron/ipcHandlers';

const trusted = { sender: 'app' };
const untrusted = { sender: 'child frame' };

function install(allowDevTools: boolean): void {
  mocks.handlers.clear();
  mocks.listeners.clear();
  setupIpcHandlers(
    () => null,
    async () => undefined,
    () => ({ phase: 'stopped' }) as never,
    (event) => event === (trusted as never),
    allowDevTools
  );
}

const invoke = (channel: string, event: object, ...args: unknown[]): unknown =>
  mocks.handlers.get(channel)!(event, ...args);
const send = (channel: string, event: object, ...args: unknown[]): unknown =>
  mocks.listeners.get(channel)!(event, ...args);

describe('IPC hardening', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    install(false);
  });

  it('opens only https and mailto links, and only for the application frame', async () => {
    await invoke('shell:openExternal', trusted, 'https://docs.stingray.science/');
    expect(mocks.openExternal).toHaveBeenCalledWith('https://docs.stingray.science/');

    await expect(invoke('shell:openExternal', trusted, 'file:///etc/passwd')).rejects.toThrow(/https and mailto/);
    await expect(invoke('shell:openExternal', untrusted, 'https://docs.stingray.science/')).rejects.toThrow(/trusted application frame/);
    expect(mocks.openExternal).toHaveBeenCalledTimes(1);
  });

  it('keeps the clipboard away from untrusted frames', () => {
    send('clipboard:copy', untrusted, 'secret');
    send('clipboard:copy', trusted, { not: 'text' });
    expect(mocks.writeText).not.toHaveBeenCalled();
    send('clipboard:copy', trusted, 'value');
    expect(mocks.writeText).toHaveBeenCalledWith('value');

    expect(() => invoke('clipboard:read', untrusted)).toThrow(/trusted application frame/);
    expect(invoke('clipboard:read', trusted)).toBe('clipboard text');
  });

  it('ignores window commands from untrusted frames', () => {
    send('window:minimize', untrusted);
    send('window:close', untrusted);
    expect(mocks.window.minimize).not.toHaveBeenCalled();
    expect(mocks.window.close).not.toHaveBeenCalled();
    send('window:close', trusted);
    expect(mocks.window.close).toHaveBeenCalledTimes(1);
  });

  it('refuses native dialogs to untrusted frames', async () => {
    await expect(invoke('dialog:openGrantedFile', untrusted)).rejects.toThrow(/trusted application frame/);
    expect(mocks.showOpenDialogSync).not.toHaveBeenCalled();
  });

  it('opens DevTools only when they are allowed and the request is trusted', () => {
    send('window:openDevTools', trusted);
    expect(mocks.window.webContents.openDevTools).not.toHaveBeenCalled();

    install(true);
    send('window:openDevTools', untrusted);
    expect(mocks.window.webContents.openDevTools).not.toHaveBeenCalled();
    send('window:openDevTools', trusted);
    expect(mocks.window.webContents.openDevTools).toHaveBeenCalledTimes(1);
  });
});
