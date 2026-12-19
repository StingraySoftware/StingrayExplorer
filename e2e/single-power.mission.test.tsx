import { afterAll, beforeAll, expect, it } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { dataApi } from '@/api/dataApi';
import { lightcurveApi } from '@/api/lightcurveApi';
import { selectM82 } from '@/test/rxteEnergyForms';
import { PULSAR_DRAFT_KEYS } from '@/api/pulsarDraft';
import { spectrumApi, type ModulationUpperLimitData, type PowerSpectrumData } from '@/api/spectrumApi';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { savedDiagnostics } from '@/api/diagnosticResults';
import { acceptAnalysisResult, beginAnalysisRequest, restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import {
  readWorkspaceField, restoreWorkspaceSession, setWorkspaceFields, workspaceSession,
} from '@/api/workspaceSession';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { BackendStatusProvider } from '@/context/BackendContext';
import { lightcurveToSpectra } from '@/utils/sendTo';
import PowerSpectrumPage from '@/pages/QuickLook/PowerSpectrum';
import AvgPowerSpectrumPage from '@/pages/QuickLook/AvgPowerSpectrum';
import capture from '@/test/rxteLightcurve.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend({ diagnosticCurves: true });
const label = 'Power Spectrum';
beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

const button = (name: string) => screen.getByRole('button', { name });

function open(Page = PowerSpectrumPage) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const content = (page: React.ReactNode) => <QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter>{page}</MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>;
  const view = render(content(<Page />));
  function reopen() {
    const workspace = workspaceSession();
    const records = savedAnalyses();
    view.rerender(content(null));
    restoreWorkspaceSession();
    restoreAnalyses(records);
    restoreWorkspaceSession(workspace);
    view.rerender(content(<Page />));
  }
  function revisit() {
    view.rerender(content(null));
    client.removeQueries({ queryKey: ['spectra'] });
    view.rerender(content(<Page />));
  }
  return { client, reopen, revisit };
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

const change = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const plot = () => document.querySelector<HTMLElement & {
  data: { name: string; x: number[]; y: number[] }[]; layout: unknown;
}>('.js-plotly-plot');
const trace = (name: string) => plot()?.data?.find(line => line.name === name);

async function compute(name: string, band = false) {
  const observation = (await dataApi.listEventLists()).data?.find(e => e.name === 'm82');
  if (!observation?.dataset_id) throw new Error('Missing RXTE observation');
  const page = open();
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  await selectM82();
  change('Time bin dt (s)', '0.06250001');
  change('Store as (optional)', name);
  if (band) {
    await userEvent.click(button('Energy'));
    change('From (keV)', '2');
    expect(button('Compute')).toBeDisabled();
    change('To (keV)', '10');
  }
  await userEvent.click(button('Compute'));
  await waitFor(() => expect(button('Rebin')).toBeEnabled());
  const record = savedAnalyses()[label];
  const data = record.result as PowerSpectrumData;
  expect(record.resultInputs).toEqual({
    operation: 'power_spectrum', event_list_name: 'm82', expected_dataset_id: observation.dataset_id,
    dt: 0.06250001, norm: 'leahy', output_name: name,
    ...(band ? { selection: { energy_range: [2, 10] } } : {}),
  });
  expect(data.n_freq).toBe(791);
  expect(data.result_id).toBeTruthy();
  expect(data.result_id).toBe(record.resultIdentity?.resultId);
  await waitFor(() => expect(trace('Power')).toMatchObject({ x: data.freq, y: data.power }));
  expect(plot()?.layout).toMatchObject({
    xaxis: { type: 'log', title: { text: 'Frequency (Hz)' } },
    yaxis: { type: 'log', title: { text: 'Power' } },
  });
  return { ...page, record, data, observation };
}

const findPeaks = () => userEvent.click(button('Find significant powers'));

it('draws RXTE markers at measured powers, transfers the exact peak and preserves a failed rerun', async () => {
  const { data, observation, reopen } = await compute('m82_ps');
  const endpoints = [data.freq[0], data.freq.at(-1)];
  await userEvent.click(button('Show white-noise level'));
  await waitFor(() => expect(trace('White-noise level')).toMatchObject({ x: endpoints, y: [2, 2] }));
  await userEvent.click(screen.getByLabelText('Draw on plot'));
  await waitFor(() => expect(trace('White-noise level')).toBeUndefined());

  const threshold = 'Detection level (p = 0.01)';
  await findPeaks();
  expect(await screen.findByText(/No power is below p = 0.01/)).toBeVisible();
  await waitFor(() => expect(trace(threshold)?.y[0]).toBeCloseTo(22.546907094936238, 10));
  expect(trace('Significant powers')).toBeUndefined();
  await userEvent.click(screen.getByLabelText('Correct for every frequency bin'));
  await findPeaks();
  expect(await screen.findByText(/7 of 791 bins below/)).toBeVisible();
  const level = -2 * Math.log(0.01);
  const indices = data.power.map((_, i) => i).filter(i => Number(data.power[i]) > level)
    .sort((a, b) => Number(data.power[b]) - Number(data.power[a]));
  expect(indices[0]).toBe(43);
  expect(indices).toHaveLength(7);
  await waitFor(() => expect(trace('Significant powers')).toMatchObject({
    mode: 'markers', x: indices.map(i => data.freq[i]), y: indices.map(i => data.power[i]),
  }));
  expect(trace(threshold)?.x).toEqual(endpoints);
  for (const y of trace(threshold)!.y) expect(y).toBeCloseTo(level, 11);
  const frequency = data.freq[43];
  expect(frequency).toBeCloseTo(44 / 99, 14);
  expect(data.power[43]).toBeCloseTo(13.355382598701274, 11);
  const search = button(`Search around ${frequency} Hz`);
  // The action belongs under its measurements, within the four-column width.
  expect(search.closest('td')).toHaveAttribute('colspan', '4');
  const table = screen.getByRole('table', { name: 'Significant powers' });
  expect(within(table).getAllByRole('columnheader')).toHaveLength(4);
  expect(within(table).getAllByRole('button')).toHaveLength(7);
  const cells = within(table).getAllByRole('cell');
  expect(cells.slice(0, 4).map(cell => cell.textContent)).toEqual(['0.444444', '13.4', '1.26e-3', '3.02']);
  expect(cells[4]).toContainElement(search);
  await userEvent.click(search);
  expect(readWorkspaceField(PULSAR_DRAFT_KEYS.search)).toMatchObject({
    selectedSource: JSON.stringify(['m82', observation.dataset_id]), frequency: String(frequency),
    frequencyMin: String(frequency - 1 / 198), frequencyMax: String(frequency + 1 / 198), frequencyCount: '101',
  });

  await userEvent.click(screen.getByLabelText('Normalization'));
  await userEvent.click(await screen.findByRole('option', { name: 'frac' }));
  expect(screen.getByText('Inputs have changed since this result.')).toBeVisible();
  const panel = screen.getByRole('region', { name: 'Result identity' });
  await userEvent.click(within(panel).getByRole('button', { name: 'Original calculation inputs' }));
  expect(within(panel).getByText('leahy')).toBeVisible();
  await userEvent.click(button('Compute'));
  expect(await screen.findByText(/The latest request failed/)).toBeVisible();
  expect(within(panel).getByText('Result ID: ' + data.result_id)).toBeVisible();
  expect(screen.getByText('norm: leahy')).toBeVisible();
  expect(data.warnings?.length).toBeGreaterThan(0);
  for (const warning of data.warnings!) expect(screen.getAllByText(warning)).toHaveLength(1);
  change('Time bin dt (s)', '0.125');
  await userEvent.click(screen.getByLabelText('log f'));
  change('Store rebinned as', 'unsent_derived');
  reopen();
  await waitFor(() => expect(trace('Power')).toMatchObject({ x: data.freq, y: data.power }));
  expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.125');
  expect(screen.getByLabelText('log f')).not.toBeChecked();
  expect(screen.getByLabelText('Store rebinned as')).toHaveValue('unsent_derived');
  expect(screen.getByText('norm: leahy')).toBeVisible();
  expect(screen.getByText('Inputs have changed since this result.')).toBeVisible();
  for (const warning of data.warnings!) expect(screen.getAllByText(warning)).toHaveLength(1);
});

it('keeps the RXTE energy selection on both corrected peaks and prevents an unfiltered search', async () => {
  const { data } = await compute('m82_band', true);
  expect(data.inputs?.[0]).toMatchObject({ selection: { energy_range_kev: [2, 10], n_events: 844 } });
  await findPeaks();
  expect(await screen.findByText(/2 of 791 bins below/)).toBeVisible();
  await waitFor(() => expect(trace('Significant powers')?.x).toHaveLength(2));
  expect(screen.queryByRole('button', { name: /Search around/ })).toBeNull();
  expect(screen.getAllByText(/Requires an unfiltered event list/)).toHaveLength(2);
});

async function derivative(action: string, name: string, parent: PowerSpectrumData,
  creation: unknown, params: Record<string, unknown>) {
  await userEvent.click(button(action));
  expect(await screen.findByText('Stored result: ' + name)).toBeVisible();
  const saved = savedAnalyses()[label];
  const result = saved.result as PowerSpectrumData;
  expect(result.result_id).toBeTruthy();
  expect(result.result_id).not.toBe(parent.result_id);
  expect(saved.resultInputs).toEqual({
    name: parent.name, expected_result_id: parent.result_id, output_name: name,
    creation_inputs: creation, ...params,
  });
  await waitFor(() => expect(trace('Power')).toMatchObject({ x: result.freq, y: result.power }));
  return result;
}

it('rebins the RXTE fractional spectrum twice by its displayed identity with the original inputs intact', async () => {
  const { data, record } = await compute('m82_norm');
  const original = record.resultInputs;
  let parent = await derivative('Renormalise', 'm82_norm_frac', data, original, {
    operation: 'renormalize_spectrum', norm: 'frac',
  });
  expect(screen.getByText('norm: frac')).toBeVisible();
  expect(screen.queryByText('Inputs have changed since this result.')).toBeNull();
  const fractional = data.power.map(p => Number(p) * 99 / 3415);
  expect(parent.freq).toEqual(data.freq);
  expect(parent.power).toHaveLength(fractional.length);
  parent.power.forEach((value, i) => expect(value).toBeCloseTo(fractional[i], 12));
  for (const [factor, width, name] of [[4, 4, 'm82_four'], [2, 8, 'm82_eight']] as const) {
    await waitFor(() => expect(button('Rebin')).toBeEnabled());
    await userEvent.click(screen.getByText('×' + factor));
    expect(screen.getByLabelText('Linear rebin factor (× df)')).toHaveValue(String(factor));
    change('Store rebinned as', name);
    parent = await derivative('Rebin', name, parent, original, {
      operation: 'rebin_spectrum', rebin_factor: factor, log: false,
    });
    expect(parent.power).toHaveLength(Math.floor(fractional.length / width));
    parent.power.forEach((value, i) => {
      const group = fractional.slice(i * width, (i + 1) * width);
      expect(value).toBeCloseTo(group.reduce((sum, p) => sum + p, 0) / width, 11);
      expect(parent.freq[i]).toBeCloseTo((i * width + (width + 1) / 2) / 99, 11);
    });
  }
});

it('preserves the RXTE logarithmic widths and refuses to discard frequency weights', async () => {
  const { data, record } = await compute('m82_log');
  change('Store rebinned as', 'm82_variable');
  const log = await derivative('Rebin', 'm82_variable', data, record.resultInputs, {
    operation: 'rebin_spectrum', rebin_factor: 0.02, log: true,
  });
  expect(log.frequency_bin_width).toHaveLength(log.n_freq);
  expect(new Set(log.frequency_bin_width).size).toBeGreaterThan(1);
  expect(screen.getByText('Variable frequency bin widths')).toBeVisible();
  expect(screen.getByText(/Further rebinning would lose frequency weights/)).toBeVisible();
  expect(button('Rebin')).toBeDisabled();
});

it('preserves every signed RXTE power on a linear scale', async () => {
  const { data, record } = await compute('m82_signed');
  const signed = await derivative('Subtract white noise', 'm82_signed_nsub', data, record.resultInputs, {
    operation: 'subtract_white_noise',
  });
  expect(signed.white_noise_subtracted).toBe(true);
  expect(signed.power.some(p => Number(p) < 0)).toBe(true);
  expect(signed.power).toEqual(data.power.map(p => Number(p) - 2));
  expect(screen.getByText(/power axis is linear/)).toBeVisible();
  expect(screen.getByLabelText('log P')).toBeDisabled();
  expect(plot()?.layout).toMatchObject({ yaxis: { type: 'linear' } });
  expect(screen.getByText(/already been subtracted/)).toBeVisible();
});

async function checkReadOnly(data: PowerSpectrumData) {
  expect(button('Rebin')).toBeDisabled();
  expect(screen.queryByRole('button', { name: /Export result/ })).toBeNull();
  expect(savedAnalyses()[label].resultIdentity?.resultId).toBe(data.result_id);
  await waitFor(() => expect(trace('Power')).toMatchObject({ x: data.freq, y: data.power }));
}

it('keeps the original RXTE plot read-only when another spectrum takes its name', async () => {
  const name = 'm82_again';
  const { data, client, observation } = await compute(name);
  expect((await spectrumApi.deleteSpectrum(name, data.result_id)).success).toBe(true);
  const next = await spectrumApi.createPowerSpectrum({
    event_list_name: 'm82', expected_dataset_id: observation.dataset_id, dt: 0.06250001,
    norm: 'frac', output_name: name,
  });
  expect(next.success).toBe(true);
  expect(next.data?.result_id).not.toBe(data.result_id);
  await act(async () => { await client.invalidateQueries({ queryKey: ['spectra'] }); });
  expect(await screen.findByText(/stored spectrum was deleted or replaced/)).toBeVisible();
  expect(screen.getByText('norm: leahy')).toBeVisible();
  await checkReadOnly(data);
});

it('explains an out-of-range RXTE custom rms band without printing exception context', async () => {
  const { reopen, data } = await compute('m82_limits');
  change('From (Hz)', '8');
  change('To (Hz)', '6');
  expect(button('Compute rms')).toBeDisabled();
  change('To (Hz)', '10');
  await userEvent.click(screen.getByLabelText('Noise'));
  await userEvent.click(await screen.findByRole('option', { name: 'Subtract a custom level' }));
  expect(button('Compute rms')).toBeDisabled();
  change('Noise level', '-1');
  expect(button('Compute rms')).toBeDisabled();
  change('Noise level', '1.95');
  await userEvent.click(button('Compute rms'));
  const failure = await screen.findByText(/8-10 Hz is outside/);
  expect(failure).not.toHaveTextContent(/Exception:|ValueError|m82_limits/);
  change('From (Hz)', '4');
  change('To (Hz)', '6');
  await userEvent.click(button('Compute rms'));
  const rms = await screen.findByLabelText('Band rms result');
  expect(rms).toHaveTextContent('rms 4–6 Hz: 5.30 ± 8.5 %');
  expect(rms).toHaveTextContent('RMS uses 198 center-selected bins');
  expect(rms).toHaveTextContent('noise 1.950');
  expect(rms).toHaveTextContent(/whole bins whose centers lie in the band/);
  expect(rms).toHaveTextContent(/only the overlapping parts of boundary bins/);
  expect(rms).toHaveTextContent('All power spectral bins have M<30.');
  expect(failure).not.toBeInTheDocument();

  change('Search from (Hz)', '8');
  change('Search to (Hz)', '6');
  expect(button('Compute upper limit')).toBeDisabled();
  change('Search to (Hz)', '10');
  await userEvent.click(button('Compute upper limit'));
  const empty = await screen.findByText(/There are no frequency bins in this band/);
  expect(empty).not.toHaveTextContent(/Exception:|ValueError|m82_limits/);
  change('Search from (Hz)', '0.25');
  change('Search to (Hz)', '1');
  change('Confidence', '1');
  expect(button('Compute upper limit')).toBeDisabled();
  change('Confidence', '0.95');
  await userEvent.click(button('Compute upper limit'));
  const limit = await screen.findByLabelText('Modulation upper limit result');
  expect(limit).toHaveTextContent('Amplitude < 0.143, pulsed fraction < 25.0 % (95 % confidence)');
  expect(limit).toHaveTextContent(/13.4 .* at 0.444444 Hz/);
  expect(empty).not.toBeInTheDocument();
  const inputs = Object.entries(savedAnalyses()).filter(([k]) => k.startsWith('__diagnostic__:'))
    .map(([, item]) => item.resultInputs);
  const source = { name: data.name, expected_result_id: data.result_id };
  expect(inputs).toEqual(expect.arrayContaining([
    { ...source, min_freq: 4, max_freq: 6, noise: 'custom', noise_level: 1.95 },
    { ...source, min_freq: 0.25, max_freq: 1, confidence: 0.95 },
  ]));
  const summary = [rms.textContent, limit.textContent];
  reopen();
  expect(screen.getByLabelText('Band rms result').textContent).toBe(summary[0]);
  expect(screen.getByLabelText('Modulation upper limit result').textContent).toBe(summary[1]);
});

it('drops late RXTE noise and marker responses when the displayed spectrum changes and returns', async () => {
  const { record, data, revisit } = await compute('m82_hold');
  const noise = await backend.holdNext('white-noise-level');
  try {
    await userEvent.click(button('Show white-noise level'));
    await noise.wait();
    expect(getWorkspaceChanges().pending).toBe(true);
    change('Store as (optional)', 'm82_next');
    await userEvent.click(button('Compute'));
    expect(await screen.findByText('Stored result: m82_next')).toBeVisible();
  } finally {
    noise.release();
  }
  await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
  expect(trace('White-noise level')).toBeUndefined();
  expect(screen.queryByText(/Level 2.000/)).toBeNull();
  expect(savedDiagnostics()).toEqual({});
  const other = savedAnalyses()[label];
  expect(other.resultIdentity?.resultId).not.toBe(record.resultIdentity?.resultId);
  // Publish only the two actual results into the page store. Keep this page
  // mounted so the same hook sees the full A -> B -> A transition.
  async function display(saved: typeof record) {
    act(() => {
      expect(acceptAnalysisResult(beginAnalysisRequest(label), saved)).toBe(true);
    });
    await waitFor(() => expect(button('Find significant powers')).toBeEnabled());
    expect(savedAnalyses()[label].resultIdentity?.resultId).toBe(saved.resultIdentity?.resultId);
  }
  await display(record);
  change('False-alarm probability', '0');
  expect(button('Find significant powers')).toBeDisabled();
  change('False-alarm probability', '1.1');
  expect(button('Find significant powers')).toBeDisabled();
  change('False-alarm probability', '0.01');
  await userEvent.click(screen.getByLabelText('Correct for every frequency bin'));
  const peaks = await backend.holdNext('significant-powers');
  try {
    await findPeaks();
    await peaks.wait();
    expect(getWorkspaceChanges().pending).toBe(true);
    await display(other);
    await display(record);
  } finally {
    peaks.release();
  }
  await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
  expect(screen.queryByLabelText('Significant powers result')).toBeNull();
  expect(trace('Significant powers')).toBeUndefined();
  expect(savedDiagnostics()).toEqual({});
  await findPeaks();
  expect(await screen.findByText(/7 of 791 bins below/)).toBeVisible();
  await waitFor(() => expect(trace('Significant powers')?.x).toHaveLength(7));
  const summary = screen.getByLabelText('Significant powers result').textContent;
  revisit();
  // Until the live catalogue has verified the parent identity, allow reading only.
  const peak = button(`Search around ${data.freq[43]} Hz`);
  expect(peak).toBeDisabled();
  await waitFor(() => expect(peak).toBeEnabled());
  expect(screen.getByLabelText('Significant powers result').textContent).toBe(summary);
});

async function curvePower(curve: string, name: string, norm: 'frac' | 'leahy') {
  const parent = (await lightcurveApi.listLightcurves()).data?.find(c => c.name === curve);
  if (!parent?.result_id) throw new Error('Missing RXTE control curve ' + curve);
  const page = open();
  await waitFor(() => expect(screen.getByLabelText('Event list')).not.toHaveAttribute('aria-disabled', 'true'));
  act(() => setWorkspaceFields(lightcurveToSpectra(curve, parent.result_id)[0].fields));
  const picker = await screen.findByRole('combobox', { name: 'Light curve' });
  await waitFor(() => expect(picker).toHaveTextContent(curve + ' ('));
  if (norm !== 'leahy') {
    await userEvent.click(screen.getByLabelText('Normalization'));
    await userEvent.click(await screen.findByRole('option', { name: norm }));
  }
  change('Store as (optional)', name);
  await userEvent.click(button('Compute'));
  await waitFor(() => expect(button('Rebin')).toBeEnabled());
  const record = savedAnalyses()[label];
  const data = record.result as PowerSpectrumData;
  expect(record.resultInputs).toEqual({ operation: 'power_spectrum', lightcurve_name: curve,
    expected_lightcurve_id: parent.result_id, norm, output_name: name });
  return { ...page, record, data };
}

it('keeps RXTE Cyg X-2 log probabilities, annotations and warnings with the read-only parent', async () => {
  const { data, reopen } = await curvePower('cyg', 'cyg_frac', 'frac');
  await findPeaks();
  const panel = await screen.findByLabelText('Significant powers result');
  expect(panel).toHaveTextContent('7 of 7 bins below p = 0.01 (post-trial)');
  expect(panel).toHaveTextContent('Detection level 13.1 (Leahy), 0.00314 (frac)');
  expect(panel).toHaveTextContent('ln p = -11561.0');
  expect(within(panel).getAllByText(/ln p = /)).toHaveLength(3);
  expect(panel).toHaveTextContent('152');
  expect(panel).toHaveTextContent(/rounded to zero/);
  const indices = data.power.map((_, i) => i).sort((a, b) => Number(data.power[b]) - Number(data.power[a]));
  await waitFor(() => expect(trace('Significant powers')).toMatchObject({
    x: indices.map(i => data.freq[i]), y: indices.map(i => data.power[i]),
  }));
  await userEvent.click(screen.getByLabelText('Mark on plot'));
  await waitFor(() => expect(trace('Significant powers')).toBeUndefined());
  await userEvent.click(screen.getByLabelText('Mark on plot'));
  await userEvent.click(button('Compute upper limit'));
  const limit = await screen.findByLabelText('Modulation upper limit result');
  const summary = [panel.textContent, limit.textContent];
  expect(Object.values(savedDiagnostics())).toHaveLength(2);
  reopen();
  expect(screen.getByLabelText('Significant powers result').textContent).toBe(summary[0]);
  expect(screen.getByLabelText('Modulation upper limit result').textContent).toBe(summary[1]);
  expect(button('Compute upper limit')).toBeDisabled();
  expect(button('Find significant powers')).toBeDisabled();
  await waitFor(() => expect(trace('Significant powers')?.x).toHaveLength(7));
});

it('refuses ideal Poisson diagnostics on an RXTE difference curve and accepts a custom subtraction', async () => {
  const { record, data } = await curvePower('lc', 'diff_ps', 'leahy');
  await userEvent.click(button('Show white-noise level'));
  expect(await screen.findByText(/ideal white-noise level assumes Poisson counts/)).toBeVisible();
  expect(trace('White-noise level')).toBeUndefined();
  await findPeaks();
  expect(await screen.findByText(/Significances and upper limits assume Poisson counts/)).toBeVisible();
  expect(savedDiagnostics()).toEqual({});
  expect(screen.getByLabelText('Store noise-subtracted as')).toHaveValue('diff_ps_nsub');
  change('Custom level (optional)', '-1');
  expect(button('Subtract white noise')).toBeDisabled();
  change('Custom level (optional)', '1.9');
  const child = await derivative('Subtract white noise', 'diff_ps_nsub', data, record.resultInputs, {
    operation: 'subtract_white_noise', level: 1.9,
  });
  expect(child.power).toEqual(data.power.map(p => Number(p) - 1.9));
  expect(screen.queryByRole('button', { name: 'Subtract white noise' })).toBeNull();
  expect(screen.getByLabelText('Noise')).toHaveTextContent('None (already subtracted)');
  expect(screen.getByText(/before its white noise was subtracted/)).toBeVisible();
  expect(button('Find significant powers')).toBeDisabled();
  expect(button('Compute upper limit')).toBeDisabled();
});

it('preserves the RXTE weak M82 bin, solver outcome and white-noise line without recalculating', async () => {
  const { data, reopen } = await compute('m82_weak');
  await userEvent.click(button('Show white-noise level'));
  const level = 'Level 2.000 (leahy) at 34.49 ct/s';
  expect(await screen.findByText(level)).toBeVisible();
  await waitFor(() => expect(trace('White-noise level')?.y).toEqual([2, 2]));
  change('Search from (Hz)', '6.493');
  change('Search to (Hz)', '6.497');
  await userEvent.click(button('Compute upper limit'));
  const panel = await screen.findByLabelText('Modulation upper limit result');
  const original = savedDiagnostics();
  const records = Object.values(original);
  expect(records).toHaveLength(2);
  const entry = records.find(item => Object.hasOwn(item.resultInputs ?? {}, 'confidence'));
  expect(entry?.resultInputs).toEqual({
    name: data.name, expected_result_id: data.result_id, confidence: 0.95, min_freq: 6.493, max_freq: 6.497,
  });
  const limit = (entry?.result as { data: ModulationUpperLimitData }).data;
  expect(limit.peak_leahy_power).toBeCloseTo(0.10735836290471455, 11);
  expect(limit.peak_frequency).toBe(data.freq[642]);
  expect(panel).toHaveTextContent('0.107 (Leahy)');
  if (limit.stingray_version === '2.2.10') {
    expect(limit.amplitude_upper_limit).toBeNull();
    expect(panel).toHaveTextContent('No upper limit is reported for this spectrum.');
    expect(panel).toHaveTextContent(/solver did not converge/);
  } else {
    expect(limit.amplitude_upper_limit).toBeCloseTo(0.011076507276182477, 7);
    expect(panel).toHaveTextContent('Amplitude < 0.0111');
  }
  const summary = panel.textContent;
  reopen();
  expect(screen.getByText(level)).toBeVisible();
  expect(screen.getByLabelText('Modulation upper limit result').textContent).toBe(summary);
  await waitFor(() => expect(trace('White-noise level')?.y).toEqual([2, 2]));
  expect(button('Show white-noise level')).toBeDisabled();
  expect(button('Compute upper limit')).toBeDisabled();
  for (const [key, record] of Object.entries(original)) {
    expect(savedDiagnostics()[key]).toEqual({ ...record, stale: true });
  }
});

it('converts RXTE powers to absolute units and disables the restored tools', async () => {
  const { data, record, reopen } = await compute('m82_units');
  await userEvent.click(screen.getByLabelText('Convert to'));
  expect(screen.getAllByRole('option').map(option => option.textContent)).toEqual(['frac', 'abs', 'none']);
  await userEvent.click(screen.getByRole('option', { name: 'abs' }));
  expect(screen.getByLabelText('Store renormalised as')).toHaveValue('m82_units_abs');
  const child = await derivative('Renormalise', 'm82_units_abs', data, record.resultInputs, {
    operation: 'renormalize_spectrum', norm: 'abs',
  });
  expect(child.freq).toEqual(data.freq);
  expect(child.power).toHaveLength(data.power.length);
  child.power.forEach((v, i) => expect(v).toBeCloseTo(Number(data.power[i]) * 3415 / 99, 10));
  await userEvent.click(screen.getByText('log 0.05'));
  expect(screen.getByLabelText('Log rebin fraction f')).toHaveValue('0.05');
  await userEvent.click(screen.getByText('×4'));
  expect(screen.getByLabelText('Linear rebin factor (× df)')).toHaveValue('4');
  change('From (Hz)', '1');
  change('To (Hz)', '2');
  await waitFor(() => expect(button('Compute rms')).toBeEnabled());
  reopen();
  for (const action of ['Rebin', 'Renormalise', 'Show white-noise level', 'Subtract white noise', 'Compute rms']) {
    expect(button(action)).toBeDisabled();
  }
});

it('guards both RXTE custom levels across unit changes and preserves the original drafts', async () => {
  const { data, record, revisit, reopen } = await compute('m82_draft');
  const custom = 'Custom level (optional)';
  const level = 'Noise level';
  const selectCustom = async () => {
    await userEvent.click(screen.getByLabelText('Noise'));
    await userEvent.click(await screen.findByRole('option', { name: 'Subtract a custom level' }));
  };
  change(custom, '1.9');
  await selectCustom();
  change('From (Hz)', '4');
  change('To (Hz)', '6');
  change(level, '1.95');
  revisit();
  await waitFor(() => expect(button('Compute rms')).toBeEnabled());
  expect(button('Subtract white noise')).toBeEnabled();
  expect(screen.getByLabelText(custom)).toHaveValue('1.9');
  expect(screen.getByLabelText(level)).toHaveValue('1.95');
  const child = await derivative('Renormalise', 'm82_draft_frac', data, record.resultInputs, {
    operation: 'renormalize_spectrum', norm: 'frac',
  });
  await waitFor(() => expect(button('Show white-noise level')).toBeEnabled());
  await selectCustom();
  expect(button('Subtract white noise')).toBeDisabled();
  expect(button('Compute rms')).toBeDisabled();
  expect(screen.getAllByText(/Re-enter the level for this spectrum in frac units/)).toHaveLength(2);
  const rate = 3415 / 99;
  change(custom, String(1.9 / rate));
  expect(button('Subtract white noise')).toBeEnabled();
  expect(button('Compute rms')).toBeDisabled();
  change(level, String(1.95 / rate));
  expect(button('Compute rms')).toBeEnabled();
  expect(screen.queryByText(/Re-enter the level/)).toBeNull();
  reopen();
  expect(savedAnalyses()[label].resultIdentity?.resultId).toBe(child.result_id);
  expect(screen.getByLabelText(custom)).toHaveValue(String(1.9 / rate));
  expect(screen.getByLabelText(level)).toHaveValue(String(1.95 / rate));
  expect(screen.queryByText(/Re-enter the level/)).toBeNull();
});

it('keeps the RXTE plot read-only through a real backend restart on the same port', async () => {
  const { data } = await compute('m82_restart');
  const original = await backend.source.getBackendStatus();
  const response = await backend.holdNext('modulation-upper-limit');
  try {
    await userEvent.click(button('Compute upper limit'));
    await response.wait();
    expect(getWorkspaceChanges().pending).toBe(true);
    // Stopping the server releases the completed response during the restart.
    await act(async () => { await backend.restart(); });
  } finally {
    response.release();
  }
  expect(screen.queryByLabelText('Modulation upper limit result')).toBeNull();
  expect(savedDiagnostics()).toEqual({});
  const current = await backend.source.getBackendStatus();
  expect(current.port).toBe(original.port);
  expect(current.generation).toBeGreaterThan(original.generation);
  expect((await spectrumApi.listSpectra()).data).toEqual([]);
  expect(await screen.findByText(/previous backend session and is read-only/)).toBeVisible();
  await checkReadOnly(data);
});
