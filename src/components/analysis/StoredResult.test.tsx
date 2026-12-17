import { beforeEach, describe, expect, it, vi } from 'vitest';
import { workspaceSession } from '@/api/workspaceSession';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test/testUtils';

const listStoredResults = vi.fn();
vi.mock('@/api/resultsApi', () => ({
  resultsApi: { listStoredResults: (...a: unknown[]) => listStoredResults(...a) },
}));
// The notice must not rebuild the General I/O export catalogue to check one name.
const listExportableObjects = vi.fn();
vi.mock('@/api/ioApi', () => ({
  ioApi: { listExportableObjects: (...a: unknown[]) => listExportableObjects(...a) },
}));

import { StoredResultNotice, storeAsError, storeAsParam } from './StoredResult';

function listing(records: Array<{ name: string; kind: string; result_id?: string | null }>) {
  return {
    success: true,
    data: records.map((record) => ({
      result_id: null,
      backend_session_id: 'session',
      created_at: '2026-12-04T00:00:00+00:00',
      ...record,
    })),
    message: '',
    error: null,
  };
}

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

describe('StoredResultNotice', () => {
  beforeEach(() => {
    listStoredResults.mockReset();
    listExportableObjects.mockReset();
  });

  it('renders nothing and lists nothing for an unstored result', () => {
    renderWithProviders(
      <StoredResultNotice name={undefined} kind="rms_energy_spectrum" stale={false} backendAvailable />
    );
    expect(screen.queryByRole('alert')).toBeNull();
    expect(listStoredResults).not.toHaveBeenCalled();
  });

  it('confirms the same record the backend still stores, using the light listing', async () => {
    listStoredResults.mockResolvedValue(
      listing([{ name: 'kept', kind: 'rms_energy_spectrum', result_id: 'id-1' }])
    );
    renderWithProviders(
      <StoredResultNotice
        name="kept" kind="rms_energy_spectrum" resultId="id-1" stale={false} backendAvailable
      />
    );
    expect(await screen.findByText(/Stored as 'kept'/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Export result' }));
    expect(workspaceSession().fields).toMatchObject({
      'Utilities/IO/index.tsx:tab:6': 2,
      'Utilities/IO/index.tsx:objectKey:4': 'analysis_result:kept:session:id-1',
    });
    expect(listExportableObjects).not.toHaveBeenCalled();
  });

  it('warns when another record of the same kind now holds the name', async () => {
    listStoredResults.mockResolvedValue(
      listing([{ name: 'kept', kind: 'rms_energy_spectrum', result_id: 'id-2' }])
    );
    renderWithProviders(
      <StoredResultNotice
        name="kept" kind="rms_energy_spectrum" resultId="id-1" stale={false} backendAvailable
      />
    );
    expect(await screen.findByText(/was deleted or replaced/)).toBeInTheDocument();
  });

  it('compares name and kind only for a record stored without an identity', async () => {
    listStoredResults.mockResolvedValue(listing([{ name: 'kept', kind: 'rms_energy_spectrum' }]));
    renderWithProviders(
      <StoredResultNotice
        name="kept" kind="rms_energy_spectrum" resultId="id-1" stale={false} backendAvailable
      />
    );
    expect(await screen.findByText(/Stored as 'kept'/)).toBeInTheDocument();
  });

  it('warns when the stored result is gone or holds another kind', async () => {
    listStoredResults.mockResolvedValue(listing([{ name: 'kept', kind: 'lag_energy_spectrum' }]));
    renderWithProviders(
      <StoredResultNotice name="kept" kind="rms_energy_spectrum" stale={false} backendAvailable />
    );
    expect(await screen.findByText(/was deleted or replaced/)).toBeInTheDocument();
  });

  it('says when the stored result cannot be verified', async () => {
    listStoredResults.mockResolvedValue({ success: false, data: null, message: 'down', error: 'down' });
    renderWithProviders(
      <StoredResultNotice name="kept" kind="fad_correction" stale={false} backendAvailable />
    );
    expect(await screen.findByText(/could not be verified/)).toBeInTheDocument();
  });

  it('does not query for a stale result', async () => {
    renderWithProviders(
      <StoredResultNotice name="kept" kind="fad_correction" stale backendAvailable />
    );
    await waitFor(() => expect(listStoredResults).not.toHaveBeenCalled());
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
