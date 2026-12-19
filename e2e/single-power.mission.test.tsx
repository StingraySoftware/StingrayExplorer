import { afterAll, beforeAll, expect, it } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { lightcurveApi } from '@/api/lightcurveApi';
import { savedAnalyses } from '@/api/projectResults';
import { setWorkspaceFields } from '@/api/workspaceSession';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import { lightcurveToSpectra } from '@/utils/sendTo';
import PowerSpectrumPage from '@/pages/QuickLook/PowerSpectrum';
import AvgPowerSpectrumPage from '@/pages/QuickLook/AvgPowerSpectrum';
import capture from '@/test/rxteLightcurve.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend();
const label = 'Power Spectrum';
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

const button = (name: string) => screen.getByRole('button', { name });

function open(Page = PowerSpectrumPage) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const view = render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><Page /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
  return { client, view };
}

async function makeCurve() {
  const source = (await dataApi.listEventLists()).data?.find(e => e.name === 'm82');
  if (!source?.dataset_id) throw new Error('Missing RXTE observation');
  const curve = await lightcurveApi.createFromEventList({
    ...capture.default.request, expected_dataset_id: source.dataset_id,
  });
  expect(curve.data?.counts).toEqual(capture.default.data.counts);
  if (!curve.data?.result_id) throw new Error(curve.message);
  return curve.data.result_id;
}

it.each([
  ['single', PowerSpectrumPage, 0, true],
  ['averaged', AvgPowerSpectrumPage, 1, true],
  ['legacy name-only', PowerSpectrumPage, 0, false],
] as const)('checks the RXTE light curve identity before computing the %s spectrum', async (_, Page, index, pinned) => {
  const id = await makeCurve();
  let current = id;
  try {
    const { client } = open(Page);
    await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
    act(() => setWorkspaceFields(lightcurveToSpectra('m82_lc', pinned ? id : undefined)[index].fields));
    const picker = await screen.findByRole('combobox', { name: 'Light curve' });
    await waitFor(() => expect(picker).toHaveTextContent('m82_lc'));
    expect(screen.queryByLabelText('Time bin dt (s)')).toBeNull();
    expect(button('Compute')).toBeEnabled();
    expect((await lightcurveApi.deleteLightcurve('m82_lc', id)).success).toBe(true);
    current = await makeCurve();
    expect(current).not.toBe(id);
    await act(async () => { await client.invalidateQueries({ queryKey: ['lightcurves'] }); });
    expect(await screen.findByText(/original light curve is unavailable/)).toBeVisible();
    expect(picker).not.toHaveTextContent('m82_lc');
    expect(button('Compute')).toBeDisabled();
    if (index === 0) {
      expect(button('Compute GTI periodogram')).toBeDisabled();
      await userEvent.click(button('Multitaper spectrum'));
      expect(await screen.findByRole('button', { name: 'Compute multitaper spectrum' })).toBeDisabled();
    }
    await userEvent.click(picker);
    await userEvent.click(await screen.findByRole('option', { name: /m82_lc/ }));
    expect(button('Compute')).toBeEnabled();
    if (index === 0) {
      expect(button('Compute GTI periodogram')).toBeEnabled();
      expect(button('Compute multitaper spectrum')).toBeEnabled();
      await userEvent.click(button('Compute'));
      expect(await screen.findByText('norm: leahy')).toBeVisible();
      const saved = savedAnalyses()[label];
      expect(saved.resultInputs).toEqual({
        operation: 'power_spectrum', lightcurve_name: 'm82_lc', expected_lightcurve_id: current,
        norm: 'leahy', output_name: undefined,
      });
      expect(saved.result).toMatchObject({
        dt: 1, n_freq: 49, inputs: [expect.objectContaining({ result_id: current, n_bins: 99 })],
      });
    }
  } finally {
    expect((await lightcurveApi.deleteLightcurve('m82_lc', current)).success).toBe(true);
  }
});
