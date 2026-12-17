import { setExportView } from '@/api/workspaceSession';

interface ExportSelection {
  object_type: string;
  name: string;
  backend_session_id?: string | null;
  result_id?: string | null;
}

export function getObjectKey(object: ExportSelection): string {
  if (object.result_id) {
    return `${object.object_type}:${object.name}:${object.backend_session_id ?? ''}:${object.result_id}`;
  }
  return `${object.object_type}:${object.name}`;
}

/** Select the exact catalogue entry. The destination still needs a fresh grant. */
export function selectForExport(object: ExportSelection): void {
  setExportView({ tab: 2, object: getObjectKey(object) });
}
