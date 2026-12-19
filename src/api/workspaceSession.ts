import { archiveSearchFields, ioFields } from './workbenchFields';
import { useUIStore } from '@/store/uiStore';
import { createContext, useContext, Dispatch, SetStateAction, useCallback, useState, useSyncExternalStore } from 'react';
import { captureBackendEpoch } from './backendEpoch';
import { markWorkspaceChanged } from './workspaceChanges';

export const ioViewKeys = {
  tab: ioFields.tab,
  object: ioFields.objectKey,
  format: ioFields.format,
} as const;

export interface WorkspaceSession {
  version: 1;
  fields: Record<string, unknown>;
  preferences?: { logPanelOpen: boolean; rightToolbarCollapsed: boolean };
  path?: string;
}
let fields: Record<string, unknown> = {};
let epoch = captureBackendEpoch().version;
let path = '/';
// Transient identity only. Two opens of the same archive have distinct native selections.
let restoreVersion = 0;
export function workspaceRestoreVersion(): number { return restoreVersion; }
const restoreListeners = new Set<(path?: string) => void>();
export function recordWorkspacePath(value: string): void { path = value; }
export function onWorkspaceRestored(listener: (path?: string) => void): () => void { restoreListeners.add(listener); return () => { restoreListeners.delete(listener); }; }
const listeners = new Set<() => void>();
/** Observe stored values without initializing, coercing or repairing them. */
export function readWorkspaceField(key: string): unknown {
  current();
  return fields[key];
}
export function subscribeWorkspaceFields(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
function current() {
  const next = captureBackendEpoch().version;
  if (epoch !== next) {
    // Drafts and presentation choices survive a restart; dataset names cannot
    // carry authority into a replacement backend which may reuse those names.
    fields = Object.fromEntries(Object.entries(fields).filter(([key]) =>
      !/(^selection$|:(eventList[12]?|eventListName|sourceEventList|pdsEventList|fadEventList[12]|datasetId|sourceIds|selected|existingSelection|objectKey)(:|$))/.test(key)
    ));
    epoch = next;
  }
}
function notify() { for (const listener of listeners) listener(); }
function tracksWorkspaceEdit(key: string): boolean {
  // Persist navigation and view choices without treating page browsing, the
  // theme or a plot's zoom (PlotlyChart's `${workspaceKey}:view`) as an
  // unsaved edit. They are saved with the project but never prompt a save.
  // The panel layout is saved from the UI store in workspaceSession() and
  // likewise never marks the workspace changed.
  return !key.startsWith('ephemeral:') && key !== '$sidebarOpen' && key !== '$submenuOpen' && key !== '$activeSubmenu' &&
    key !== '$showSubmenu' && key !== 'Simulator:activeTab' && key !== ioViewKeys.tab &&
    key !== '$darkMode' && !key.endsWith(':view');
}
function sameFieldValue(first: unknown, second: unknown): boolean {
  if (Object.is(first, second)) return true;
  if (first === null || second === null || typeof first !== 'object' || typeof second !== 'object') return false;
  try { return JSON.stringify(first) === JSON.stringify(second); }
  catch { return false; }
}
export function workspaceSession(): WorkspaceSession {
  current();
  const { logPanelOpen, rightToolbarCollapsed } = useUIStore.getState();
  return { version: 1, fields: structuredClone(Object.fromEntries(Object.entries(fields).filter(([key]) => !key.startsWith('ephemeral:')))), preferences: { logPanelOpen, rightToolbarCollapsed }, path };
}
/** Prefill other pages' inputs, e.g. before "Send to" navigates to them. */
export function setWorkspaceFields(values: Record<string, unknown>): void {
  writeWorkspaceFields(values, true);
}

/** Catalogue defaults and navigation are presentation changes. The export
 * form's explicit user edits continue through the tracked state setters. */
export function setExportView(view: { object?: string; format?: string; tab?: number }): void {
  writeWorkspaceFields({
    ...(view.object !== undefined && { [ioViewKeys.object]: view.object }),
    ...(view.format !== undefined && { [ioViewKeys.format]: view.format }),
    ...(view.tab !== undefined && { [ioViewKeys.tab]: view.tab }),
  }, false);
}

function writeWorkspaceFields(values: Record<string, unknown>, trackEdit: boolean): void {
  current();
  let changed = false;
  let persistentChange = false;
  for (const [key, value] of Object.entries(values)) {
    if (key in fields && sameFieldValue(fields[key], value)) continue;
    fields[key] = structuredClone(value);
    changed = true;
    if (tracksWorkspaceEdit(key)) persistentChange = true;
  }
  if (trackEdit && persistentChange) markWorkspaceChanged('Analysis inputs');
  if (changed) notify();
}
export function restoreWorkspaceSession(value?: WorkspaceSession): void {
  if (value && (value.version !== 1 || !value.fields || typeof value.fields !== 'object' || Array.isArray(value.fields))) throw new Error('Unsupported workspace session');
  fields = structuredClone(value?.fields ?? {});
  restoreVersion += 1;
  // Older projects saved an in-flight HEASARC flag and result count without
  // the request or rows. Restore the query, never a permanently busy button.
  delete fields[archiveSearchFields.isSearching];
  delete fields[archiveSearchFields.searchMessage];
  epoch = captureBackendEpoch().version;
  if (value?.preferences) useUIStore.setState(value.preferences);
  if (value?.path) path = value.path;
  notify();
  for (const listener of restoreListeners) listener(value?.path);
}
/** Isolate plot zoom and display preferences when browsing an older result. */
export const WorkspaceViewScope = createContext('');
export function useWorkspaceState<T>(
  fieldKey: string,
  initial: T | (() => T),
  { presentation = false, persistDefault = !presentation }: { presentation?: boolean; persistDefault?: boolean } = {},
): [T, Dispatch<SetStateAction<T>>] {
  const key = useContext(WorkspaceViewScope) + fieldKey;
  const resolveDefault = (): { key: string; value: T } => ({ key, value: typeof initial === 'function' ? (initial as () => T)() : initial });
  const [storedDefaults, setStoredDefaults] = useState(resolveDefault);
  // Resolve a changed key's default once, during render, as React's derived-state pattern.
  let defaults = storedDefaults;
  if (storedDefaults.key !== key) { defaults = resolveDefault(); setStoredDefaults(defaults); }
  const defaultValue = defaults.value;
  const fallback = useCallback(() => defaultValue, [defaultValue]);
  const subscribe = useCallback((listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; }, []);
  const read = useCallback((): T => {
    current();
    const defaultValue = fallback();
    if (!(key in fields) || (defaultValue === null && fields[key] !== null && typeof fields[key] !== 'string') || (defaultValue !== null && typeof fields[key] !== typeof defaultValue) || Array.isArray(fields[key]) !== Array.isArray(defaultValue) || (defaultValue !== null && fields[key] === null)) {
      // Opt-in lazy fields keep the recorded workspace intact during reads
      // and use the default until an explicit edit.
      if (!persistDefault) return defaultValue;
      fields[key] = defaultValue;
    }
    return fields[key] as T;
  }, [key, fallback, persistDefault]);
  const value = useSyncExternalStore(subscribe, read, read);
  const setValue = useCallback<Dispatch<SetStateAction<T>>>((next) => {
    current();
    const previous = !persistDefault ? read() : key in fields ? fields[key] as T : fallback();
    const value = typeof next === 'function' ? (next as (value: T) => T)(previous) : next;
    if (sameFieldValue(previous, value)) return;
    fields[key] = structuredClone(value);
    if (!presentation && tracksWorkspaceEdit(key)) markWorkspaceChanged('Workspace edit');
    notify();
  }, [key, fallback, presentation, persistDefault, read]);
  return [value, setValue];
}
