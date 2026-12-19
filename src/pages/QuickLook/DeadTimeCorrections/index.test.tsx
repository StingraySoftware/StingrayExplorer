import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackendStatusProvider } from '@/context/BackendContext';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { STORED_RESULTS_QUERY_KEY } from '@/components/analysis/StoredResult';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { rememberAnalysis, restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import capture from '@/test/crabDeadtime.json';
import nustarCapture from '@/test/nustarDeadtime.json';
import DeadTimeCorrectionsPage from './index';

// Native views from tests.check_mission_fft --check ... --deadtime-capture ... .
// tests.test_crab_deadtime_views submits the same requests, named and unnamed,
// to the Python routes and verifies the listing before and after removal.
const model = capture.views['Dead-time PDS Correction'];
const fad = capture.views['FAD Correction'];
const pdsButton = () => screen.getByRole('button', { name: /Compute correction/ });
const fadButton = () => screen.getByRole('button', { name: /Compute FAD/ });
const setField = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const nameOutput = (panel: number, value: string) =>
  fireEvent.change(screen.getAllByLabelText('Store as (optional)')[panel], { target: { value } });

async function select(label: string, detector: 1 | 2) {
  await userEvent.click(screen.getByLabelText(label));
  await userEvent.click(await screen.findByRole('option', { name: new RegExp('laxpc_' + detector) }));
}

function page(managed = false, eventRows: unknown = capture.events) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  client.setQueryData(EVENT_LISTS_QUERY_KEY, eventRows);
  const component = <DeadTimeCorrectionsPage />;
  const result = render(<QueryClientProvider client={client}>
    <MemoryRouter>{managed ? <BackendStatusProvider>{component}</BackendStatusProvider> : component}</MemoryRouter>
  </QueryClientProvider>);
  return { ...result, client };
}

async function modelInputs() {
  const request = model.resultInputs;
  await select('Event list', 2);
  setField('PDS dt (s)', String(request.dt));
  setField('PDS segment size (s)', String(request.segment_size));
  setField('Detector dead time (s)', String(request.dead_time));
  setField('Correction terms (limit_k)', String(request.limit_k));
  nameOutput(0, request.output_name);
  expect(pdsButton()).toBeEnabled();
}

async function fadInputs() {
  const request = fad.resultInputs;
  await select('Detector 1 event list', 1);
  await select('Detector 2 event list', 2);
  setField('FAD dt (s)', String(request.dt));
  setField('FAD segment size (s)', String(request.segment_size));
  setField('Smoothing sigma (bins)', String(request.smoothing_length));
  nameOutput(1, request.output_name);
  expect(fadButton()).toBeEnabled();
}

async function plotAt(index: number, freq: number[], columns: number[][]) {
  await waitFor(() => {
    const plot = document.querySelectorAll<HTMLElement & { data: unknown[] }>('.js-plotly-plot')[index];
    expect(plot?.data).toHaveLength(columns.length);
    columns.forEach((y, i) => expect(plot.data[i]).toMatchObject({ x: freq, y }));
  }, { timeout: 5000 });
}

describe('Dead-time correction on AstroSat Crab detectors', () => {
  const online = onlineManager.isOnline();
  const epoch = captureBackendEpoch();
  beforeEach(() => onlineManager.setOnline(false));
  afterEach(() => {
    onlineManager.setOnline(online);
    publishBackendEpoch(epoch.generation, epoch.isReady);
  });

  it('converts incident and detected rates and rejects impossible occupancy', () => {
    page();
    expect(screen.getByText('Detected: 171.43 c/s')).toBeInTheDocument();
    expect(screen.getByText('Incident: 300.00 c/s')).toBeInTheDocument();
    expect(screen.getByText('Dead-time loss: 42.9%')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: 'Detected' }));
    expect(screen.getByText('Incident: 1200.00 c/s')).toBeInTheDocument();
    setField('Known rate (c/s)', String(model.result.rate));
    expect(screen.getByText(/unphysical: detected rate x dead time must be < 1/)).toBeInTheDocument();
    expect(screen.getByText('Incident: — c/s')).toBeInTheDocument();
    setField('Dead time (s)', String(model.result.dead_time));
    const rate = model.result.rate / (1 - model.result.rate * model.result.dead_time);
    expect(screen.getByText('Incident: ' + rate.toFixed(2) + ' c/s')).toBeInTheDocument();
  });

  it('matches the submitted model parameters, rate, warning and three Leahy curves', async () => {
    const form = page();
    await modelInputs();
    form.unmount();
    restoreAnalyses({ 'Dead-time PDS Correction': model });
    page();
    expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
    expect(screen.getByText('detected rate: 2868.59 c/s')).toBeInTheDocument();
    expect(screen.getByText('39 segments')).toBeInTheDocument();
    expect(screen.getByText(/537 of the 540 selected photons/)).toBeInTheDocument();
    expect(screen.getByText(/Normalization fixed to Leahy/)).toBeInTheDocument();
    const data = model.result;
    await plotAt(0, data.freq, [data.power_uncorrected, data.power_corrected, data.power_model]);
    expect(screen.queryByLabelText('Show power uncertainties')).toBeNull();
  });

  it('shows optional measured NuSTAR Zhang power uncertainties and preserves the FAD result', async () => {
    // Both records were saved and reopened through the actual NuSTAR
    // backend workflow in tests.test_nustar_deadtime.
    const measured = nustarCapture.views['Dead-time PDS Correction'].result;
    const pair = nustarCapture.views['FAD Correction'].result;
    restoreAnalyses(nustarCapture.views);
    page(false, nustarCapture.events);
    expect(screen.getAllByText(/TT LOCAL spacecraft clock/)).toHaveLength(2);
    expect(screen.getByText(/Absolute livetime and exposure/)).toBeInTheDocument();
    await plotAt(0, measured.freq, [measured.power_uncorrected, measured.power_corrected, measured.power_model]);
    await plotAt(1, pair.freq, [pair.pds1, pair.pds2, pair.ptot]);
    const plots = () => document.querySelectorAll<HTMLElement & { data: Array<Record<string, unknown>> }>('.js-plotly-plot');
    expect(plots()[0].data[0]).not.toHaveProperty('error_y.visible', true);
    fireEvent.click(screen.getByLabelText('Show power uncertainties'));
    await waitFor(() => {
      expect(plots()[0].data[0]).toMatchObject({
        error_y: { array: measured.power_uncorrected_err, visible: true },
      });
      expect(plots()[0].data[1]).toMatchObject({
        error_y: { array: measured.power_corrected_err, visible: true },
      });
      expect(plots()[0].data[2]).not.toHaveProperty('error_y.visible', true);
      expect(plots()[1].data.every(trace => !(trace.error_y as { visible?: boolean })?.visible)).toBe(true);
    });
    fireEvent.click(screen.getByLabelText('Show power uncertainties'));
    await waitFor(() => expect(plots()[0].data[0]).not.toHaveProperty('error_y.visible', true));
    expect(savedAnalyses()['Dead-time PDS Correction'].resultIdentity?.resultId)
      .toBe(nustarCapture.views['Dead-time PDS Correction'].resultIdentity.resultId);
  });

  it('reports the FAD scatter without diagnosing detector dependence and displays signed CS', async () => {
    const form = page();
    await fadInputs();
    form.unmount();
    restoreAnalyses({ 'FAD Correction': fad });
    page();
    expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
    expect(screen.getByText('34 segments')).toBeInTheDocument();
    expect(screen.getByText('FAD Δ: -0.057')).toBeInTheDocument();
    expect(screen.getByText('FAD self-check failed — scatter outside tolerance')).toBeInTheDocument();
    expect(screen.getByText(/5.68% below the theoretical value/)).toBeInTheDocument();
    expect(screen.queryByText(/probably not independent/)).not.toBeInTheDocument();
    const data = fad.result;
    await plotAt(0, data.freq, [data.pds1, data.pds2, data.ptot]);
    fireEvent.click(screen.getByLabelText('signed cospectrum'));
    await plotAt(0, data.freq, [data.pds1, data.pds2, data.ptot, data.cs_real]);
  });

  it('retains the submitted inputs and IDs separately when both forms change', async () => {
    const form = page();
    await modelInputs();
    await fadInputs();
    form.unmount();
    restoreAnalyses(capture.views);
    page();
    expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
    setField('Detector dead time (s)', '0.1');
    expect(screen.getAllByText(/Inputs have changed/)).toHaveLength(1);
    await userEvent.click(screen.getByLabelText('FAD normalization'));
    await userEvent.click(await screen.findByRole('option', { name: 'leahy' }));
    expect(screen.getAllByText(/Inputs have changed/)).toHaveLength(2);
    const saved = savedAnalyses();
    for (const [label, view] of Object.entries(capture.views)) {
      expect(saved[label].resultInputs).toEqual(view.resultInputs);
      expect(saved[label].resultIdentity?.resultId).toBe(view.resultIdentity.resultId);
    }
  });

  it('keeps both plots and the calculator while the managed backend is unavailable', async () => {
    restoreAnalyses(capture.views);
    page(true);
    expect(pdsButton()).toBeDisabled();
    expect(fadButton()).toBeDisabled();
    expect(screen.getAllByText(/previous backend session and is read-only/)).toHaveLength(2);
    expect(screen.getByText('Detected: 171.43 c/s')).toBeInTheDocument();
    await waitFor(() => expect(document.querySelectorAll('.js-plotly-plot')).toHaveLength(2));
  });

  it('requires a valid source, bin width and smoothing independently', async () => {
    page();
    expect(pdsButton()).toBeDisabled();
    expect(fadButton()).toBeDisabled();
    await select('Event list', 2);
    expect(pdsButton()).toBeEnabled();
    expect(fadButton()).toBeDisabled();
    setField('PDS dt (s)', '');
    expect(pdsButton()).toBeDisabled();
    await select('Detector 1 event list', 1);
    expect(fadButton()).toBeDisabled();
    await select('Detector 2 event list', 2);
    expect(fadButton()).toBeEnabled();
    setField('Smoothing sigma (bins)', 'x');
    expect(fadButton()).toBeDisabled();
    expect(savedAnalyses()).toEqual({});
  });

  it('blocks selecting one detector twice and permits correction after reselection', async () => {
    page();
    await fadInputs();
    expect(screen.queryByText(/FAD needs two independent detectors/)).not.toBeInTheDocument();
    await select('Detector 2 event list', 1);
    expect(fadButton()).toBeDisabled();
    expect(screen.getByText(/FAD needs two independent detectors/)).toBeInTheDocument();
    await select('Detector 2 event list', 2);
    expect(fadButton()).toBeEnabled();
    expect(screen.queryByText(/FAD needs two independent detectors/)).not.toBeInTheDocument();
  });

  it('distinguishes a removed model from a retained FAD result and allows unnamed runs', async () => {
    const form = page();
    await modelInputs();
    await fadInputs();
    form.unmount();
    for (const [label, view] of Object.entries(capture.views)) {
      // Attach the actual native result to the current standalone renderer session.
      rememberAnalysis(label, { ...view, resultIdentity: {
        ...view.resultIdentity, backendGeneration: captureBackendEpoch().generation,
      } });
    }
    const { client } = page();
    const keys = capture.listing.map(entry => [...STORED_RESULTS_QUERY_KEY, entry.name, entry.result_id]);
    for (const key of keys) client.setQueryData(key, capture.listing);
    await waitFor(() => {
      expect(screen.getAllByText(/available in General I\/O and saved/)).toHaveLength(2);
    });
    for (const key of keys) client.setQueryData(key, capture.after_removal);
    expect(await screen.findByText(/'crab_model' was deleted or replaced/)).toBeInTheDocument();
    expect(screen.getByText(/'crab_fad'.*available in General I\/O/)).toBeInTheDocument();
    nameOutput(1, '');
    expect(fadButton()).toBeEnabled();
    expect(screen.getAllByText(/Inputs have changed/)).toHaveLength(1);
    nameOutput(0, '');
    expect(pdsButton()).toBeEnabled();
    expect(screen.getAllByText(/Inputs have changed/)).toHaveLength(2);
  });
});
