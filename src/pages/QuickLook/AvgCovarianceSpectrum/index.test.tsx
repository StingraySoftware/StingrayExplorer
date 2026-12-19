import { describe, expect, it } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import {
  acceptAnalysisResult, beginAnalysisRequest, failAnalysisRequest, savedAnalyses,
} from '@/api/projectResults';
import { captureBackendEpoch } from '@/api/backendEpoch';
import { workspaceSession } from '@/api/workspaceSession';
import { quickLookFields } from '@/api/quickLookFields';
import capture from '@/test/rxteAvgCovariance.json';
import AvgCovarianceSpectrumPage from './index';

// tests.test_rxte_averaged_covariance exercises the registered endpoints and
// verifies this capture with direct Stingray and independent RXTE histograms.
const label = 'Averaged Covariance Spectrum';
const compute = () => screen.getByRole('button', { name: /Compute/ });
const change = (field: string, value: number) => {
  fireEvent.change(screen.getByLabelText(field), { target: { value: String(value) } });
};

function openPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, capture.events);
  render(<QueryClientProvider client={client}>
    <MemoryRouter><AvgCovarianceSpectrumPage /></MemoryRouter>
  </QueryClientProvider>);
}

async function selectM82() {
  openPage();
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
  expect(workspaceSession().fields[quickLookFields.AvgCovarianceSpectrum.prefix + ':datasetId'])
    .toBe(capture.events[0].dataset_id);
  expect(compute()).toBeEnabled();
}

function show(name: 'default' | 'reference' | 'undefined' | 'single') {
  const { request, data } = capture[name];
  const resultInputs = { operation: 'averaged_covariance_spectrum', ...request };
  act(() => {
    expect(acceptAnalysisResult(beginAnalysisRequest(label), {
      // An unnamed calculation belongs to this renderer session. An
      // identity-less legacy snapshot is correctly read-only instead.
      result: data, resultInputs, warnings: data.warnings, stale: false,
      resultIdentity: {
        resultId: crypto.randomUUID(), backendGeneration: captureBackendEpoch().generation,
        backendSessionId: null, completedAt: new Date().toISOString(),
      },
    })).toBe(true);
  });
  // The result panel compares the submitted request with every parsed form
  // field, including the dataset identity, reference limits and normalization.
  expect(screen.getByRole('region', { name: 'Result identity' })).toBeInTheDocument();
  expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
  expect(screen.getByText('segment ' + request.segment_size + ' s')).toBeInTheDocument();
  expect(screen.getByText('≈ ' + data.n_segments_hint + ' segments')).toBeInTheDocument();
}

async function checkChart(name: 'default' | 'reference') {
  const panel = screen.getByRole('region', { name: 'Covariance by energy in counts per second' });
  const expected = capture[name].data;
  await waitFor(() => {
    const plot = panel.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(plot?.layout).toMatchObject({
      yaxis: { title: { text: 'Covariance (absolute)' } },
      xaxis: { title: { text: 'Energy (keV)' } },
    });
    expect(plot?.data[0]).toMatchObject({
      x: expected.energy, y: expected.spectrum, error_y: { array: expected.spectrum_error, visible: true },
    });
    expect(panel.querySelectorAll('.scatterlayer .point')).toHaveLength(4);
  }, { timeout: 3000 });
}

describe('Averaged covariance with RXTE M82', () => {
  it('disables Compute without an observation', () => {
    openPage();
    expect(compute()).toBeDisabled();
  });

  it('requires both reference limits when either is entered', async () => {
    await selectM82();
    change('Ref band min (keV)', 2);
    expect(compute()).toBeDisabled();
    change('Ref band max (keV)', 6);
    expect(compute()).toBeEnabled();
  });

  it('matches the default request and plots only the four measured bands', async () => {
    await selectM82();
    show('default');
    expect(screen.getByText(/Low count rate in the 0.5-2.4 subject band/)).toBeInTheDocument();
    expect(screen.getByText('96 of 99.00435471534729 s covered')).toBeInTheDocument();
    await checkChart('default');
  });

  it('matches the submitted 2–6 keV reference band and recalculated uncertainties', async () => {
    await selectM82();
    change('Ref band min (keV)', 2);
    change('Ref band max (keV)', 6);
    show('reference');
    expect(screen.getByText('ref band: 2–6 keV')).toBeInTheDocument();
    await checkChart('reference');
  });

  it('retains the original normalization and measurements after a failed fractional run', async () => {
    await selectM82();
    show('default');
    await checkChart('default');
    await userEvent.click(screen.getByLabelText('Normalization'));
    await userEvent.click(screen.getByRole('option', { name: capture.failed.request.norm }));
    expect(screen.getByText('Inputs have changed since this result.')).toBeInTheDocument();
    expect(screen.getByText('norm: abs')).toBeInTheDocument();
    change('Segment size (s)', capture.failed.request.segment_size);
    expect(compute()).toBeEnabled();
    act(() => {
      expect(failAnalysisRequest(beginAnalysisRequest(label), capture.failed.message)).toBe(true);
    });
    expect(screen.getByText(capture.failed.message)).toBeInTheDocument();
    expect(screen.getByText(/The latest request failed. Showing the previous successful result/)).toBeInTheDocument();
    expect(screen.getByText('norm: abs')).toBeInTheDocument();
    expect(savedAnalyses()[label].resultInputs).toMatchObject(capture.default.request);
    await checkChart('default');
  });

  it.each(['undefined', 'single'] as const)('shows the %s 6–7 Hz noise warning without a blank plot', async name => {
    await selectM82();
    change('f min (Hz)', 6);
    change('f max (Hz)', 7);
    if (name === 'single') change('Segment size (s)', 64);
    show(name);
    expect(screen.getByText(/the covariance spectrum could not be computed for any energy band/)).toBeInTheDocument();
    expect(screen.getByText(/No finite covariance values/)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: /Covariance by energy/ })).not.toBeInTheDocument();
    expect(document.querySelector('.js-plotly-plot')).toBeNull();
  });
});
