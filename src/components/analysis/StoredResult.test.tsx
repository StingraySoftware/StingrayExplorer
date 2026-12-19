import { describe, expect, it } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { workspaceSession } from '@/api/workspaceSession';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { fireEvent, render, screen } from '@testing-library/react';
import capture from '@/test/rxteListing.json';
import { STORED_RESULTS_QUERY_KEY, StoredResultNotice, storeAsError, storeAsParam } from './StoredResult';

describe('store-as helpers', () => {
  it('treat an empty name as "do not store" and validate others like the backend', () => {
    expect(storeAsError('')).toBeNull();
    expect(storeAsParam('')).toEqual({});
    expect(storeAsError('rms run 1')).toBeNull();
    expect(storeAsParam('rms run 1')).toEqual({ output_name: 'rms run 1' });
    expect(storeAsError(' padded')).toMatch(/whitespace/);
    expect(storeAsError('bad/name')).not.toBeNull();
  });
});

// tests.rxte_listing captures the real GET /api/results/stored entries
// from independent M82 sessions, including a native legacy bispectrum.
const { records } = capture;
const observed = records.current[0];
function display(which: keyof typeof records | null, options: { stale?: boolean; unnamed?: boolean } = {}) {
  const name = options.unnamed ? undefined : observed.name;
  const kind = which === 'legacy' ? records.legacy[0].kind : observed.kind;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, refetchOnMount: false } },
  });
  const key = [...STORED_RESULTS_QUERY_KEY, name ?? null, observed.result_id];
  if (which) client.setQueryData(key, records[which]);
  render(<QueryClientProvider client={client}>
    <MemoryRouter>
      <StoredResultNotice name={name} kind={kind} resultId={observed.result_id}
        stale={options.stale ?? false} backendAvailable />
    </MemoryRouter>
  </QueryClientProvider>);
  // The notice must not build the much larger export catalogue.
  expect(client.getQueryCache().getAll().map(query => query.queryKey)).toEqual([key]);
  return client.getQueryState(key);
}

describe('StoredResultNotice', () => {
  it('renders nothing and lists nothing for an unstored result', () => {
    const query = display(null, { unnamed: true });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(query?.fetchStatus).toBe('idle');
    expect(query?.dataUpdateCount).toBe(0);
  });

  it('uses the lightweight listing and exports the selected RXTE record', () => {
    display('current');
    expect(screen.getByText(`Stored as '${observed.name}'`, { exact: false })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: `Export result for ${observed.name} (analysis result)` }));
    expect(workspaceSession().fields).toMatchObject({
      'Utilities/IO/index.tsx:tab:6': 2,
      'Utilities/IO/index.tsx:objectKey:4':
        `analysis_result:${observed.name}:${observed.backend_session_id}:${observed.result_id}`,
    });
  });

  it.each(['recomputed', 'different', 'empty'] as const)(
    'blocks an export after the stored listing changes (%s)', which => {
      display(which);
      expect(screen.getByText(/was deleted or replaced/)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /Export result/ })).toBeNull();
    }
  );

  it('compares name and kind for the native bispectrum without a result ID', () => {
    display('legacy');
    expect(screen.getByText(`Stored as '${observed.name}'`, { exact: false })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Export result/ })).toBeNull();
  });

  it('reports an unverifiable result when the backend goes offline before the query', async () => {
    const before = captureBackendEpoch();
    publishBackendEpoch(before.generation, false);
    try {
      display(null);
      expect(await screen.findByText(/could not be verified/)).toBeInTheDocument();
    } finally {
      publishBackendEpoch(before.generation, before.isReady);
    }
  });

  it('does not query for a stale result', () => {
    const query = display(null, { stale: true });
    expect(query?.fetchStatus).toBe('idle');
    expect(query?.dataUpdateCount).toBe(0);
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
