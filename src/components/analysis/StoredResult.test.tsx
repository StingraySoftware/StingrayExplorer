import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test/testUtils';

const listExportableObjects = vi.fn();
vi.mock('@/api/ioApi', () => ({
  ioApi: { listExportableObjects: (...a: unknown[]) => listExportableObjects(...a) },
}));

import { StoredResultNotice, storeAsError, storeAsParam } from './StoredResult';

function listing(objects: Array<{ name: string; kind: string; object_type?: string }>) {
  return {
    success: true,
    data: {
      objects: objects.map((object) => ({
        object_type: 'analysis_result',
        row_count: 5,
        exportable: true,
        formats: ['json'],
        reason: null,
        ...object,
      })),
    },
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
  beforeEach(() => listExportableObjects.mockReset());

  it('renders nothing and lists nothing for an unstored result', () => {
    renderWithProviders(
      <StoredResultNotice name={undefined} kind="rms_energy_spectrum" stale={false} backendAvailable />
    );
    expect(screen.queryByRole('alert')).toBeNull();
    expect(listExportableObjects).not.toHaveBeenCalled();
  });

  it('confirms a result the backend still stores under that name and kind', async () => {
    listExportableObjects.mockResolvedValue(listing([{ name: 'kept', kind: 'rms_energy_spectrum' }]));
    renderWithProviders(
      <StoredResultNotice name="kept" kind="rms_energy_spectrum" stale={false} backendAvailable />
    );
    expect(await screen.findByText(/Stored as 'kept'/)).toBeInTheDocument();
  });

  it('warns when the stored result is gone or holds another kind', async () => {
    listExportableObjects.mockResolvedValue(listing([{ name: 'kept', kind: 'lag_energy_spectrum' }]));
    renderWithProviders(
      <StoredResultNotice name="kept" kind="rms_energy_spectrum" stale={false} backendAvailable />
    );
    expect(await screen.findByText(/was deleted or replaced/)).toBeInTheDocument();
  });

  it('says when the stored result cannot be verified', async () => {
    listExportableObjects.mockResolvedValue({ success: false, data: null, message: 'down', error: 'down' });
    renderWithProviders(
      <StoredResultNotice name="kept" kind="fad_correction" stale={false} backendAvailable />
    );
    expect(await screen.findByText(/could not be verified/)).toBeInTheDocument();
  });

  it('does not query for a stale result', async () => {
    renderWithProviders(
      <StoredResultNotice name="kept" kind="fad_correction" stale backendAvailable />
    );
    await waitFor(() => expect(listExportableObjects).not.toHaveBeenCalled());
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
