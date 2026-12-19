import { expect } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreAnalyses } from '@/api/projectResults';
import capture from './rxteCorrelations.json';

// The event catalogue, form schemas and saved results all come from the
// registered M82 routes. See tests.test_rxte_correlation_views.
export function openCorrelation(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, capture.events);
  for (const kind of ['auto_correlation', 'cross_correlation'] as const) {
    client.setQueryData(['form-schema', kind], capture[kind]);
  }
  return render(<QueryClientProvider client={client}>
    <MemoryRouter>{page}</MemoryRouter>
  </QueryClientProvider>);
}

export async function chooseVariance() {
  await userEvent.click(screen.getByLabelText('Normalization'));
  await userEvent.click(screen.getByRole('option', { name: 'variance' }));
}

export async function reopenCorrelation(page: React.ReactNode, key: 'auto' | 'normalized' | 'cross' | 'undefined') {
  const { request, data } = capture[key];
  const previous = openCorrelation(page);
  const auto = 'event_list_name' in request;
  const inputs = auto ? [['Event list', request.event_list_name]]
    : [['Event list 1', request.event_list_1_name], ['Event list 2', request.event_list_2_name]];
  for (const [label, name] of inputs) {
    await userEvent.click(screen.getByLabelText(label));
    await userEvent.click(await screen.findByText(new RegExp(`^${name} `)));
  }
  fireEvent.change(screen.getByLabelText('Time bin dt (s)'), { target: { value: String(request.dt) } });
  if (request.norm === 'variance') await chooseVariance();
  expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
  previous.unmount();
  const operation = auto ? 'auto_correlation' : 'cross_correlation';
  restoreAnalyses({ [auto ? 'Auto Correlation' : 'Cross Correlation']: {
    result: data, resultInputs: { operation, ...request },
    warnings: data.warnings, resultIdentity: null, stale: true,
  } });
  openCorrelation(page);
  expect(screen.getByRole('region', { name: 'Result identity' })).toBeVisible();
  expect(screen.queryByText(/Inputs have changed/)).toBeNull();
}

export async function verifyCurve(key: 'auto' | 'normalized' | 'cross') {
  const { data } = capture[key];
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & { layout: unknown; data: unknown[] }>('.js-plotly-plot');
    expect(plot?.layout).toMatchObject({
      xaxis: { title: { text: 'Time lag (s)' } },
      yaxis: { title: { text: key === 'normalized' ? 'Correlation (normalized)' : 'Correlation (counts²)' } },
      shapes: [{ x0: data.time_shift, x1: data.time_shift }],
    });
    expect(plot?.data[0]).toMatchObject({ x: data.time_lags, y: data.corr });
    expect(plot?.querySelector('.scatterlayer .js-line')).toBeTruthy();
  }, { timeout: 4000 });
}
