import { describe, expect, it } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import capture from '@/test/rxteRms.json';
import RmsEnergySpectrumPage from './index';

// tests.test_rxte_rms_views checks the measured data. Live submissions,
// stored identities and name conflicts run in e2e/energy-forms.mission.test.tsx.
const label = 'RMS Energy Spectrum';

function openPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, capture.events);
  return render(<QueryClientProvider client={client}>
    <MemoryRouter><RmsEnergySpectrumPage /></MemoryRouter>
  </QueryClientProvider>);
}

async function selectObservation() {
  const page = openPage();
  expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
  expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
  return page;
}

describe('RXTE M82 rms spectrum', () => {
  it('requires an observation and rejects leading whitespace in a stored name', async () => {
    await selectObservation();
    const field = screen.getByLabelText('Store as (optional)');
    await userEvent.type(field, ' bad');
    expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
    await userEvent.clear(field);
    await userEvent.type(field, capture.stored.request.output_name);
    expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
  });

  it.each(['default', 'absolute'] as const)('shows the %s amplitudes and their original units', async (key) => {
    const page = await selectObservation();
    const { request, data } = capture[key];
    const absolute = key === 'absolute';
    if (absolute) {
      await userEvent.click(screen.getByLabelText('Normalization'));
      await userEvent.click(screen.getByRole('option', { name: 'Absolute' }));
    }
    page.unmount();
    restoreAnalyses({ [label]: {
      result: data, resultInputs: { operation: 'rms_energy_spectrum', ...request },
      warnings: data.warnings, resultIdentity: null, stale: true,
    } });
    openPage();
    const original = savedAnalyses()[label];
    expect(screen.getByRole('region', { name: 'Result identity' })).toBeInTheDocument();
    expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
    expect(screen.getByText('norm: ' + request.norm)).toBeInTheDocument();
    expect(screen.getByText(/Low count rate/)).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText('Normalization'));
    await userEvent.click(screen.getByRole('option', { name: absolute ? 'Fractional' : 'Absolute' }));
    expect(screen.getByText(/Inputs have changed/)).toBeInTheDocument();
    expect(savedAnalyses()[label]).toEqual(original);
    await waitFor(() => {
      const plot = document.querySelector<HTMLElement & { layout: unknown; data: unknown[] }>('.js-plotly-plot');
      expect(plot?.layout).toMatchObject({
        xaxis: { title: { text: 'Energy (keV)' } },
        yaxis: { title: { text: absolute ? 'Absolute rms (counts/s)' : 'Fractional rms' } },
      });
      expect(plot?.data[0]).toMatchObject({
        x: data.energy, y: data.spectrum, error_y: { array: data.spectrum_error, visible: true },
      });
      expect(plot?.querySelectorAll('.scatterlayer .point')).toHaveLength(4);
    }, { timeout: 3000 });
    expect(screen.getByText(/below the Poisson noise level/)).toBeInTheDocument();
  });
});
