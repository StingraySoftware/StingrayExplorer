import { setExportView } from '@/api/workspaceSession';

interface ExportSelection {
  object_type: string;
  name: string;
  backend_session_id?: string | null;
  result_id?: string | null;
}

export function exportActionName({ name, object_type }: Pick<ExportSelection, 'name' | 'object_type'>): string {
  const type = object_type === 'lightcurve' ? 'light curve' : object_type.replaceAll('_', ' ');
  return `Export result for ${name} (${type})`;
}

export function getObjectKey(object: ExportSelection): string {
  if (object.object_type === 'event_list' && object.result_id) {
    // The project preserves dataset IDs. A reopened backend has a new session.
    return 'event_list_id:' + JSON.stringify([object.name, object.result_id]);
  }
  if (object.result_id) {
    return `${object.object_type}:${object.name}:${object.backend_session_id ?? ''}:${object.result_id}`;
  }
  return `${object.object_type}:${object.name}`;
}

/** Upgrade only name-only event choices from older projects, never a stale ID. */
export function upgradeEventKey(key: string, objects: ExportSelection[]): string {
  if (!key.startsWith('event_list:')) return key;
  const name = key.slice('event_list:'.length);
  const match = objects.find(item => item.object_type === 'event_list' && item.name === name);
  return match?.result_id ? getObjectKey(match) : key;
}

/** Select the exact catalogue entry. The destination still needs a fresh grant. */
export function selectForExport(object: ExportSelection): void {
  setExportView({ tab: 2, object: getObjectKey(object) });
}
