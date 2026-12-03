import { useCallback, useSyncExternalStore } from 'react';
import { readWorkspaceField, setWorkspaceFields, subscribeWorkspaceFields } from './workspaceSession';
import { PSD_ASSESSMENT_WORKSPACE_KEY } from './assessmentSession';

export const PSD_ASSESSMENT_DRAFT_KEY = `${PSD_ASSESSMENT_WORKSPACE_KEY}:draft`;
const DEFAULT_DRAFT = {
  nullFit: '', alternativeFit: '', posterior: '', outputName: 'psd_assessment',
  simulations: '256', seed: '20261115', maxIterations: '500', starts: '3',
} as const;
type DraftField = keyof typeof DEFAULT_DRAFT;

function draftRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}
const snapshot = () => readWorkspaceField(PSD_ASSESSMENT_DRAFT_KEY);

/** Preserve malformed saved values until an explicit edit repairs that field. */
export function useAssessmentDraft() {
  const saved = useSyncExternalStore(subscribeWorkspaceFields, snapshot, snapshot);
  const record: Record<string, unknown> = saved === undefined ? DEFAULT_DRAFT : draftRecord(saved) ? saved : {};
  const malformed = saved !== undefined && (!draftRecord(saved) ||
    Object.keys(DEFAULT_DRAFT).some((field) => typeof record[field] !== 'string'));
  const text = (field: DraftField): string => typeof record[field] === 'string' ? record[field] as string : '';
  const update = useCallback((field: DraftField, value: string) => {
    const previous = snapshot();
    const next = draftRecord(previous) ? previous : DEFAULT_DRAFT;
    setWorkspaceFields({ [PSD_ASSESSMENT_DRAFT_KEY]: { ...next, [field]: value } });
  }, []);
  const isCurrent = useCallback(() => Object.is(snapshot(), saved), [saved]);
  return { text, update, malformed, isCurrent };
}
