import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { MenuItemConstructorOptions } from 'electron';
import type { MenuCommand } from '@/types/workspaceCommands';

const mocks = vi.hoisted(() => ({ template: [] as unknown[], setMenu: vi.fn(), openExternal: vi.fn() }));
vi.mock('electron', () => ({
  app: { name: 'Stingray Explorer' },
  Menu: {
    buildFromTemplate: (template: unknown[]) => { mocks.template = template; return template; },
    setApplicationMenu: mocks.setMenu,
  },
  shell: { openExternal: mocks.openExternal },
}));
import { createAppMenu } from '../../electron/menu';

function item(label: string): MenuItemConstructorOptions {
  const search = (items: MenuItemConstructorOptions[]): MenuItemConstructorOptions | undefined => {
    for (const entry of items) {
      if (entry.label === label) return entry;
      if (Array.isArray(entry.submenu)) {
        const found = search(entry.submenu);
        if (found) return found;
      }
    }
    return undefined;
  };
  const result = search(mocks.template as MenuItemConstructorOptions[]);
  if (!result) throw new Error(`Menu item ${label} not found`);
  return result;
}

describe('native menu commands', () => {
  const commands: MenuCommand[] = [];
  const reload = vi.fn();
  beforeEach(() => {
    commands.length = 0;
    reload.mockReset();
    createAppMenu({ isDestroyed: () => false } as Parameters<typeof createAppMenu>[0], (command) => commands.push(command), reload, true);
  });

  it('connects file, workspace, and preference actions through typed commands', () => {
    for (const label of ['Open Data File...', 'Open Project...', 'Save', 'Save As...', 'Export...', 'Toggle Sidebar', 'Preferences...']) {
      item(label).click?.({} as never, {} as never, {} as never);
    }
    expect(commands).toEqual([
      { type: 'open-data' }, { type: 'open-project' }, { type: 'save-project' },
      { type: 'save-project-as' }, { type: 'export' }, { type: 'toggle-sidebar' }, { type: 'preferences' },
    ]);
    expect(item('Save').accelerator).toBe('CmdOrCtrl+S');
    expect(item('Open Project...').accelerator).toBe('CmdOrCtrl+Shift+O');
    item('Open Recent').click?.({} as never, {} as never, {} as never);
    expect(commands.at(-1)).toEqual({ type: 'open-recent' });
  });

  it('routes reload shortcuts through protection rather than native unguarded roles', () => {
    expect(item('Reload').role).toBeUndefined();
    expect(item('Force Reload').role).toBeUndefined();
    item('Reload').click?.({} as never, {} as never, {} as never);
    item('Force Reload').click?.({} as never, {} as never, {} as never);
    expect(reload.mock.calls).toEqual([[], [true]]);
  });

  it('uses actual renderer route paths for analysis navigation', () => {
    item('Power Spectrum').click?.({} as never, {} as never, {} as never);
    item('Phase Folding').click?.({} as never, {} as never, {} as never);
    item('Phaseogram').click?.({} as never, {} as never, {} as never);
    item('Model Builder').click?.({} as never, {} as never, {} as never);
    item('Model Comparison').click?.({} as never, {} as never, {} as never);
    expect(commands).toEqual([
      { type: 'navigate', path: '/quicklook/power-spectrum' },
      { type: 'navigate', path: '/pulsar/folding' },
      { type: 'navigate', path: '/pulsar/phaseogram' },
      { type: 'navigate', path: '/modeling/builder' },
      { type: 'navigate', path: '/modeling/comparison' },
    ]);
  });

  it('offers DevTools only when they are allowed', () => {
    const hasDevTools = (): boolean => JSON.stringify(mocks.template).includes('toggleDevTools');
    expect(hasDevTools()).toBe(true);
    createAppMenu({ isDestroyed: () => false } as Parameters<typeof createAppMenu>[0], () => undefined, reload, false);
    expect(hasDevTools()).toBe(false);
  });
});
