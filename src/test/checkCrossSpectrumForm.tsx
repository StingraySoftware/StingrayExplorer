import type { ComponentType } from 'react';
import { expect } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';

export function checkCrossSpectrumForm(
  Page: ComponentType,
  page: 'CrossSpectrum' | 'AvgCrossSpectrum',
  field: string,
  value: string
) {
  const client = new QueryClient();
  client.setQueryData(EVENT_LISTS_QUERY_KEY, [
    { name: 'soft', dataset_id: 'a', time_range: [0, 100], n_events: 300 },
    { name: 'hard', dataset_id: 'b', time_range: [0, 100], n_events: 400 },
  ]);
  restoreWorkspaceSession({ version: 1, fields: {
    [`QuickLook/${page}/index.tsx:eventList1:1`]: 'soft',
    [`QuickLook/${page}/index.tsx:eventList2:2`]: 'hard',
    [`QuickLook/${page}/index.tsx:dt:3`]: '0.25',
  } });
  const mount = () => render(
    <QueryClientProvider client={client}><MemoryRouter><Page /></MemoryRouter></QueryClientProvider>
  );
  const first = mount();
  const compute = screen.getByRole('button', { name: 'Compute' });
  expect(compute).toBeEnabled();
  expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.25');
  fireEvent.change(screen.getByLabelText(field), { target: { value: '-1' } });
  expect(compute).toBeDisabled();
  fireEvent.change(screen.getByLabelText(field), { target: { value } });
  expect(compute).toBeEnabled();
  fireEvent.change(screen.getByLabelText('Store as (optional)'), { target: { value: 'draft' } });
  const saved = workspaceSession();
  first.unmount();
  restoreWorkspaceSession();
  restoreWorkspaceSession(saved);
  const reopened = mount();
  expect(screen.getByLabelText(field)).toHaveValue(value);
  expect(screen.getByLabelText('Store as (optional)')).toHaveValue('draft');
  expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
  reopened.unmount();
  // A new project records both IDs. A replacement under an old name must
  // invalidate only the corresponding selection when the page remounts.
  const sourceKey = `QuickLook/${page}:sourceIds`;
  restoreWorkspaceSession({ ...saved, fields: { ...saved.fields, [sourceKey]: ['a', 'former-b'] } });
  const changed = mount();
  expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  expect(workspaceSession().fields[sourceKey]).toEqual(['a', '']);
  expect(screen.getByLabelText('Store as (optional)')).toHaveValue('draft');
  changed.unmount();
  client.clear();
  restoreWorkspaceSession();
}
