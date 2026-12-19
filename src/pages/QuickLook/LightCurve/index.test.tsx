import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { expect, it } from 'vitest';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import capture from '@/test/rxteLightcurve.json';
import { selectM82 } from '@/test/rxteEnergyForms';
import LightCurvePage from './index';

// Actual generation, duplicate refusal, saved plots, deletion and same-port
// process restart run against the service in e2e/lightcurve.mission.test.tsx.
function open() {
  const client = new QueryClient({ defaultOptions: { queries: {
    retry: false, staleTime: Infinity, gcTime: Infinity,
  } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, capture.events);
  client.setQueryData(['lightcurves'], capture.curves);
  render(<QueryClientProvider client={client}>
    <MemoryRouter><LightCurvePage /></MemoryRouter>
  </QueryClientProvider>);
}

it('requires a selected observation, valid bin width and an unambiguous output label', async () => {
  open();
  const generate = screen.getByRole('button', { name: 'Generate' });
  expect(generate).toBeDisabled();
  await selectM82();
  expect(generate).toBeEnabled();
  const bin = screen.getByLabelText('Time bin dt (s)');
  fireEvent.change(bin, { target: { value: '' } });
  expect(generate).toBeDisabled();
  fireEvent.change(bin, { target: { value: String(capture.rounded.request.dt) } });
  expect(generate).toBeEnabled();
  const name = screen.getByLabelText('Store as');
  for (const value of [' ', ' m82_lc', 'm82_round ']) {
    fireEvent.change(name, { target: { value } });
    expect(generate).toBeDisabled();
    expect(name).toHaveValue(value);
  }
  fireEvent.change(name, { target: { value: 'm82/01 + PCA' } });
  expect(generate).toBeEnabled();
  fireEvent.change(screen.getByLabelText('Event weight column (optional)'), { target: { value: 'ANODEID' } });
  expect(generate).toBeDisabled();
  fireEvent.change(name, { target: { value: 'm82_anode' } });
  expect(generate).toBeEnabled();
});

it('offers the measured full and adjusted curves for inspection', async () => {
  open();
  await userEvent.click(screen.getByRole('combobox', { name: 'Light curve' }));
  for (const { name, n_bins } of capture.curves) {
    expect(screen.getByRole('option', { name: `${name} (${n_bins} bins)` })).toBeVisible();
  }
});
