import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import capture from '@/test/rxteVariance.json';
import ExcessVarianceSpectrumPage from './index';

// tests.test_rxte_variance_views verifies these requests and response arrays
// against the real endpoints, Stingray and independently binned PCA events.
const label = 'Excess Variance Spectrum';

function openPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, capture.events);
  return render(<QueryClientProvider client={client}>
    <MemoryRouter><ExcessVarianceSpectrumPage /></MemoryRouter>
  </QueryClientProvider>);
}

async function reopen(key: 'default' | 'coarse' | 'signed') {
  const form = openPage();
  const { request, data } = capture[key];
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
  if (key === 'coarse') {
    fireEvent.change(screen.getByLabelText('Time bin dt (s)'), { target: { value: '1' } });
  }
  if (key === 'signed') {
    await userEvent.click(screen.getByLabelText('Normalization'));
    await userEvent.click(screen.getByRole('option', { name: 'none' }));
  }
  expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
  form.unmount();
  restoreAnalyses({ [label]: {
    result: data, resultInputs: { operation: 'excess_variance_spectrum', ...request },
    warnings: data.warnings, resultIdentity: null, stale: true,
  } });
  openPage();
  expect(screen.getByRole('region', { name: 'Result identity' })).toBeInTheDocument();
  expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
  expect(screen.getByText('normalization: ' + request.normalization)).toBeInTheDocument();
  expect(screen.getByText('n bands: 5')).toBeInTheDocument();
}

async function verifyChart(key: 'coarse' | 'signed') {
  const data = capture[key].data;
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & { layout: unknown; data: unknown[] }>('.js-plotly-plot');
    expect(plot?.layout).toMatchObject({
      yaxis: { title: { text: key === 'coarse' ? 'F_var' : 'Excess variance (counts²)' } },
    });
    expect(plot?.data[0]).toMatchObject({
      x: data.energy, y: data.spectrum, error_y: { array: data.spectrum_error, visible: true },
    });
    expect(plot?.querySelectorAll('.scatterlayer .point')).toHaveLength(key === 'coarse' ? 2 : 5);
  }, { timeout: 3000 });
}

describe('Excess variance of RXTE M82', () => {
  it('requires an event list', () => {
    openPage();
    expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  });

  it('retains the five measured signed variances with missing uncertainties', async () => {
    await reopen('signed');
    await verifyChart('signed');
    expect(screen.getByText(/uncertainty is undefined in 5 of 5 bands/)).toBeInTheDocument();
  });

  it('keeps the original fractional result and units when the controls change', async () => {
    await reopen('coarse');
    const before = savedAnalyses()[label];
    await verifyChart('coarse');
    await userEvent.click(screen.getByLabelText('Normalization'));
    await userEvent.click(screen.getByRole('option', { name: 'none' }));
    expect(screen.getByText('Inputs have changed since this result.')).toBeInTheDocument();
    expect(screen.getByText('normalization: fvar')).toBeInTheDocument();
    expect(savedAnalyses()[label]).toEqual(before);
    await verifyChart('coarse');
  });

  it('explains why all five default bands are undefined without showing a blank plot', async () => {
    await reopen('default');
    expect(screen.getByText(/could not be computed for any energy band/)).toBeInTheDocument();
    expect(screen.getByText(/No finite fractional rms values/)).toBeInTheDocument();
    expect(screen.queryByText(/safe default/)).not.toBeInTheDocument();
    expect(document.querySelector('.js-plotly-plot')).toBeNull();
  });
});
