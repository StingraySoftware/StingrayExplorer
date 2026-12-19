import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router';
import { exportActionName, selectForExport } from '@/utils/exportSelection';
import { Alert, Button, TextField } from '@mui/material';
import { resultsApi } from '@/api/resultsApi';
import { nameError } from '@/utils/derivedName';

export const STORED_RESULTS_QUERY_KEY = ['stored-analysis-results'] as const;

/** Validation for an optional output name: empty means "do not store". */
export function storeAsError(value: string): string | null {
  return value === '' ? null : nameError(value);
}

/** The request field for an optional output name, or nothing when empty. */
export function storeAsParam(value: string): { output_name?: string } {
  return value === '' ? {} : { output_name: value };
}

interface StoreAsFieldProps {
  value: string;
  onChange: (value: string) => void;
}

/** "Store as" control shared by the analyses that store JSON-like results. */
export const StoreAsField: React.FC<StoreAsFieldProps> = ({ value, onChange }) => {
  const error = storeAsError(value);
  return (
    <TextField
      label="Store as (optional)"
      size="small"
      value={value}
      onChange={(event) => onChange(event.target.value)}
      error={error !== null}
      helperText={error ?? 'Keeps the result for General I/O export and saved projects'}
    />
  );
};

interface StoredResultNoticeProps {
  /** The output name the displayed result was computed with, if any. */
  name: unknown;
  /** Registered result kind (GET /api/results/kinds) the backend stores. */
  kind: string;
  /**
   * Identity of the displayed result (the stored record's result_id for a
   * stored result), compared with the stored record like the spectrum pages
   * compare result_id.
   */
  resultId?: string | null;
  stale: boolean;
  backendAvailable: boolean;
}

/**
 * Says where the displayed result is stored and checks that the backend still
 * holds that same record, like the stored-spectrum checks on the spectrum
 * pages. It uses the light GET /api/results/stored listing, not the General
 * I/O export catalogue.
 */
export const StoredResultNotice: React.FC<StoredResultNoticeProps> = ({
  name,
  kind,
  resultId,
  stale,
  backendAvailable,
}) => {
  const navigate = useNavigate();
  const storedName = typeof name === 'string' && name !== '' ? name : null;
  const listing = useQuery({
    // Keyed by name, so a newly stored result is always looked up afresh.
    queryKey: [...STORED_RESULTS_QUERY_KEY, storedName, resultId],
    enabled: storedName !== null && backendAvailable && !stale,
    staleTime: 0,
    refetchInterval: 15_000,
    queryFn: async () => {
      const response = await resultsApi.listStoredResults();
      if (!response.success || !response.data) {
        throw new Error(response.error || response.message || 'Could not list stored results');
      }
      return response.data;
    },
  });
  if (storedName === null || stale) return null;
  if (listing.isError) {
    return (
      <Alert severity="warning" sx={{ mb: 1 }}>
        The stored result &apos;{storedName}&apos; could not be verified.
      </Alert>
    );
  }
  if (!listing.isSuccess) return null;
  // A record stored before identities were written has no result_id, so only
  // its name and kind can be compared.
  const present = listing.data.find((record) =>
    record.name === storedName && record.kind === kind &&
    (record.result_id === null || resultId == null || record.result_id === resultId)
  );
  if (!present) {
    if (listing.isFetching) return null;
    return (
      <Alert severity="warning" sx={{ mb: 1 }}>
        The stored result &apos;{storedName}&apos; was deleted or replaced. This plot is a read-only snapshot.
      </Alert>
    );
  }
  return (
    <Alert
      severity="success"
      sx={{ mb: 1 }}
      action={backendAvailable && present.result_id && present.result_id === resultId ? (
        <Button size="small" color="inherit"
          aria-label={exportActionName({ name: storedName, object_type: 'analysis_result' })}
          onClick={() => {
            selectForExport({ ...present, object_type: 'analysis_result' });
            navigate('/utilities/io');
          }}>
          Export result
        </Button>
      ) : undefined}
    >
      Stored as &apos;{storedName}&apos;: available in General I/O and saved with the project.
    </Alert>
  );
};
