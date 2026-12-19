import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { dataApi } from '@/api/dataApi';
import { missionIoApi } from '@/api/missionIoApi';
import MissionIOPage from '@/pages/Utilities/MissionIO';
import capture from '@/test/rxteMissionIO.json';
import nicer from '@/test/nicerMissionIO.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend({ missionIO: true });
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><MissionIOPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

async function select(label: string, option: RegExp) {
  const control = await screen.findByLabelText(label);
  await waitFor(() => expect(control).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(control);
  await userEvent.click(await screen.findByRole('option', { name: option }));
}

async function tab(name: string) {
  await userEvent.click(screen.getByRole('tab', { name }));
}

function change(label: string | RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function checkPlot(pi: number[], energy: number[]) {
  await waitFor(() => {
    const graph = document.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(graph?.data[0]).toMatchObject({ x: pi, y: energy });
    expect(graph?.layout).toMatchObject({
      xaxis: { title: { text: 'PI channel' } },
      yaxis: { title: { text: 'Approximate energy (keV)' } },
    });
  }, { timeout: 10_000 });
}

it('identifies measured RXTE photons, incomplete metadata, and the installed mission mapping', async () => {
  mount();
  expect(screen.getByText('Mission-Specific I/O')).toBeVisible();
  expect(screen.queryByText(/under construction/i)).toBeNull();
  expect(screen.getAllByRole('tab')).toHaveLength(4);
  expect(screen.getByRole('button', { name: 'Identify mission' })).toBeDisabled();
  await select('EventList to identify', /^m82 \(3,518 events\)/);
  await userEvent.click(screen.getByRole('button', { name: 'Identify mission' }));
  expect(await screen.findByText('Identification result')).toBeVisible();
  expect(screen.getByRole('table', { name: 'Runtime FITS mapping' })).toBeVisible();
  expect(screen.getByText('XTE_SE')).toBeVisible();
  expect(screen.getByText('PHA')).toBeVisible();
  expect(screen.getByText(/MJDREFI=49353/)).toBeVisible();
  expect(screen.getByText(/mission_io.identify_source/)).toBeVisible();
  expect(screen.getAllByText('EventList attribute').length).toBeGreaterThan(0);

  await select('EventList to identify', /^header-m82/);
  const held = await backend.holdNext('mission-identify');
  try {
    await userEvent.click(screen.getByRole('button', { name: 'Identify mission' }));
    await held.wait();
    expect(screen.getByRole('button', { name: 'Identifying…' })).toBeDisabled();
  } finally {
    held.release();
  }
  expect(await screen.findByText('Identification result')).toBeVisible();
  expect(screen.getAllByText('FITS header').length).toBeGreaterThan(0);
  expect(screen.getByText(/Source: EventList.header.*(?:TELESCOP|MISSION)/i)).toBeVisible();
  await backend.changeMissionWorkspace('replace-mission-header');
  await userEvent.click(screen.getByRole('button', { name: 'Identify mission' }));
  expect((await screen.findAllByText(/replaced/i)).length).toBeGreaterThan(0);
  expect(screen.getByText('XTE_SE')).toBeVisible();

  await select('EventList to identify', /^unknown-m82/);
  await userEvent.click(screen.getByRole('button', { name: 'Identify mission' }));
  expect(await screen.findByText(/No runtime FITS mapping is available/)).toBeVisible();
  expect(screen.getAllByText('Not identified')).toHaveLength(3);

  await tab('Mission database');
  const live = (await missionIoApi.getCapabilities()).data;
  expect(live?.mission_count).toBeGreaterThan(0);
  expect(await screen.findByText(`${live?.mission_count} unique mission mappings`)).toBeVisible();
  const table = within(screen.getByRole('table', { name: 'Runtime mission capability table' }));
  const xte = table.getByRole('rowheader', { name: /^xte$/i }).closest('tr');
  if (!xte) throw new Error('Missing XTE runtime capability row');
  expect(within(xte).getByText('conditional')).toBeVisible();
  expect(within(xte).getByText('Supported')).toBeVisible();
  const swift = table.getByRole('rowheader', { name: /^swift$/i }).closest('tr');
  if (!swift) throw new Error('Missing Swift runtime capability row');
  expect(within(swift).getByText('unsupported')).toBeVisible();
  expect(within(swift).getByText('Not available')).toBeVisible();
  await select('Mission', /^xte$/i);
  change('Instrument (optional)', 'PCA');
  await userEvent.click(screen.getByRole('button', { name: /inspect mission mapping/i }));
  expect(await screen.findByText('XTE_SA')).toBeVisible();
  change('Mode (optional)', 'GoodXenon_2s');
  expect(screen.getByText(/Mapping inputs changed/)).toBeVisible();
  expect(screen.queryByText('XTE_SA')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: /inspect mission mapping/i }));
  expect(await screen.findByText('XTE_SE')).toBeVisible();
  expect(screen.getByText(/Rough conversion: conditional/)).toBeVisible();
  expect(screen.getByText(/mission_io.get_mission_info/)).toBeVisible();
  change('Mode (optional)', 'NOT_A_MODE');
  await userEvent.click(screen.getByRole('button', { name: /inspect mission mapping/i }));
  expect((await screen.findAllByText(/not defined for XTE\/PCA/i)).length).toBeGreaterThan(0);
  expect(screen.queryByText('XTE_SE')).toBeNull();
  change('Mode (optional)', 'GoodXenon_2s');
  expect(screen.getByText('XTE_SE')).toBeVisible();
  expect(screen.queryByText(/not defined for XTE\/PCA/i)).toBeNull();
});

it('converts real PCA channels, preserves the preview, and validates a detached save', async () => {
  mount();
  await tab('Approximate conversion');
  const run = screen.getByRole('button', { name: 'Run approximate conversion' });
  expect(run).toBeDisabled();
  expect(screen.getByText(/mission override is required for pasted PI channels/i)).toBeVisible();
  change('PI values', '4, 6.5, 5');
  expect(screen.getByText(/must be a non-negative integer channel/)).toBeVisible();
  expect(run).toBeDisabled();
  change('PI values', '4, 256, 5');
  change(/Mission override \(required\)/, 'XTE');
  expect(run).toBeDisabled();
  expect(screen.getByText(/requires instrument override PCA/)).toBeVisible();
  expect(screen.getAllByText(/requires an observation epoch/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/requires detector IDs/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/channel range 0-255/).length).toBeGreaterThan(0);
  change('Instrument override (if missing)', 'HEXTE');
  expect(screen.getByText(/supports only the PCA instrument/)).toBeVisible();
  change('Instrument override (if missing)', 'PCA');
  change(/Observation epoch/, '0b10');
  expect(screen.getAllByText(/Epoch MJD must be a positive finite number/).length).toBeGreaterThan(0);
  change(/Observation epoch/, '50081');
  expect(screen.getAllByText(/50081 < epoch MJD ≤ 55931/).length).toBeGreaterThan(0);
  change(/Observation epoch/, String(capture.epoch));
  change(/Detector IDs/, '0, 1');
  expect(screen.getAllByText(/one detector ID to broadcast or 3 IDs/).length).toBeGreaterThan(0);
  change(/Detector IDs/, String(capture.detector));
  change('PI values', capture.pi.slice(0, 3).join(', '));
  change(/Observation epoch/, '55931');
  expect(run).toBeEnabled();
  change(/Observation epoch/, String(capture.epoch));
  expect(run).toBeEnabled();
  await userEvent.click(run);
  expect(await screen.findByText('3 channels converted')).toBeVisible();
  expect(screen.getByText('APPROXIMATE rough PI-to-energy conversion')).toBeVisible();
  expect(screen.getByText(/not a substitute for RMF calibration/i)).toBeVisible();
  expect(screen.getByRole('table', { name: 'Approximate converted values' })).toBeVisible();
  await checkPlot(capture.pi.slice(0, 3), capture.energy.slice(0, 3));

  // The actual loaded EventList supplies both mission and detector data.
  change(/Mission override \(required\)/, '');
  change('Instrument override (if missing)', '');
  change(/Observation epoch/, '');
  change(/Detector IDs/, '');
  await userEvent.click(screen.getByRole('radio', { name: 'Loaded EventList' }));
  await select('EventList with PI channels', /^m82 \(3,518 events\)/);
  await userEvent.click(screen.getByRole('checkbox', { name: /Save converted data/ }));
  change('Save as EventList name', ' bad');
  expect(screen.getByText(/must not start or end with whitespace/)).toBeVisible();
  expect(run).toBeDisabled();
  change('Save as EventList name', 'unknown-m82');
  expect(screen.getByText(/unknown-m82.*already exists/)).toBeVisible();
  expect(run).toBeDisabled();
  change('Save as EventList name', 'm82-rough');
  await userEvent.click(run);
  expect(await screen.findByText('Saved as m82-rough')).toBeVisible();
  expect(screen.getByText('3,518 channels converted')).toBeVisible();
  expect(screen.getByText('Showing 500 of 3,518 rows.')).toBeVisible();
  expect(screen.getByText('Energy unit: keV')).toBeVisible();
  await checkPlot(capture.pi, capture.energy);
  const entries = (await dataApi.listEventLists()).data ?? [];
  const source = entries.find(entry => entry.name === 'm82');
  const derived = entries.find(entry => entry.name === 'm82-rough');
  expect(derived?.n_events).toBe(capture.count);
  expect(derived?.dataset_id).not.toBe(source?.dataset_id);

  // Invalid typed channels are rejected locally without treating them as
  // Chandra observations or submitting a conversion to the service.
  await userEvent.click(screen.getByRole('radio', { name: 'Pasted PI channels' }));
  change(/Mission override \(required\)/, 'AXAF');
  change('PI values', `0, ${capture.pi[0]}`);
  expect(screen.getByText(/must be at least 1 for AXAF\/Chandra/)).toBeVisible();
  expect(run).toBeDisabled();
}, 60_000);

it('uses measured NICER channels, preserves the saved result and reports the unused epoch', async () => {
  const view = mount();
  await tab('Approximate conversion');
  await userEvent.click(screen.getByRole('radio', { name: 'Pasted PI channels' }));
  // Genuine NICER PI channels use an epoch-independent approximate scale.
  change(/Mission override \(required\)/, 'NICER');
  change('PI values', nicer.pi.join(', '));
  change(/Observation epoch/, String(nicer.epoch));
  await userEvent.click(screen.getByRole('button', { name: 'Run approximate conversion' }));
  expect(await screen.findByText(`epoch_mjd: requested ${nicer.epoch}; not used`)).toBeVisible();
  await checkPlot(nicer.pi, nicer.energy);
  const observation = (await dataApi.listEventLists()).data?.find(entry => entry.name === 'nicer');
  expect(observation?.n_events).toBe(nicer.count);
  expect(observation?.has_detector_id).toBe(true);
  const saved = savedAnalyses();
  const original = saved['Approximate PI-to-energy conversion'];
  expect(original.result).toBeTruthy();
  // Reopen the accepted real backend response without running another conversion.
  view.unmount();
  restoreAnalyses(saved);
  mount();
  await tab('Approximate conversion');
  expect(await screen.findByText('Saved result. Run again to refresh for current inputs.')).toBeVisible();
  expect(screen.getByText(`epoch_mjd: requested ${nicer.epoch}; not used`)).toBeVisible();
  await checkPlot(nicer.pi, nicer.energy);
  change(/Observation epoch/, String(nicer.epoch + 1));
  expect(screen.getByText('Saved result. Run again to refresh for current inputs.')).toBeVisible();
  expect(savedAnalyses()['Approximate PI-to-energy conversion'].resultIdentity?.resultId).toBe(original.resultIdentity?.resultId);
  expect(savedAnalyses()['Approximate PI-to-energy conversion'].result).toEqual(original.result);
}, 60_000);

it('disables identification once the actual workspace is empty', async () => {
  await backend.changeMissionWorkspace('clear-mission-workspace');
  mount();
  await tab('Identify');
  expect(await screen.findByText(/No event lists loaded/i)).toBeVisible();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Identify mission' })).toBeDisabled());
});
