import { expect, it } from 'vitest';
import { screen, render, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ThemeProvider } from '@mui/material/styles';
import { createDarkTheme, createLightTheme } from '@/appTheme';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import capture from '@/test/rxteEventView.json';
import EventListPage from './index';

it.each([
  ['dark', createDarkTheme], ['light', createLightTheme],
] as const)('preserves RXTE arrivals, GTI boundaries and unit casing in %s mode', async (_, theme) => {
  const client = new QueryClient({ defaultOptions: { queries: {
    retry: false, staleTime: Infinity, gcTime: Infinity,
  } } });
  const { events, info } = capture;
  client.setQueryData(EVENT_LISTS_QUERY_KEY, events);
  client.setQueryData(['eventListInfo', info.name, info.dataset_id, null], info);
  render(<QueryClientProvider client={client}>
    <ThemeProvider theme={theme()}>
      <MemoryRouter><EventListPage /></MemoryRouter>
    </ThemeProvider>
  </QueryClientProvider>);
  await userEvent.click(screen.getByText(info.name));
  expect(await screen.findByText('Good Time Intervals')).toBeVisible();
  expect(screen.getByText('Photon span (s)')).toBeVisible();
  for (const name of ['Start (s)', 'Stop (s)', 'Dur. (s)', 'Rate (cts/s)']) {
    const header = screen.getByRole('columnheader', { name });
    expect(getComputedStyle(header).textTransform).toBe('none');
  }
  const rows = screen.getAllByRole('row').slice(1);
  expect(rows).toHaveLength(2);
  info.per_gti_rates.forEach(({ start, stop, duration, rate }, i) => {
    const cells = within(rows[i]).getAllByRole('cell').map(cell => cell.textContent);
    expect(cells).toEqual([String(i + 1), String(start), String(stop), String(duration),
      rate.toLocaleString(undefined, { maximumFractionDigits: 3 })]);
  });
  for (const value of [info.duration, info.total_gti_time, info.mjdref]) {
    expect(screen.getByText(String(value))).toBeVisible();
  }
  expect(screen.getByText(info.time_range.join(' – '))).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'Delete inspection' }));
  const dialog = await screen.findByRole('dialog');
  await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
  expect(screen.getByText('Good Time Intervals')).toBeVisible();
});
