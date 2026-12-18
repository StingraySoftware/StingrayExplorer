import { useCallback } from 'react';
import { useWorkspaceState } from '@/api/workspaceSession';

/** Bind a manual choice to its catalogue row, keeping older name-only forms usable. */
export function useEventListInput(form: { eventList: string; prefix: string }) {
  const [eventList, setEventList] = useWorkspaceState(form.eventList, '');
  const [datasetId, setDatasetId] = useWorkspaceState(form.prefix + ':datasetId', '');
  const onChange = useCallback((name: string) => {
    if (!name) setDatasetId('');
    setEventList(name);
  }, [setDatasetId, setEventList]);
  return {
    eventList,
    selector: { value: eventList, onChange, expectedDatasetId: datasetId, onDatasetIdChange: setDatasetId },
    identity: datasetId ? { expected_dataset_id: datasetId } : {},
  };
}
