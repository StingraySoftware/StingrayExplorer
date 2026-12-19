import { expect } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreAnalyses } from '@/api/projectResults';

export function openEnergyForm(page: React.ReactNode, events: unknown[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, events);
  return render(<QueryClientProvider client={client}>
    <MemoryRouter>{page}</MemoryRouter>
  </QueryClientProvider>);
}

export async function selectM82() {
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
}

export async function reopenEnergyForm(
  page: React.ReactNode, label: string, operation: string, events: unknown[],
  capture: { data: { warnings: string[] }; request: Record<string, unknown> },
  changes: Record<string, number>,
) {
  const previous = openEnergyForm(page, events);
  await selectM82();
  for (const [field, value] of Object.entries(changes)) {
    fireEvent.change(screen.getByLabelText(field), { target: { value: String(value) } });
  }
  expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
  previous.unmount();
  const { data, request } = capture;
  restoreAnalyses({ [label]: {
    result: data, resultInputs: { operation, ...request },
    warnings: data.warnings, resultIdentity: null, stale: true,
  } });
  openEnergyForm(page, events);
  expect(screen.getByRole('region', { name: 'Result identity' })).toBeInTheDocument();
  expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
}

export async function checkEnergyPlot(
  index: number, title: string, energy: number[], values: Array<number | null>,
  errors: Array<number | null>, linear = false,
) {
  await waitFor(() => {
    const plot = document.querySelectorAll<HTMLElement & {
      layout: unknown; data: unknown[];
    }>('.js-plotly-plot')[index];
    expect(plot?.layout).toMatchObject({
      xaxis: { title: { text: 'Energy (keV)' } },
      yaxis: { title: { text: title }, ...(linear ? { type: 'linear' } : {}) },
    });
    expect(plot?.data[0]).toMatchObject({
      x: energy, y: values, error_y: { array: errors, visible: true },
    });
    expect(plot?.querySelectorAll('.scatterlayer .point')).toHaveLength(
      values.filter(value => value !== null).length,
    );
  }, { timeout: 3000 });
}
