import { expect } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreAnalyses } from '@/api/projectResults';
import capture from './rxteTiming.json';
import older from './rxteTiming22.json';

// Real source IDs, numerical arrays and warnings from tests.test_rxte_timing_views.
type TimingRecord = (typeof capture)['raw' | 'intrinsic' | 'compact' | 'lags' | 'single'] | typeof older.raw;

export async function reopenTiming(page: React.ReactNode, record: TimingRecord, originalFields = false) {
  const { request, data } = record;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, record === older.raw ? older.events : capture.events);
  const open = () => render(<QueryClientProvider client={client}>
    <MemoryRouter>{page}</MemoryRouter>
  </QueryClientProvider>);
  const previous = open();
  for (const [label, name] of [['Event list 1', 'soft'], ['Event list 2', 'hard']]) {
    await userEvent.click(screen.getByLabelText(label));
    await userEvent.click(await screen.findByText(new RegExp(`^${name} `)));
  }
  const change = (label: string, value: string | number) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value: String(value) } });
  change('Time bin dt (s)', request.dt);
  if ('segment_size' in request) change('Segment size (s)', request.segment_size);
  if ('output_name' in request) change('Store as (optional)', request.output_name);
  if ('spectrum_type' in request) {
    await userEvent.click(screen.getByLabelText('Cross spectrum'));
    await userEvent.click(await screen.findByText('Single (non-averaged)'));
    expect(screen.getByLabelText('Segment size (s)')).toBeDisabled();
    change('f min (Hz)', request.freq_range[0]);
    change('f max (Hz)', request.freq_range[1]);
  }
  expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
  previous.unmount();
  const coherence = 'coherence' in data;
  // Project only fields available to the original reader, without changing
  // any measured value. This is a schema check, not an archived installation.
  const result = originalFields ? Object.fromEntries(Object.entries(data).filter(
    ([key]) => !key.startsWith(coherence ? 'intrinsic_' : 'phase_lags'),
  )) : data;
  restoreAnalyses({ [coherence ? 'Coherence' : 'Time Lags']: {
    result, resultInputs: { operation: coherence ? 'coherence' : 'time_lags', ...request },
    warnings: data.warnings, resultIdentity: null, stale: true,
  } });
  open();
  expect(screen.queryByText(/Inputs have changed/)).toBeNull();
}

export async function timingPlot(title: string) {
  return waitFor(() => {
    const plot = document.querySelector<HTMLElement & {
      layout: { yaxis: { range: [number, number] } };
      data: { error_y?: { array: (number | null)[] } }[];
    }>('.js-plotly-plot');
    if (!plot) throw Error('Waiting for Plotly');
    expect(plot.layout).toMatchObject({
      xaxis: { title: { text: 'Frequency (Hz)' } }, yaxis: { title: { text: title } },
    });
    expect(plot.querySelector('.scatterlayer .point')).toBeTruthy();
    return plot;
  }, { timeout: 4000 });
}
