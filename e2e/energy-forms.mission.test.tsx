import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { apiClient } from '@/api/client';
import { lightcurveApi } from '@/api/lightcurveApi';
import { dataApi } from '@/api/dataApi';
import DataIngestionPage from '@/pages/DataIngestion';
import EventListPage from '@/pages/QuickLook/EventList';
import { savedAnalyses } from '@/api/projectResults';
import type { CorrelationData } from '@/api/correlationApi';
import type { BispectrumData, CoherenceData, TimeLagsData } from '@/api/timingApi';
import BispectrumPage from '@/pages/QuickLook/Bispectrum';
import bispectrum from '@/test/rxteBispectrum.json';
import CoherencePage from '@/pages/QuickLook/Coherence';
import TimeLagsPage from '@/pages/QuickLook/TimeLags';
import timing from '@/test/rxteTiming.json';
import AutoCorrelationPage from '@/pages/QuickLook/AutoCorrelation';
import CrossCorrelationPage from '@/pages/QuickLook/CrossCorrelation';
import correlations from '@/test/rxteCorrelations.json';
import AvgCovarianceSpectrumPage from '@/pages/QuickLook/AvgCovarianceSpectrum';
import ExcessVarianceSpectrumPage from '@/pages/QuickLook/ExcessVarianceSpectrum';
import RmsEnergySpectrumPage from '@/pages/QuickLook/RmsEnergySpectrum';
import LagEnergySpectrumPage from '@/pages/QuickLook/LagEnergySpectrum';
import VariableEnergySpectrumPage from '@/pages/QuickLook/VariableEnergySpectrum';
import ColorDiagramsPage from '@/pages/QuickLook/ColorDiagrams';
import colour from '@/test/rxteColor.json';
import lag from '@/test/rxteLag.json';
import variable from '@/test/rxteVariable.json';
import rms from '@/test/rxteRms.json';
import variance from '@/test/rxteVariance.json';
import threshold from '@/test/rxteAvgCovariance.json';
import legacy from '@/test/rxteAvgCovariance22.json';

it('views and deletes a real RXTE curve with a slash and plus in its label', async () => {
  const name = 'm82/01 + PCA';
  const events = (await dataApi.listEventLists()).data?.find(item => item.name === 'm82');
  const generated = await lightcurveApi.createFromEventList({
    event_list_name: 'm82', expected_dataset_id: events?.dataset_id, dt: 1, output_name: name,
  });
  const result = generated.data;
  if (!result?.result_id) throw new Error(generated.message);
  expect(result.n_bins).toBe(99);
  const viewed = await lightcurveApi.getLightcurveData(name, 10, result.result_id);
  expect(viewed.data?.result_id).toBe(result.result_id);
  expect(viewed.data?.time).toEqual(result.time.filter((_, i) => i % 10 === 0));
  expect(viewed.data?.counts).toEqual(result.counts.filter((_, i) => i % 10 === 0));
  const removed = await lightcurveApi.deleteLightcurve(name, result.result_id);
  expect(removed.success).toBe(true);
  expect((await lightcurveApi.listLightcurves()).data?.some(row => row.name === name)).toBe(false);
});

it('opens both RXTE inspection dialogs and all seven preview tabs', async () => {
  mountForm(<DataIngestionPage />);
  const row = (await screen.findByText('m82')).closest('li');
  if (!row) throw new Error('Missing RXTE catalogue row');
  const actions = within(row);
  await userEvent.click(actions.getByRole('button', { name: 'View details' }));
  const detail = within(await screen.findByRole('dialog'));
  expect(await detail.findByText('Event List Details: m82')).toBeVisible();
  expect(detail.getByText('Basic Information')).toBeVisible();
  expect(detail.getByText(/103 events .* fall outside/)).toBeVisible();
  const bounds = [503797844.7161176, 503797943.72047234];
  const detailCells = detail.getAllByRole('cell').map(cell => cell.textContent);
  await userEvent.click(detail.getByLabelText('Close event details'));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  await userEvent.click(actions.getByRole('button', { name: 'Full preview with all attributes' }));
  const preview = within(await screen.findByRole('dialog'));
  expect(await preview.findByText('Full Preview: m82')).toBeVisible();
  expect(preview.getByText('3,518')).toBeVisible();
  expect(preview.getByText(/103 events .* fall outside/)).toBeVisible();
  const tab = async (name: string) => {
    await userEvent.click(preview.getByRole('tab', { name }));
  };
  await tab('Time Data');
  const timeCells = preview.getAllByRole('cell').map(cell => cell.textContent);
  expect(timeCells).toContain('3,415');
  await tab('Energy & PI');
  expect(preview.getByText('Energy Data')).toBeVisible();
  expect(preview.getByText('PI (Pulse Invariant) Data')).toBeVisible();
  await tab('GTIs');
  const gtiCells = preview.getAllByRole('cell').map(cell => cell.textContent);
  await tab('Metadata');
  expect(preview.getByText('PCA')).toBeVisible();
  expect(preview.queryByText('Additional Columns')).toBeNull();
  await tab('Header');
  expect(preview.getByText('Key FITS Headers')).toBeVisible();
  await tab('Validation');
  expect(preview.getByText('GTI Interval Check')).toBeVisible();
  await userEvent.click(preview.getByLabelText('Close full preview'));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  for (const cells of [detailCells, timeCells, gtiCells]) {
    expect(cells).toEqual(expect.arrayContaining(bounds.map(String)));
  }
  expect(timeCells).toContain('503797844.97051525');
  expect(timeCells).toContain('503797844.9705248');
});

it('inspects RXTE distributions and deletes only the selected four-photon copy', async () => {
  await openForm(<EventListPage />, 'Refresh event lists');
  await userEvent.click(await screen.findByText('inspection'));
  expect(await screen.findByText('Good Time Intervals')).toBeVisible();
  expect(screen.getAllByRole('row')).toHaveLength(3);
  await userEvent.click(screen.getByLabelText('Delete inspection'));
  await userEvent.click(await screen.findByRole('button', { name: 'Delete' }));
  await waitFor(() => {
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('inspection')).toBeNull();
  });
  const retained = (await dataApi.listEventLists()).data ?? [];
  expect(retained.some(item => item.name === 'inspection')).toBe(false);
  const original = retained.find(item => item.name === 'm82');
  expect(original?.n_events).toBe(3518);
  const preview = (await dataApi.getEventListFullPreview('m82', 10000, original?.dataset_id)).data;
  expect(preview?.times_preview).toHaveLength(3518);
  await userEvent.click(screen.getByText('m82'));
  await userEvent.click(await screen.findByRole('tab', { name: 'Distributions' }));
  type Histogram = HTMLElement & { data: { x: number[]; type: string }[] };
  const charts = () => document.querySelectorAll<Histogram>('.js-plotly-plot');
  await waitFor(() => expect(charts()).toHaveLength(2));
  for (const [index, values] of [preview?.times_preview, preview?.energy_preview].entries()) {
    const trace = charts()[index].data[0];
    expect(trace.type).toBe('histogram');
    expect(trace.x).toHaveLength(3518);
    expect(trace.x).toEqual(values);
  }
  expect(screen.getByText(/All 3,518 events/)).toBeVisible();
  expect(screen.getByText(/103 events .* fall outside GTI boundaries/)).toBeVisible();
});

it('preserves the RXTE bispectrum and both binning warnings after a gap refusal', async () => {
  await openM82(<BispectrumPage />);
  expect(screen.getByText(/Requires one continuous good-time interval/)).toBeVisible();
  change('Time bin dt (s)', String(bispectrum.request.dt));
  change('Max lag (bins)', String(bispectrum.request.maxlag));
  await compute();
  const expected = bispectrum.data;
  const checkWarnings = () => {
    expect(screen.getByText(`dt = ${expected.dt} s`)).toBeVisible();
    expect(screen.getByLabelText('Time bin dt (s)')).toHaveValue('0.001');
    for (const warning of expected.warnings) expect(screen.getAllByText(warning)).toHaveLength(1);
  };
  await screen.findByText(`dt = ${expected.dt} s`);
  checkWarnings();
  const previous = savedAnalyses().Bispectrum;
  expect(previous.resultInputs).toEqual({ operation: 'bispectrum', ...bispectrum.request,
    expected_dataset_id: expect.any(String) });
  const result = previous.result as BispectrumData;
  compareBands(result.freq, expected.freq);
  compareBands(result.bispec_mag.flat(), expected.bispec_mag.flat());
  compareBands(result.bispec_phase.flat(), expected.bispec_phase.flat());
  const checkMap = () => waitFor(() => {
    const plot = document.querySelector<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
    expect(plot?.data[0]).toMatchObject({
      type: 'heatmap', x: result.freq, y: result.freq, z: result.bispec_mag.map(row => row.map(Math.log10)),
    });
  });
  await checkMap();
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByRole('option', { name: /gapped/ }));
  await compute();
  const refusal = await screen.findByText(/multiple disjoint intervals would treat gaps as exposure/);
  expect(refusal).toBeVisible();
  expect(refusal).not.toHaveTextContent(/Exception:|Context:|Data:/);
  expect(screen.getByText(/latest request failed/)).toBeVisible();
  expect(savedAnalyses().Bispectrum).toEqual(previous);
  await checkMap();
  checkWarnings();
});

async function openTiming(page: React.ReactNode, dt: number) {
  await openForm(page);
  for (const [label, name] of [['Event list 1', /^soft \(/], ['Event list 2', /^hard \(/]] as const) {
    await userEvent.click(screen.getByLabelText(label));
    await userEvent.click(await screen.findByText(name));
  }
  change('Time bin dt (s)', String(dt));
  change('Segment size (s)', '8');
}

async function submitTiming(key: 'intrinsic' | 'iterate' | 'lags' | 'single') {
  const { request, data } = timing[key];
  const coherence = 'coherence' in data;
  const name = coherence ? 'Coherence' : 'Time Lags';
  const previous = savedAnalyses()[name]?.resultIdentity?.resultId;
  await compute();
  await waitFor(() => {
    const current = savedAnalyses()[name];
    expect(current?.resultIdentity?.resultId).toBeTruthy();
    expect(current.resultIdentity?.resultId).not.toBe(previous);
    expect(current.resultInputs).toEqual({ operation: coherence ? 'coherence' : 'time_lags',
      ...request, expected_dataset_ids: [expect.any(String), expect.any(String)] });
    const measured = current.result as CoherenceData | TimeLagsData;
    compareBands(measured.freq, data.freq);
    if ('coherence' in measured && 'coherence' in data) {
      compareBands(measured.coherence, data.coherence);
      expect(measured.intrinsic_adjust_bias).toBe(data.intrinsic_adjust_bias);
      if (measured.intrinsic_coherence_unavailable) {
        expect(measured.intrinsic_coherence_unavailable).toMatch(/needs Stingray/);
        expect(measured.intrinsic_coherence).toBeNull();
      } else {
        compareBands(measured.intrinsic_coherence ?? [], data.intrinsic_coherence);
        compareBands(measured.intrinsic_coherence_err ?? [], data.intrinsic_coherence_err);
      }
    } else if ('time_lags' in measured && 'time_lags' in data) {
      compareBands(measured.time_lags, data.time_lags);
      compareBands(measured.phase_lags ?? [], data.phase_lags);
      if (data.time_lags_err) compareBands(measured.time_lags_err ?? [], data.time_lags_err);
      else expect(measured.time_lags_err).toBeNull();
    } else throw Error('Unexpected measurement type');
  });
}

async function checkNamedTiming(key: 'iterate' | 'lags') {
  const { output_name } = timing[key].request;
  change('Store as (optional)', '../bad');
  expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  change('Store as (optional)', output_name);
  await submitTiming(key);
  expect(await screen.findByText(new RegExp(`Stored as '${output_name}'`))).toBeVisible();
  const name = key === 'iterate' ? 'Coherence' : 'Time Lags';
  const stored = savedAnalyses()[name];
  await compute();
  expect(await screen.findByText(/already exists/)).toBeVisible();
  expect(savedAnalyses()[name]).toEqual(stored);
}

it('submits RXTE coherence with default and iterated bias and protects the stored result', async () => {
  await openTiming(<CoherencePage />, 1);
  await submitTiming('intrinsic');
  await userEvent.click(screen.getByLabelText(/Iterate the intrinsic-coherence bias/));
  await checkNamedTiming('iterate');
});

it('submits RXTE time lags after correcting a range without Fourier bins', async () => {
  await openTiming(<TimeLagsPage />, 0.5);
  change('Store as (optional)', timing.lags.request.output_name);
  change('f min (Hz)', '1.001');
  change('f max (Hz)', '1.01');
  await compute();
  const refusal = await screen.findByText(/No sampled frequencies.*0.125 Hz/);
  expect(refusal).toBeVisible();
  expect(refusal).not.toHaveTextContent(/Exception:|Context:|Data:/);
  change('f min (Hz)', '');
  change('f max (Hz)', '');
  await checkNamedTiming('lags');
});

it('submits RXTE single-spectrum lags without a segment size', async () => {
  await openTiming(<TimeLagsPage />, 1);
  await userEvent.click(screen.getByLabelText('Cross spectrum'));
  await userEvent.click(await screen.findByText('Single (non-averaged)'));
  expect(screen.getByLabelText('Segment size (s)')).toBeDisabled();
  change('f min (Hz)', '0.1');
  change('f max (Hz)', '0.2');
  await submitTiming('single');
  expect(screen.getByText('single spectrum: no errors')).toBeVisible();
});

it('submits the RXTE autocorrelation, shows the clock warning and verifies its stored name', async () => {
  await openM82(<AutoCorrelationPage />);
  await screen.findByLabelText('Time bin dt (s)');
  change('Time bin dt (s)', '0.05');
  await submitCorrelation('fine');
  expect(screen.getByText(/unequal numbers of instrument ticks/)).toBeVisible();
  expect(await screen.findByText('Correlation (counts²)')).toBeInTheDocument();
  change('Time bin dt (s)', '0.1');
  const output = screen.getByLabelText('Store as (optional)');
  await userEvent.type(output, correlations.stored.request.output_name);
  await submitCorrelation('stored');
  expect(await screen.findByText(/Stored as 'acf kept'/)).toBeVisible();
  await userEvent.clear(output);
  expect(screen.getByText(/Stored as 'acf kept'/)).toBeVisible();
});

it('submits the RXTE cross-correlation with both identities and no filters', async () => {
  await openForm(<CrossCorrelationPage />);
  for (const [label, name] of [['Event list 1', /^soft \(/], ['Event list 2', /^hard \(/]] as const) {
    await userEvent.click(screen.getByLabelText(label));
    await userEvent.click(await screen.findByText(name));
  }
  await screen.findByLabelText('Time bin dt (s)');
  await submitCorrelation('pair');
  expect(screen.getByText(/time shift: -11\.1/)).toBeVisible();
  expect(screen.getByText(/Positive shift means the first list lags the second/)).toBeVisible();
});

it('previews two M82 bands, flags shared photons and submits disjoint bands', async () => {
  await openForm(<CrossCorrelationPage />);
  await userEvent.click(screen.getByLabelText('Two bands of one event list'));
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
  expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  for (const field of screen.getAllByRole('button', { name: 'Energy' })) await userEvent.click(field);
  const [subjectLow, referenceLow] = screen.getAllByLabelText('From (keV)');
  const [subjectHigh, referenceHigh] = screen.getAllByLabelText('To (keV)');
  const edge = (field: HTMLElement, value: string) => fireEvent.change(field, { target: { value } });
  edge(subjectLow, '0.5');
  edge(subjectHigh, '3');
  edge(referenceLow, '2');
  edge(referenceHigh, '10');
  expect(screen.getByText(/These bands can share photons/)).toBeVisible();
  edge(subjectHigh, '2');
  expect(screen.queryByText(/These bands can share photons/)).toBeNull();
  await waitFor(() => {
    const previews = screen.getAllByTestId('selection-preview');
    expect(previews).toHaveLength(2);
    expect(previews[0]).toHaveTextContent(/28 of 3,518 events/);
    expect(previews[1]).toHaveTextContent(/844 of 3,518 events/);
  });
  await submitCorrelation('split');
});

async function submitCorrelation(key: 'pair' | 'split' | 'fine' | 'stored') {
  const { request, n, time_shift, peak } = correlations[key];
  const auto = 'event_list_name' in request;
  const name = auto ? 'Auto Correlation' : 'Cross Correlation';
  const previous = savedAnalyses()[name]?.resultIdentity?.resultId;
  await compute();
  await waitFor(() => {
    const current = savedAnalyses()[name];
    expect(current?.resultIdentity?.resultId).toBeTruthy();
    expect(current.resultIdentity?.resultId).not.toBe(previous);
    const ids = auto ? { expected_dataset_id: expect.any(String) }
      : { expected_dataset_ids: [expect.any(String), expect.any(String)] };
    expect(current.resultInputs).toEqual({ operation: auto ? 'auto_correlation' : 'cross_correlation',
      ...request, ...ids });
    const data = current.result as CorrelationData;
    expect(data.n).toBe(n);
    expect(data.time_shift).toEqual(time_shift);
    expect(Math.max(...data.corr.map(Number))).toBeCloseTo(peak, 9);
  });
  await waitFor(() => {
    const plot = document.querySelector<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
    const data = savedAnalyses()[name].result as CorrelationData;
    expect(plot?.data[0]).toMatchObject({ x: data.time_lags, y: data.corr });
    expect(plot?.querySelector('.scatterlayer .js-line')).toBeTruthy();
  }, { timeout: 4000 });
}

it('explains missing colour pairs without hiding other RXTE measurements', async () => {
  await openM82(<ColorDiagramsPage />);
  const result = () => savedAnalyses()['Colour Diagrams']?.result as typeof colour.default.data;
  change('Segment size (s)', '0.01');
  await compute();
  await waitFor(() => expect(result()?.n_segments).toBe(466), { timeout: 8000 });
  const { color1, color2 } = result();
  expect(color1.filter(Number.isFinite)).toHaveLength(7);
  expect(color2.filter(Number.isFinite)).toHaveLength(11);
  expect(color1.some((v, i) => v !== null && color2[i] !== null)).toBe(false);
  expect(screen.getByText(/No segment has both colours/)).toBeVisible();
  const pointCounts = () => Array.from(document.querySelectorAll('.js-plotly-plot'),
    plot => plot.querySelectorAll('.scatterlayer .point').length);
  await waitFor(() => expect(pointCounts()).toEqual([11, 18, 466]), { timeout: 4000 });
  change('Segment size (s)', '16');
  const low = screen.getAllByLabelText('From (keV)');
  const high = screen.getAllByLabelText('To (keV)');
  fireEvent.change(low[2], { target: { value: '0.5' } });
  for (const index of [0, 2]) fireEvent.change(high[index], { target: { value: '1.1' } });
  await compute();
  await waitFor(() => expect(result().n_segments).toBe(6), { timeout: 4000 });
  expect(result().color1.every(v => v === null)).toBe(true);
  expect(result().color2.every(v => v === null)).toBe(true);
  expect(result().intensity).toEqual(colour.default.data.intensity);
  expect(screen.getByText(/No segment has both colours/)).toBeVisible();
  expect(screen.getByText(/No segment has both hardness and intensity/)).toBeVisible();
  expect(screen.getByText(/No finite colours/)).toBeVisible();
  await waitFor(() => expect(pointCounts()).toEqual([6]));
});

it('submits the measured colour bands, preserves gaps and stores one whole GTI', async () => {
  const name = 'Colour Diagrams';
  await openM82(<ColorDiagramsPage />);
  async function submit(mode: 'default' | 'sparse' | 'whole') {
    const { request, data } = colour[mode];
    const previous = savedAnalyses()[name]?.resultIdentity?.resultId;
    await compute();
    await waitFor(() => {
      const current = savedAnalyses()[name];
      expect(current?.resultIdentity?.resultId).toBeTruthy();
      expect(current.resultIdentity?.resultId).not.toBe(previous);
      expect(current.resultInputs).toEqual({ operation: 'color_evolution',
        ...request, expected_dataset_id: expect.any(String) });
      const result = current.result as typeof data;
      expect(result.source_dataset_id).toBe(current.resultInputs?.expected_dataset_id);
      expect(result.hid_color).toBe(request.hid_color);
      for (const field of ['start', 'stop', 'time', 'color1', 'color1_error', 'color2',
        'color2_error', 'intensity', 'intensity_error'] as const) {
        const observed = result[field];
        const expected = data[field];
        if (observed && expected) compareBands(observed, expected);
        else expect(observed).toEqual(expected);
      }
    });
  }
  await submit('default');
  expect(screen.getAllByText(/Some segments have no photons/)).toHaveLength(1);
  expect(screen.getByRole('button', { name: /Send to/ })).toBeVisible();
  change('Segment size (s)', '2');
  await submit('sparse');
  await userEvent.click(screen.getByLabelText(/Colour 2 \(hard colour\)/));
  await userEvent.click(screen.getByLabelText('One segment per good-time interval'));
  const nameField = screen.getByLabelText('Store as (optional)');
  await userEvent.type(nameField, ' bad');
  expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  await userEvent.clear(nameField);
  await userEvent.type(nameField, colour.whole.request.output_name);
  await submit('whole');
  expect(screen.getByText(/This result has no colour 2/)).toBeVisible();
  expect(await screen.findByText(/Stored as 'ccd run'/)).toBeVisible();
  await waitFor(() => {
    const plots = document.querySelectorAll<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
    expect(plots).toHaveLength(3);
    expect(plots[0].data[0]).toMatchObject({
      x: colour.whole.data.color1, y: colour.whole.data.intensity,
      error_x: { array: colour.whole.data.color1_error },
    });
  });
  const stored = savedAnalyses()[name];
  await compute();
  expect(await screen.findByText(/latest request failed/)).toBeVisible();
  expect(screen.getByText(/already exists/)).toBeVisible();
  expect(savedAnalyses()[name]).toEqual(stored);
  await userEvent.clear(nameField);
  expect(screen.getByText(/Stored as 'ccd run'/)).toBeVisible();
});

it('submits excess variance and retains its previous units until recomputation', async () => {
  const name = 'Excess Variance Spectrum';
  await openM82(<ExcessVarianceSpectrumPage />);
  async function submit(mode: 'default' | 'signed' | 'coarse') {
    const { request, data } = variance[mode];
    const previous = savedAnalyses()[name]?.resultIdentity?.resultId;
    await compute();
    await waitFor(() => {
      const current = savedAnalyses()[name];
      expect(current?.resultIdentity?.resultId).toBeTruthy();
      expect(current.resultIdentity?.resultId).not.toBe(previous);
      expect(current.resultInputs).toEqual({ operation: 'excess_variance_spectrum',
        ...request, expected_dataset_id: expect.any(String) });
      const result = current.result as typeof data;
      expect(result.normalization).toBe(request.normalization);
      expect(result.energy).toEqual(data.energy);
      for (const axis of ['spectrum', 'spectrum_error'] as const) {
        data[axis].forEach((value, i) => {
          if (value === null) expect(result[axis][i]).toBeNull();
          else expect(result[axis][i]).toBeCloseTo(value, 11);
        });
      }
    });
  }
  await submit('default');
  expect(screen.getByText(/No finite fractional rms values/)).toBeInTheDocument();
  expect(document.querySelector('.js-plotly-plot')).toBeNull();
  const select = async (option: string) => {
    await userEvent.click(screen.getByLabelText('Normalization'));
    await userEvent.click(screen.getByRole('option', { name: option }));
  };
  await select('none');
  expect(screen.getByText(/No finite fractional rms values/)).toBeInTheDocument();
  await submit('signed');
  const stored = savedAnalyses()[name];
  await select('fvar');
  expect(screen.getByRole('region', { name: 'Excess variance by energy in counts squared' })).toBeVisible();
  expect(savedAnalyses()[name]).toEqual(stored);
  change('Time bin dt (s)', '1');
  await submit('coarse');
  expect(screen.getByRole('region', { name: 'Fractional rms by energy' })).toBeVisible();
});

it('submits the default RMS form, verifies the stored identity and refuses reuse', async () => {
  const name = 'RMS Energy Spectrum';
  await openM82(<RmsEnergySpectrumPage />);
  async function submit(key: 'default' | 'stored') {
    const { request, data } = rms[key];
    const previous = savedAnalyses()[name]?.resultIdentity?.resultId;
    await compute();
    await waitFor(() => {
      const current = savedAnalyses()[name];
      expect(current?.resultIdentity?.resultId).toBeTruthy();
      expect(current.resultIdentity?.resultId).not.toBe(previous);
      expect(current.resultInputs).toEqual({ operation: 'rms_energy_spectrum',
        ...request, expected_dataset_id: expect.any(String) });
      const result = current.result as typeof data;
      expect(result.norm).toBe('frac');
      expect(result.energy).toEqual(data.energy);
      for (const axis of ['spectrum', 'spectrum_error'] as const) {
        data[axis].forEach((value, i) => {
          if (value === null) expect(result[axis][i]).toBeNull();
          else expect(result[axis][i]).toBeCloseTo(value, 11);
        });
      }
    });
  }
  await submit('default');
  const first = savedAnalyses()[name];
  const storeAs = screen.getByLabelText('Store as (optional)');
  await userEvent.type(storeAs, ' bad');
  expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  await userEvent.keyboard('{Enter}');
  expect(savedAnalyses()[name]).toEqual(first);
  await userEvent.clear(storeAs);
  await userEvent.type(storeAs, rms.stored.request.output_name);
  await submit('stored');
  expect(await screen.findByText(/Stored as 'rms run'/)).toBeInTheDocument();
  const stored = savedAnalyses()[name];
  await compute();
  expect(await screen.findByText(/latest request failed/)).toBeInTheDocument();
  expect(screen.getByText(/already exists/)).toBeInTheDocument();
  expect(savedAnalyses()[name]).toEqual(stored);
  await userEvent.clear(storeAs);
  expect(screen.getByText(/Stored as 'rms run'/)).toBeInTheDocument();
});
function compareBands(actual: (number | null)[], expected: (number | null)[]) {
  expect(actual).toHaveLength(expected.length);
  expected.forEach((value, i) => {
    if (value === null) expect(actual[i]).toBeNull();
    else expect(actual[i]).toBeCloseTo(value, 11);
  });
}

it('submits the measured lag with either a full or 2–4 keV reference', async () => {
  await openM82(<LagEnergySpectrumPage />);
  const label = 'Lag-Energy Spectrum';
  for (const key of ['default', 'reference', 'empty'] as const) {
    const { request, data } = lag[key];
    const previous = savedAnalyses()[label]?.resultIdentity?.resultId;
    if (key === 'reference') {
      change('Ref min (keV)', '2');
      expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
      expect(screen.getByText(/Inputs have changed/)).toBeInTheDocument();
      expect(savedAnalyses()[label]?.resultIdentity?.resultId).toBe(previous);
      change('Ref max (keV)', '4');
    } else if (key === 'empty') {
      change('Ref min (keV)', '');
      change('Ref max (keV)', '');
      change('Energy max (keV)', '1.1');
    }
    await compute();
    await waitFor(() => {
      const current = savedAnalyses()[label];
      expect(current?.resultIdentity?.resultId).toBeTruthy();
      expect(current.resultIdentity?.resultId).not.toBe(previous);
      expect(current.resultInputs).toEqual({ operation: 'lag_energy_spectrum',
        ...request, expected_dataset_id: expect.any(String) });
      const result = current.result as typeof data;
      expect(result.energy).toEqual(data.energy);
      expect(result.ref_band).toEqual(data.ref_band);
      compareBands(result.spectrum, data.spectrum);
      compareBands(result.spectrum_error, data.spectrum_error);
    });
    if (key === 'reference') {
      expect(screen.getByText(/3 of 5 lag uncertainties are undefined/)).toBeInTheDocument();
    }
  }
  expect(screen.getByText(/No finite lag values/)).toBeInTheDocument();
  expect(document.querySelector('.js-plotly-plot')).toBeNull();
});

it('submits the measured variable energy form and keeps zero counts visible', async () => {
  await openM82(<VariableEnergySpectrumPage />);
  const label = 'Variable Energy Spectrum';
  for (const key of ['default', 'sparse', 'empty'] as const) {
    const { request, data } = variable[key];
    const previous = savedAnalyses()[label]?.resultIdentity?.resultId;
    if (key !== 'default') {
      change('E min', String(request.energy_min));
      change('E max', String(request.energy_max));
    }
    await compute();
    await waitFor(() => {
      const current = savedAnalyses()[label];
      expect(current?.resultIdentity?.resultId).toBeTruthy();
      expect(current.resultIdentity?.resultId).not.toBe(previous);
      expect(current.resultInputs).toEqual({ operation: 'variable_energy_spectrum',
        ...request, expected_dataset_id: expect.any(String) });
      const result = current.result as typeof data;
      expect(result.energy).toEqual(data.energy);
      for (const panel of ['counts', 'rms', 'lag'] as const) {
        compareBands(result[panel].spectrum, data[panel].spectrum);
        compareBands(result[panel].error, data[panel].error);
      }
    });
    await waitFor(() => {
      const plots = document.querySelectorAll<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
      expect(plots).toHaveLength({ default: 3, sparse: 2, empty: 1 }[key]);
      expect(plots[0]?.data[0]).toMatchObject({ y: data.counts.spectrum });
    });
  }
  expect(screen.getByText(/No finite fractional rms values/)).toBeInTheDocument();
  expect(screen.getByText(/No finite lag values/)).toBeInTheDocument();
});

let capture: typeof threshold | typeof legacy;

const label = 'Averaged Covariance Spectrum';
let stop: (() => Promise<void>) | undefined;

beforeAll(async () => {
  const prior = await apiClient.getPort();
  const backend = spawn('python', ['-B', '-m', 'tests.serve_rxte_forms'], {
    cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
  });
  const closed = once(backend, 'close');
  stop = async () => {
    backend.stdin.end();
    await apiClient.setPort(prior);
    expect((await closed)[0]).toBe(0);
  };
  const output = createInterface({ input: backend.stdout });
  const [line] = await Promise.race([
    once(output, 'line'),
    closed.then(() => { throw new Error('RXTE form service stopped before startup'); }),
  ]);
  const [address, policy] = String(line).split(' ');
  const port = Number(address);
  expect(['threshold', 'legacy']).toContain(policy);
  capture = policy === 'legacy' ? legacy : threshold;
  expect(Number.isInteger(port) && port > 0 && port <= 65535).toBe(true);
  await apiClient.setPort(port);
});

afterAll(async () => { await stop?.(); });

const change = (field: string, value: string) => {
  fireEvent.change(screen.getByLabelText(field), { target: { value } });
};
const compute = () => userEvent.click(screen.getByRole('button', { name: 'Compute' }));

function mountForm(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}>
    <MemoryRouter>{page}</MemoryRouter>
  </QueryClientProvider>);
}

async function openForm(page: React.ReactNode, label = 'Event list 1') {
  mountForm(page);
  await waitFor(() => {
    expect(screen.getByLabelText(label)).not.toHaveAttribute('aria-disabled', 'true');
  });
}

async function openM82(page: React.ReactNode) {
  await openForm(page, 'Event list');
  await userEvent.click(screen.getByLabelText('Event list'));
  await userEvent.click(await screen.findByText(/m82 \(3,518 events\)/));
}

it('submits the real RXTE requests and keeps the original result across a failed rerun', async () => {
  await openM82(<AvgCovarianceSpectrumPage />);
  async function submit(name: 'default' | 'reference' | 'undefined' | 'single') {
    const { request, data } = capture[name];
    const previous = savedAnalyses()[label]?.resultIdentity?.resultId;
    await compute();
    await waitFor(() => {
      const current = savedAnalyses()[label];
      expect(current?.resultIdentity?.resultId).toBeTruthy();
      expect(current.resultIdentity?.resultId).not.toBe(previous);
      expect(current.resultInputs).toEqual({ operation: 'averaged_covariance_spectrum',
        ...request, expected_dataset_id: expect.any(String) });
      expect(current.result).toMatchObject({
        energy: data.energy, n_segments_hint: data.n_segments_hint, norm: data.norm,
      });
      const result = current.result as typeof data;
      for (const axis of ['spectrum', 'spectrum_error'] as const) {
        data[axis].forEach((value, i) => {
          if (value === null) expect(result[axis][i]).toBeNull();
          else expect(result[axis][i]).toBeCloseTo(value, 11);
        });
      }
    }, { timeout: 8000 });
  }
  await submit('default');
  const first = savedAnalyses()[label];
  await userEvent.click(screen.getByLabelText('Normalization'));
  await userEvent.click(screen.getByRole('option', { name: 'frac' }));
  change('Segment size (s)', '128');
  await compute();
  expect(await screen.findByText(capture.failed.message)).toBeInTheDocument();
  expect(screen.getByText(/latest request failed/)).toBeInTheDocument();
  expect(savedAnalyses()[label]).toEqual(first);
  expect(screen.getByText('norm: abs')).toBeInTheDocument();

  await userEvent.click(screen.getByLabelText('Normalization'));
  await userEvent.click(screen.getByRole('option', { name: 'abs' }));
  change('Segment size (s)', '8');
  change('Ref band min (keV)', '2');
  change('Ref band max (keV)', '6');
  await submit('reference');
  change('Ref band min (keV)', '');
  change('Ref band max (keV)', '');
  change('f min (Hz)', '6');
  change('f max (Hz)', '7');
  await submit('undefined');
  change('Segment size (s)', '64');
  await submit('single');
  expect(screen.getByText(/No finite covariance values/)).toBeInTheDocument();
  expect(document.querySelector('.js-plotly-plot')).toBeNull();
});
