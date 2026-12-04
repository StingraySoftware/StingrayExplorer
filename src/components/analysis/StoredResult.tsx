import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { Alert, TextField } from '@mui/material';
import { ioApi } from '@/api/ioApi';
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
  stale: boolean;
  backendAvailable: boolean;
}

/**
 * Says where the displayed result is stored and checks that the backend still
 * holds it, like the stored-spectrum checks on the spectrum pages.
 */
export const StoredResultNotice: React.FC<StoredResultNoticeProps> = ({
  name,
  kind,
  stale,
  backendAvailable,
}) => {
  const storedName = typeof name === 'string' && name !== '' ? name : null;
  const listing = useQuery({
    // Keyed by name, so a newly stored result is always looked up afresh.
    queryKey: [...STORED_RESULTS_QUERY_KEY, storedName],
    enabled: storedName !== null && backendAvailable && !stale,
    staleTime: 0,
    refetchInterval: 15_000,
    queryFn: async () => {
      const response = await ioApi.listExportableObjects();
      if (!response.success || !response.data) {
        throw new Error(response.error || response.message || 'Could not list stored results');
      }
      return response.data.objects;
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
  const present = listing.data.some((object) =>
    object.object_type === 'analysis_result' && object.name === storedName && object.kind === kind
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
    <Alert severity="success" sx={{ mb: 1 }}>
      Stored as &apos;{storedName}&apos;: available in General I/O and saved with the project.
    </Alert>
  );
};
