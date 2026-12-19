import { archiveSearchFields as fields } from '@/api/workbenchFields';
import { setWorkspaceFields, useWorkspaceState } from '@/api/workspaceSession';
import { partialInput, useNumericDraft } from './partialWindow';

/** Shared by target-name and sky-coordinate searches. ObsID uses neither. */
export function useArchiveRegion() {
  const radius = useNumericDraft(fields.searchRadius, 0.5);
  const maxResults = useNumericDraft(fields.maxResults, 100);
  const [minExposure, setMinExposure] = useWorkspaceState(fields.minExposure, '');
  const [startDate, setStartDate] = useWorkspaceState(fields.startDate, '');
  const [endDate, setEndDate] = useWorkspaceState(fields.endDate, '');
  const exposure = Number(minExposure);
  const error =
    radius === '' || radius <= 0 || radius > 10
      ? 'Enter a search radius greater than zero and at most 10 degrees.'
      : maxResults === '' || !Number.isInteger(maxResults) || maxResults < 1 || maxResults > 1000
        ? 'Max Results must be a whole number from 1 to 1,000.'
        : !Number.isFinite(exposure) || exposure < 0 || exposure > 1e9
          ? 'Enter a minimum exposure from 0 to 1,000,000,000 seconds or clear the filter.'
          : startDate && endDate && startDate > endDate
            ? 'The start date must be on or before the end date.'
            : null;

  return {
    radius, maxResults, error,
    setRadius: (value: string) => setWorkspaceFields({ [fields.searchRadius]: partialInput(value) }),
    setMaxResults: (value: string) => setWorkspaceFields({ [fields.maxResults]: partialInput(value) }),
    minExposure, setMinExposure, startDate, setStartDate, endDate, setEndDate,
    params: error || radius === '' || maxResults === '' ? null : {
      radius, max_results: maxResults,
      ...(exposure > 0 && { min_exposure: exposure }),
      ...(startDate && { start_date: startDate }),
      ...(endDate && { end_date: endDate }),
    },
  };
}
