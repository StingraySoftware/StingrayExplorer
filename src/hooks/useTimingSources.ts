import { useWorkspaceState } from '@/api/workspaceSession';
import { useEventLists } from './useEventLists';

/** Keep both cross-spectrum source IDs when the observer edits just one input. */
export function useTimingSources(page: 'TimeLags' | 'Coherence', twoBand: boolean) {
  const [sourceIds, setSourceIds] = useWorkspaceState<string[]>(`QuickLook/${page}:sourceIds`, []);
  const { data } = useEventLists();
  const select = (index: 0 | 1, name: string) => {
    // Preserve legacy name-only forms. Never refresh the *other* identity
    // from today's catalogue, even if its original name has been reused.
    if (sourceIds.length !== 2) return;
    const id = name ? data?.find(item => item.name === name)?.dataset_id : undefined;
    setSourceIds(previous => previous.map((value, i) => i === index ? id ?? '' : value));
  };
  // Two-band mode hides the second selector. Retain its identity for the
  // return to two lists, but use the first dataset for both photon bands.
  const second = twoBand ? sourceIds[0] : sourceIds[1];
  const ids: [string, string] | undefined = sourceIds.length === 2 && sourceIds[0] && second
    ? [sourceIds[0], second] : undefined;
  return {
    select, sourceIds,
    canSubmit: sourceIds.length === 0 || ids !== undefined,
    request: ids ? { expected_dataset_ids: ids } : {},
  };
}
