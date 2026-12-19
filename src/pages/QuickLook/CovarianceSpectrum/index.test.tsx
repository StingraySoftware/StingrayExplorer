import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreAnalyses } from '@/api/projectResults';
import { workspaceSession } from '@/api/workspaceSession';
import { quickLookFields } from '@/api/quickLookFields';
import capture from '@/test/rxteCovariance.json';
import AveragedPage from '../AvgCovarianceSpectrum';
import CovarianceSpectrumPage from './index';

// tests.test_rxte_covariance_views posts these requests to the actual desktop
// routes and compares the results with Stingray on the same RXTE GTI.
function openPage(average = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, capture.events);
  return render(<QueryClientProvider client={client}>
    <MemoryRouter>{average ? <AveragedPage /> : <CovarianceSpectrumPage />}</MemoryRouter>
  </QueryClientProvider>);
}

const compute = () => screen.getByRole('button', { name: /Compute/ });
const change = (field: string, value: string) => {
  fireEvent.change(screen.getByLabelText(field), { target: { value } });
};

async function selectM82(average = false) {
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
  const form = average ? quickLookFields.AvgCovarianceSpectrum : quickLookFields.CovarianceSpectrum;
  expect(workspaceSession().fields[form.prefix + ':datasetId'])
    .toBe(capture.events[0].dataset_id);
}

function reopen(name: 'default' | 'reference' | 'undefined' | 'average') {
  const average = name === 'average';
  const { request, data } = capture[name];
  if (average) expect(request).toHaveProperty('segment_size', 8);
  else expect(request).not.toHaveProperty('segment_size');
  restoreAnalyses({
    [average ? 'Averaged Covariance Spectrum' : 'Covariance Spectrum']: {
      result: data, resultInputs: { operation: average ? 'averaged_covariance_spectrum' : 'covariance_spectrum', ...request },
      resultIdentity: null, warnings: data.warnings, stale: true,
    },
  });
  const page = openPage(average);
  // AnalysisResultIdentity compares the parsed form to every submitted field,
  // including the selected dataset ID and the optional reference band.
  expect(screen.getByRole('region', { name: 'Result identity' })).toBeInTheDocument();
  expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
  return page;
}

async function verifyPlot(data: Pick<typeof capture.default.data, 'energy' | 'spectrum' | 'spectrum_error'>) {
  const panel = screen.getByRole('region', { name: 'Covariance by energy in counts per second' });
  expect(screen.getByText('counts/s')).toBeInTheDocument();
  await waitFor(() => {
    const plot = panel.querySelector<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
    expect(plot?.data[0]).toMatchObject({
      x: data.energy, y: data.spectrum, error_y: { array: data.spectrum_error, visible: true },
    });
    expect(panel.querySelectorAll('.scatterlayer .point')).toHaveLength(data.energy.length);
  }, { timeout: 3000 });
}

describe('Covariance Spectrum with RXTE M82', () => {
  it('requires an observation and both reference limits when either is entered', async () => {
    openPage();
    expect(compute()).toBeDisabled();
    await selectM82();
    expect(compute()).toBeEnabled();
    change('Ref band min (keV)', '2');
    expect(compute()).toBeDisabled();
    change('Ref band max (keV)', '6');
    expect(compute()).toBeEnabled();
  });

  it.each(['default', 'reference'] as const)('matches the %s request and marks edits', async name => {
    const form = openPage();
    await selectM82();
    if (name === 'reference') {
      change('Ref band min (keV)', '2');
      change('Ref band max (keV)', '6');
    }
    expect(compute()).toBeEnabled();
    form.unmount();
    const page = reopen(name);
    expect(screen.getByText('99 of 99.00435471534729 s covered')).toBeInTheDocument();
    expect(screen.queryByText(/full GTI/)).not.toBeInTheDocument();
    expect(screen.getByText('1 segment · 99 s')).toBeInTheDocument();
    await verifyPlot(capture[name].data);
    change('Time bin dt (s)', '0.125');
    expect(screen.getByText(/Inputs have changed/)).toBeInTheDocument();
    page.unmount();
  });

  it('reports the covered duration across the twelve eligible segments', async () => {
    const form = openPage(true);
    await selectM82(true);
    change('Time bin (s)', '0.0625');
    change('Energy max (keV)', '80');
    change('Number of energy bands', '3');
    expect(compute()).toBeEnabled();
    form.unmount();
    reopen('average');
    expect(screen.getByText('96 of 99.00435471534729 s covered')).toBeInTheDocument();
    expect(screen.getByText('≈ 12 segments')).toBeInTheDocument();
    await verifyPlot(capture.average.data);
  });

  it('shows the measured all-null result as an advisory', async () => {
    const form = openPage();
    await selectM82();
    change('Time bin dt (s)', '0.0625');
    change('f min (Hz)', '2');
    change('f max (Hz)', '4');
    expect(compute()).toBeEnabled();
    form.unmount();
    reopen('undefined');
    expect(screen.getByText(/the covariance spectrum could not be computed for any energy band/)).toBeInTheDocument();
    expect(screen.getByText(/No finite covariance values/)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: /Covariance by energy/ })).not.toBeInTheDocument();
  });
});
