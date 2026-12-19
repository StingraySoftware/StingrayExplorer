import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import capture from '@/test/rxteBispectrum.json';
import BispectrumPage from './index';

// Direct computation and preservation after a gap refusal are exercised in
// e2e/energy-forms.mission.test.tsx using the same RXTE PCA observation.
const open = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, capture.events);
  render(<QueryClientProvider client={client}>
    <MemoryRouter><BispectrumPage /></MemoryRouter>
  </QueryClientProvider>);
};

describe('RXTE PCA M82 bispectrum', () => {
  it.each([
    ['Max lag (bins)', '4.4'],
    ['Max lag (bins)', '500.1'],
    ['Store as (optional)', '../bad'],
    ['Store as (optional)', '  M82  '],
  ])('does not silently alter %s input %s', async (label, input) => {
    open();
    await userEvent.click(screen.getByLabelText('Event list'));
    await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
    const button = screen.getByRole('button', { name: 'Compute' });
    expect(button).toBeEnabled();
    const field = screen.getByLabelText(label);
    fireEvent.change(field, { target: { value: input } });
    expect(button).toBeDisabled();
    expect(field).toBeInvalid();
    fireEvent.change(field, { target: { value: label.startsWith('Max') ? '4' : 'M82 17' } });
    expect(button).toBeEnabled();
  });

  it('restores both warnings, measured width and both maps without recalculating', async () => {
    const { request, data } = capture;
    restoreAnalyses({ Bispectrum: {
      result: data, resultInputs: { operation: 'bispectrum', ...request },
      resultIdentity: null, warnings: data.warnings, stale: true,
    } });
    open();
    const previous = savedAnalyses().Bispectrum;
    expect(screen.getByText(`dt = ${data.dt} s`)).toBeVisible();
    for (const warning of data.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
    async function check(z: number[][]) {
      await waitFor(() => {
        const plot = document.querySelector<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
        expect(plot?.data[0]).toMatchObject({ type: 'heatmap', x: data.freq, y: data.freq, z });
      }, { timeout: 3500 });
    }
    await check(data.bispec_mag.map(row => row.map(Math.log10)));
    await userEvent.click(screen.getByRole('tab', { name: 'Phase' }));
    await check(data.bispec_phase);
    expect(savedAnalyses().Bispectrum).toEqual(previous);
  });
});
