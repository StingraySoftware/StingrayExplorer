import { quickLookFields } from './quickLookFields';
import { act, renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import { useWorkspaceState, workspaceSession, restoreWorkspaceSession, onWorkspaceRestored, recordWorkspacePath, setWorkspaceFields } from './workspaceSession';
import { publishBackendEpoch } from './backendEpoch';
import { useUIStore } from '@/store/uiStore';
import { useLogStore } from '@/store/logStore';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from './workspaceChanges';

it('round trips selected inputs, invalid unsent text and display choices independently', () => {
  const first = renderHook(() => {
    const selected = useWorkspaceState('selection', '');
    const draft = useWorkspaceState('draft', '.1');
    const log = useWorkspaceState('log', true);
    return { selected, draft, log };
  });
  act(() => { first.result.current.selected[1]('obs'); first.result.current.draft[1]('not-yet-valid'); first.result.current.log[1](false); });
  const saved = JSON.parse(JSON.stringify(workspaceSession()));
  first.unmount();
  restoreWorkspaceSession();
  restoreWorkspaceSession(saved);
  const second = renderHook(() => ({ selected: useWorkspaceState('selection', ''), draft: useWorkspaceState('draft', '.1'), log: useWorkspaceState('log', true) }));
  expect(second.result.current.selected[0]).toBe('obs');
  expect(second.result.current.draft[0]).toBe('not-yet-valid');
  expect(second.result.current.log[0]).toBe(false);
});
it('restores mounted forms, navigation and explicit layout preferences', () => {
  recordWorkspacePath('/quicklook/power-spectrum');
  useUIStore.setState({ logPanelOpen: true, rightToolbarCollapsed: true });
  const saved = workspaceSession();
  const mounted = renderHook(() => useWorkspaceState('draft', 'default'));
  let path: string | undefined;
  const stop = onWorkspaceRestored((value) => { path = value; });
  act(() => restoreWorkspaceSession({ ...saved, fields: { draft: 'restored' } }));
  expect(mounted.result.current[0]).toBe('restored');
  expect(path).toBe('/quicklook/power-spectrum');
  expect(useUIStore.getState().logPanelOpen).toBe(true);
  stop();
});
it('does not revive backend selections across an ordinary restart', () => {
  publishBackendEpoch(1, true);
  const appearance = renderHook(() => useWorkspaceState('$darkMode', true));
  act(() => appearance.result.current[1](false));
  const first = renderHook(() => useWorkspaceState('selection', ''));
  act(() => first.result.current[1]('old'));
  const pinned = {
    'QuickLook/AvgPowerSpectrum:datasetId': 'original',
    'QuickLook/DynamicalPowerSpectrum:datasetId': 'original',
    'QuickLook/Coherence:sourceIds': ['first', 'second'],
    [quickLookFields.DeadTimeCorrections.pdsEventList]: 'counter',
    [quickLookFields.DeadTimeCorrections.fadEventList1]: 'counter',
    [quickLookFields.DeadTimeCorrections.fadEventList2]: 'other',
  };
  act(() => setWorkspaceFields({ ...pinned, [quickLookFields.AvgPowerSpectrum.dt]: '0.125' }));
  const saved = workspaceSession();
  first.unmount();
  publishBackendEpoch(2, true);
  const second = renderHook(() => useWorkspaceState('selection', ''));
  expect(second.result.current[0]).toBe('');
  const afterRestart = workspaceSession().fields;
  for (const key of Object.keys(pinned)) expect(afterRestart[key]).toBeUndefined();
  expect(afterRestart[quickLookFields.AvgPowerSpectrum.dt]).toBe('0.125');
  act(() => restoreWorkspaceSession(saved));
  expect(workspaceSession().fields).toMatchObject(pinned);
  const retainedAppearance = renderHook(() => useWorkspaceState('$darkMode', true));
  expect(retainedAppearance.result.current[0]).toBe(false);
  appearance.unmount();
  retainedAppearance.unmount();
  second.unmount();
  publishBackendEpoch(null, true);
});
it('rejects unsupported versions and safely defaults incompatible field types', () => {
  expect(() => restoreWorkspaceSession({ version: 2, fields: {} } as never)).toThrow();
  restoreWorkspaceSession({ version: 1, fields: { draft: { invalid: true } } });
  const value = renderHook(() => useWorkspaceState('draft', 'default'));
  expect(value.result.current[0]).toBe('default');
});

it('keeps default initialization, navigation and restoration clean', () => {
  resetWorkspaceChanges();
  const value = renderHook(() => useWorkspaceState('draft', 'default'));
  expect(getWorkspaceChanges().dirty).toBe(false);
  recordWorkspacePath('/quicklook/light-curve');
  act(() => restoreWorkspaceSession({ version: 1, fields: { draft: 'restored' } }));
  expect(value.result.current[0]).toBe('restored');
  expect(getWorkspaceChanges().dirty).toBe(false);
  act(() => value.result.current[1]('restored'));
  expect(getWorkspaceChanges().dirty).toBe(false);
  setWorkspaceFields({ $submenuOpen: true });
  expect(workspaceSession().fields.$submenuOpen).toBe(true);
  setWorkspaceFields({ $activeSubmenu: 'QuickLook', $showSubmenu: true });
  expect(workspaceSession().fields).toMatchObject({ $activeSubmenu: 'QuickLook', $showSubmenu: true });
  expect(getWorkspaceChanges().dirty).toBe(false);
  setWorkspaceFields({ $activeSubmenu: null, $showSubmenu: false });
  expect(getWorkspaceChanges().dirty).toBe(false);
});

it('persists and restores the exact Simulator workflow tab without hiding drafts', () => {
  resetWorkspaceChanges();
  const state = renderHook(() => ({
    tab: useWorkspaceState('Simulator:activeTab', 0),
    nearby: useWorkspaceState('Simulator:activeTab:extra', 'initial'),
    draft: useWorkspaceState('Simulator/Observation:draft', {}),
    view: useWorkspaceState('chart:view', {}),
  }));
  act(() => state.result.current.tab[1](1));
  expect(getWorkspaceChanges().dirty).toBe(false);
  expect(workspaceSession().fields['Simulator:activeTab']).toBe(1);
  const saved = workspaceSession();
  act(() => state.result.current.tab[1](0));
  expect(getWorkspaceChanges().dirty).toBe(false);
  act(() => restoreWorkspaceSession(saved));
  expect(state.result.current.tab[0]).toBe(1);
  expect(getWorkspaceChanges().dirty).toBe(false);
  act(() => setWorkspaceFields({ 'Simulator:activeTab': 0 }));
  expect(state.result.current.tab[0]).toBe(0);
  expect(getWorkspaceChanges().dirty).toBe(false);
  act(() => state.result.current.nearby[1]('changed'));
  expect(getWorkspaceChanges().dirty).toBe(true);
  markWorkspaceSaved(captureWorkspaceRevision());
  act(() => state.result.current.draft[1]({ seed: '101' }));
  expect(getWorkspaceChanges().dirty).toBe(true);
  markWorkspaceSaved(captureWorkspaceRevision());
  // Zooming a plot is a view change: saved with the project, never unsaved work.
  act(() => state.result.current.view[1]({ xaxis: { range: [1, 2] } }));
  expect(getWorkspaceChanges().dirty).toBe(false);
  expect(workspaceSession().fields['chart:view']).toEqual({ xaxis: { range: [1, 2] } });
});

it('marks actual draft edits once and keeps saved view choices out of unsaved work', () => {
  resetWorkspaceChanges();
  const value = renderHook(() => ({
    draft: useWorkspaceState('draft', '.1'),
    appearance: useWorkspaceState('$darkMode', true),
    view: useWorkspaceState('chart:view', {}),
  }));
  act(() => value.result.current.draft[1]('not-yet-valid'));
  expect(getWorkspaceChanges().dirty).toBe(true);
  const revision = getWorkspaceChanges().revision;
  act(() => value.result.current.draft[1]('not-yet-valid'));
  expect(getWorkspaceChanges().revision).toBe(revision);
  markWorkspaceSaved(captureWorkspaceRevision());
  act(() => value.result.current.appearance[1](false));
  act(() => value.result.current.view[1]({ xaxis: { range: [1, 2] } }));
  // Theme and plot zoom are still saved with the project, but changing only
  // them does not ask the user to save before closing.
  expect(getWorkspaceChanges().dirty).toBe(false);
  expect(workspaceSession().fields).toMatchObject({
    $darkMode: false,
    'chart:view': { xaxis: { range: [1, 2] } },
  });
});

it('owns changed field values and batches prefilled inputs without dirtying transient plot state', () => {
  resetWorkspaceChanges();
  const initial = { source: ['a'] };
  setWorkspaceFields({ input: initial });
  initial.source[0] = 'external edit';
  expect(workspaceSession().fields.input).toEqual({ source: ['a'] });
  markWorkspaceSaved(captureWorkspaceRevision());
  const revision = getWorkspaceChanges().revision;
  setWorkspaceFields({ input: { source: ['a'] } });
  expect(getWorkspaceChanges().revision).toBe(revision);
  const transient = renderHook(() => useWorkspaceState('ephemeral:plot', {}));
  act(() => transient.result.current[1]({ xaxis: { range: [1, 2] } }));
  expect(getWorkspaceChanges().dirty).toBe(false);
  expect(workspaceSession().fields).not.toHaveProperty('ephemeral:plot');
});

it('saves and restores the panel layout without counting layout changes as unsaved work', () => {
  restoreWorkspaceSession({
    version: 1, fields: {}, preferences: { logPanelOpen: false, rightToolbarCollapsed: false },
  });
  resetWorkspaceChanges();
  const sidebar = renderHook(() => useWorkspaceState('$sidebarOpen', true));
  act(() => sidebar.result.current[1](false));
  expect(workspaceSession().fields.$sidebarOpen).toBe(false);
  useUIStore.getState().toggleLogPanel();
  useUIStore.getState().toggleRightToolbar();
  expect(getWorkspaceChanges().dirty).toBe(false);
  expect(workspaceSession().preferences).toEqual({ logPanelOpen: true, rightToolbarCollapsed: true });
  expect(useLogStore.getState().isOpen).toBe(true);
  restoreWorkspaceSession({
    version: 1, fields: {}, preferences: { logPanelOpen: false, rightToolbarCollapsed: false },
  });
  expect(useUIStore.getState().logPanelOpen).toBe(false);
  expect(useLogStore.getState().isOpen).toBe(false);
  expect(getWorkspaceChanges().dirty).toBe(false);
});

it('keeps stable QuickLook identifiers compatible with version 1 projects and unknown fields', () => {
  const legacy = {
    'QuickLook/CrossSpectrum/index.tsx:dt:3': '0.0030',
    'QuickLook/TimeLags/index.tsx:dt:3': 'unfinished',
    'QuickLook/TimeLags/index.tsx:chart:1:view': { xaxis: { range: [4, 8] } },
    'future-field': [1, 2, 3],
  };
  restoreWorkspaceSession({ version: 1, fields: legacy });
  const hook = renderHook(() => ({
    cross: useWorkspaceState(quickLookFields.CrossSpectrum.dt, ''),
    lag: useWorkspaceState(quickLookFields.TimeLags.dt, ''),
  }));
  expect(hook.result.current.cross[0]).toBe('0.0030');
  expect(hook.result.current.lag[0]).toBe('unfinished');
  act(() => hook.result.current.cross[1]('0.125'));
  expect(workspaceSession().fields).toEqual({ ...legacy, 'QuickLook/CrossSpectrum/index.tsx:dt:3': '0.125' });
  const keys = Object.values(quickLookFields).flatMap((page) => Object.values(page));
  expect(new Set(keys).size).toBe(keys.length);
  hook.unmount();
  restoreWorkspaceSession();
});

it('restores HEASARC query edits without reviving an obsolete request or its status', () => {
  const panel = 'DataIngestion/HeasarcBrowserPanel.tsx:';
  const query = {
    [panel + 'selectedMission:2']: 'NuSTAR',
    [panel + 'sourceName:3']: 'Crab',
    [panel + 'obsidInput:7']: '001234',
    [panel + 'dateSortOrder:14']: 'asc',
    other: 'keep',
  };
  const old = {
    ...query, [panel + 'isSearching:12']: true, [panel + 'searchMessage:13']: 'Found 12 observations',
  };
  restoreWorkspaceSession({ version: 1, fields: old });
  expect(workspaceSession().fields).toEqual(query);
  expect(old[panel + 'isSearching:12']).toBe(true);
  restoreWorkspaceSession();
});
