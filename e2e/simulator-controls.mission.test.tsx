import { execFileSync } from 'node:child_process';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { savedAnalyses } from '@/api/projectResults';
import { OBSERVATION_ANALYSIS_LABEL, RECOVERY_ANALYSIS_LABEL } from '@/api/simulatorSession';
import { simulatorApi } from '@/api/simulatorApi';
import { jobApi } from '@/api/jobApi';
import { OBSERVATION_DRAFT_KEY, RECOVERY_DRAFT_KEY } from '@/api/simulatorDraft';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { BackendStatusProvider } from '@/context/BackendContext';
import SimulatorWorkbench from '@/components/simulator/SimulatorWorkbench';
import { RECOVERY_PARAMETERS } from '@/components/simulator/validation';
import type { InjectionRecoveryView, SimulatedObservationView } from '@/types/simulator';
import capture from '@/test/rxteSimulator.json';
import { missionBackend } from './missionBackend';
import { compareObservationCapture, compareRecoveryCapture } from './simulator-native-capture.mjs';

const backend = missionBackend({ simulatorWorkflows: true });

beforeAll(async () => { await backend.start(); });
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><SimulatorWorkbench /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

function change(label: string, value: string | number) {
  fireEvent.change(screen.getByLabelText(label), { target: { value: String(value) } });
}

function changeFields(values: Record<string, string | number>) {
  for (const [label, value] of Object.entries(values)) change(label, value);
}

function plot(label: string) {
  return screen.getByRole('img', { name: label }).querySelector<HTMLElement & {
    data: unknown[]; layout: unknown;
  }>('.js-plotly-plot');
}

function assertInvalidEdits(
  button: HTMLElement, defaults: Record<string, string | number>,
  invalid: ReadonlyArray<readonly [string, string | number]>,
) {
  for (const [label, value] of invalid) {
    expect(button).toBeEnabled();
    change(label, value);
    expect(button, label + '=' + value).toBeDisabled();
    fireEvent.click(button);
    if (label === 'Good-time intervals (s)') {
      expect(screen.getByLabelText(label)).toHaveValue(String(value));
    }
    change(label, defaults[label]);
  }
  expect(button).toBeEnabled();
}

const generation = capture.generation;
const recipe = generation.recipe;
const observationFields = {
  'Store observation as': '  ' + generation.output_name + '  ',
  'Duration (s)': recipe.duration,
  'Time bin (s)': recipe.dt,
  'Mean rate (counts/s)': recipe.mean_rate,
  'Red-noise fractional rms': recipe.red_rms,
  'Red-noise timescale (s)': recipe.red_timescale,
  'Oscillator fractional rms': recipe.qpo_rms,
  'Oscillator centroid (Hz)': recipe.qpo_frequency,
  'Latent oscillator FWHM (Hz)': recipe.qpo_fwhm,
  'PSD segment length (s)': recipe.segment_size,
  'Good-time intervals (s)': JSON.stringify(recipe.gti),
  'Observation seed': generation.seed,
};

const settings = capture.recovery;
const recoveryFields = {
  'Store recovery as': '  ' + settings.output_name + '  ',
  'Calibration trials': settings.calibration_trials,
  'Held-out null trials': settings.null_trials,
  'Trials per injection level': settings.injection_trials,
  'Injection rms levels': settings.injection_rms.join(', '),
  'Tail probability alpha': settings.alpha,
  'Localization tolerance (Hz)': settings.localization_tolerance_hz,
  'Recovery seed': settings.seed,
  'Minimum fit frequency (Hz)': settings.min_freq,
  'Maximum fit frequency (Hz)': settings.max_freq,
  'Maximum iterations': settings.max_iterations,
  'Deterministic starts': settings.starts,
};

it('validates simulator controls and generates the measured-rate model through a real worker', async () => {
  const listing = await simulatorApi.listObservations();
  expect(listing.success).toBe(true);
  const original = listing.data;
  expect(original?.some(item => item.name === 'damaged_m82_model' && !item.eligible)).toBe(true);
  mount();
  changeFields(observationFields);
  const submit = screen.getByRole('button', { name: /^Generate observation$/ });
  await waitFor(() => expect(submit).toBeEnabled());
  assertInvalidEdits(submit, observationFields, [
    ['Store observation as', ''], ['Store observation as', '../not-a-name'],
    ['Duration (s)', '0'], ['Duration (s)', 'NaN'], ['Duration (s)', '32.0001'],
    ['Time bin (s)', '0'], ['Time bin (s)', 'Infinity'],
    ['Mean rate (counts/s)', '0'], ['Mean rate (counts/s)', '-1'],
    ['Red-noise fractional rms', '-0.1'], ['Red-noise fractional rms', '1.01'],
    ['Red-noise timescale (s)', '0'], ['Oscillator fractional rms', '-0.1'],
    ['Oscillator fractional rms', '1.01'], ['Oscillator centroid (Hz)', '0'],
    ['Oscillator centroid (Hz)', '8'], ['Latent oscillator FWHM (Hz)', '0'],
    ['PSD segment length (s)', '0'], ['PSD segment length (s)', '7.99'],
    ['Observation seed', '-1'], ['Observation seed', '4294967296'], ['Observation seed', '1.5'],
  ]);
  change('Duration (s)', 16384.0625);
  expect(submit).toBeDisabled();
  expect(screen.getByLabelText('Duration (s)')).toHaveValue('16384.0625');
  expect(screen.getByLabelText('Time bin (s)')).toHaveValue('0.0625');
  change('Duration (s)', recipe.duration);
  assertInvalidEdits(submit, observationFields, [
    ...['[]', '0,,16', '0,16,', 'not an interval', '[[0,16],[8,24]]', '[[0,16],[24,33]]',
      '[[0.1,16]]', '[[0,4]]'].map(value => ['Good-time intervals (s)', value] as const),
  ]);
  change('Mean rate (counts/s)', 3000);
  expect(submit).toBeEnabled();
  const checkbox = screen.getByRole('checkbox', { name: 'Generate event list' });
  await userEvent.click(checkbox);
  expect(submit).toBeDisabled();
  change('Good-time intervals (s)', '[[0,16]]');
  expect(submit).toBeEnabled();
  change('Good-time intervals (s)', observationFields['Good-time intervals (s)']);
  expect(submit).toBeDisabled();
  await userEvent.click(checkbox);
  expect(submit).toBeEnabled();
  expect(screen.getByLabelText('Mean rate (counts/s)')).toHaveValue('3000');
  change('Mean rate (counts/s)', recipe.mean_rate);
  change('Good-time intervals (s)', '0,12\n16,32');
  await userEvent.click(checkbox);
  expect(submit).toBeEnabled();
  expect((await simulatorApi.listObservations()).data).toEqual(original);

  await userEvent.click(submit);
  expect(await screen.findByText('Recorded observation: ' + generation.output_name, {}, { timeout: 60000 })).toBeVisible();
  const observed = savedAnalyses()[OBSERVATION_ANALYSIS_LABEL].result as SimulatedObservationView;
  expect(observed.settings.requested).toEqual({
    output_name: generation.output_name, recipe: generation.recipe, seed: generation.seed,
  });
  const expectedObservation = structuredClone(capture.observation);
  if (process.platform === 'win32') {
    // The native direct Stingray Lightcurve regression independently verifies
    // this exact advisory and exact integral binary64 working-count values.
    expectedObservation.psd.data.warnings.unshift(
      "On Windows, the size of an integer is 32 bits. To avoid integer overflow, I'm converting the input array to float",
    );
  }
  compareObservationCapture(observed, expectedObservation, true);
  const changedObservation = structuredClone(observed);
  changedObservation.counts[0] += 1;
  expect(() => compareObservationCapture(changedObservation, expectedObservation, true)).toThrow();
  changedObservation.counts[0] = observed.counts[0];
  changedObservation.psd.data?.warnings.pop();
  expect(() => compareObservationCapture(changedObservation, expectedObservation, true)).toThrow();
  expect(observed.display.full_record_verified).toBe(true);
  expect(observed.native_outputs.events).not.toBeNull();
  const stored = await simulatorApi.getObservation(observed.name, observed.result_id);
  expect(stored.success).toBe(true);
  expect(stored.data).toEqual(observed);
  await waitFor(() => {
    expect(plot('Simulated light curve')?.data[0]).toMatchObject({ x: observed.time, y: observed.latent_rate });
    expect(plot('Simulated light curve')?.data[1]).toMatchObject({
      x: observed.time, y: observed.counts.map((value, i) => observed.observed_mask[i] ? value : null),
    });
    expect(plot('Simulated light curve')?.layout).toMatchObject({
      xaxis: { title: { text: 'Time (s)' } }, yaxis: { title: { text: 'Intrinsic rate (counts/s)' } },
      yaxis2: { title: { text: 'Observed counts/bin' } },
    });
    expect(plot('Generated power spectrum')?.data[0]).toMatchObject({
      x: observed.psd.data?.freq, y: observed.psd.data?.power,
    });
  });
}, 120_000);

async function ensureObservation() {
  // Keep the recovery regression executable by itself, using real recorded
  // simulator output rather than a preconstructed response or catalogue row.
  const existing = (await simulatorApi.listObservations()).data;
  if (!existing?.some(item => item.name === generation.output_name)) {
    const submitted = await simulatorApi.startGeneration(generation);
    if (!submitted.success || !submitted.data) throw new Error(submitted.message);
    const id = submitted.data.job_id;
    await waitFor(async () => {
      expect((await jobApi.getJob(id)).data?.status).toBe('completed');
    }, { timeout: 60000, interval: 250 });
  }
}

async function configureRecovery() {
  await userEvent.click(screen.getByRole('tab', { name: 'Injection recovery' }));
  const submit = screen.getByRole('button', { name: /^Run injection recovery$/ });
  expect(submit).toBeDisabled();
  const choose = await screen.findByRole('combobox', { name: 'Stored observation' });
  await waitFor(() => expect(choose).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(choose);
  expect(await screen.findByRole('option', { name: /^damaged_m82_model.*Invalid/i })).toHaveAttribute('aria-disabled', 'true');
  await userEvent.click(await screen.findByRole('option', { name: generation.output_name }));
  const source = (await simulatorApi.listObservations()).data?.find(item => item.name === generation.output_name);
  if (!source) throw new Error('Missing actual observation used for recovery');
  for (const warning of source.warnings) {
    expect(screen.getAllByText(warning).length).toBeGreaterThan(0);
  }
  changeFields(recoveryFields);
  await userEvent.click(screen.getByRole('button', { name: 'Fit and search controls' }));
  for (const parameter of RECOVERY_PARAMETERS) {
    const values = settings.parameters[parameter.name];
    change(parameter.label + ' starting value', values.value);
    change(parameter.label + ' lower bound', values.lower);
    change(parameter.label + ' upper bound', values.upper);
  }
  expect(submit).toBeEnabled();
  return submit;
}

it('recovers a real stored model with disjoint calibrated, held-out and injection groups and protects the result on cancellation', async () => {
  await ensureObservation();
  mount();
  const submit = await configureRecovery();
  assertInvalidEdits(submit, recoveryFields, [
    ['Calibration trials', '31'], ['Calibration trials', '2049'], ['Calibration trials', '32.5'],
    ['Held-out null trials', '31'], ['Trials per injection level', '31'], ['Trials per injection level', 'NaN'],
    ['Injection rms levels', ''], ['Injection rms levels', '0.1,,0.2'], ['Injection rms levels', '-0.1'],
    ['Injection rms levels', '1.01'], ['Injection rms levels', '0.1,NaN'],
    ['Injection rms levels', '0.1,0.2,0.3,0.4,0.5,0.6,0.7,0.8,0.9'],
    ['Tail probability alpha', '0'], ['Tail probability alpha', '1'], ['Tail probability alpha', '0.001'],
    ['Localization tolerance (Hz)', '-1'], ['Localization tolerance (Hz)', 'Infinity'],
    ['Recovery seed', '-1'], ['Recovery seed', '4294967296'], ['Recovery seed', '0.5'],
    ['Store recovery as', '../not-a-name'],
  ]);
  change('Calibration trials', 2048); change('Held-out null trials', 2048);
  change('Trials per injection level', 2048);
  expect(submit).toBeDisabled();
  expect(screen.getByLabelText('Calibration trials')).toHaveValue('2048');
  expect(screen.getByLabelText('Held-out null trials')).toHaveValue('2048');
  expect(screen.getByLabelText('Trials per injection level')).toHaveValue('2048');
  expect(screen.getByLabelText('Injection rms levels')).toHaveValue(recoveryFields['Injection rms levels']);
  changeFields(recoveryFields);
  change('Lorentzian peak height lower bound', .1);
  expect(submit).toBeDisabled();
  change('Lorentzian peak height lower bound', 0);
  change('Lorentzian FWHM (Hz) lower bound', .01);
  expect(submit).toBeDisabled();
  change('Lorentzian FWHM (Hz) lower bound', settings.parameters.lorentzian_fwhm.lower);
  change('Lorentzian centroid (Hz) lower bound', .25);
  expect(submit).toBeDisabled();
  change('Lorentzian centroid (Hz) lower bound', settings.parameters.lorentzian_frequency.lower);
  change('Deterministic starts', 1);
  expect(submit).toBeDisabled();
  const fixed = screen.getByRole('checkbox', { name: /Fix Lorentzian centroid/ });
  await userEvent.click(fixed);
  expect(submit).toBeEnabled();
  await userEvent.click(fixed);
  change('Deterministic starts', settings.starts);
  expect(submit).toBeEnabled();
  expect((await simulatorApi.listRecoveries()).data).toEqual([]);

  await userEvent.click(submit);
  expect(await screen.findByText('Recorded recovery: ' + settings.output_name, {}, { timeout: 90000 })).toBeVisible();
  const record = savedAnalyses()[RECOVERY_ANALYSIS_LABEL].result as InjectionRecoveryView;
  const observations = (await simulatorApi.listObservations()).data;
  const source = observations?.find(item => item.name === generation.output_name);
  expect(record.settings.requested).toEqual({
    ...Object.fromEntries(Object.entries(settings).filter(([key]) => key !== 'background')),
    observation_name: source?.name, expected_observation_id: source?.result_id,
  });
  compareRecoveryCapture(record, capture.outcome, true, { rendererReference: true });
  const changedRecovery = structuredClone(record);
  changedRecovery.trials.localized[0] = !record.trials.localized[0];
  expect(() => compareRecoveryCapture(changedRecovery, capture.outcome, true, { rendererReference: true })).toThrow();
  changedRecovery.trials.localized[0] = record.trials.localized[0];
  changedRecovery.trials.fitted_centroid_offset_hz[0] += 1e-4;
  expect(() => compareRecoveryCapture(changedRecovery, capture.outcome, true, { rendererReference: true })).toThrow();
  changedRecovery.trials.fitted_centroid_offset_hz[0] = record.trials.fitted_centroid_offset_hz[0];
  changedRecovery.metrics.heldout_null.interval[0] += 1e-15;
  expect(() => compareRecoveryCapture(changedRecovery, capture.outcome, true, { rendererReference: true })).toThrow();
  expect(record.display.full_record_verified).toBe(true);
  expect(record.parent_observation.result_id).toBe(source?.result_id);
  const stored = await simulatorApi.getRecovery(record.name, record.result_id);
  expect(stored.success).toBe(true);
  expect(stored.data).toEqual(record);
  expect(screen.getByText('128 requested trials')).toBeVisible();
  const summary = within(screen.getByRole('table', { name: 'Localized recovery summaries' }));
  expect(summary.getByText('32 / 32')).toBeVisible();
  expect(summary.getByText('0 / 32')).toBeVisible();
  await waitFor(() => expect(plot('Recovery fractions')?.layout).toMatchObject({
    yaxis: { title: { text: 'Conditional fraction' } },
  }));
  const release = await backend.reserveWorkerMemory();
  try {
    change('Store recovery as', 'm82_renderer_cancel');
    await userEvent.click(submit);
    const cancel = await screen.findByRole('button', { name: 'Cancel recovery' });
    await waitFor(() => expect(cancel).toBeEnabled());
    await userEvent.click(cancel);
    expect(await screen.findByText(/cancelled/i, {}, { timeout: 30000 })).toBeVisible();
    expect(savedAnalyses()[RECOVERY_ANALYSIS_LABEL].resultIdentity?.resultId).toBe(record.result_id);
    expect((await simulatorApi.listRecoveries()).data?.map(item => item.name)).toEqual([record.name]);
  } finally { release(); }

  change('Store recovery as', 'm82_renderer_fixed');
  await userEvent.click(fixed);
  change('Deterministic starts', 1);
  expect(submit).toBeEnabled();
  await userEvent.click(submit);
  expect(await screen.findByText('Recorded recovery: m82_renderer_fixed', {}, { timeout: 90000 })).toBeVisible();
  const fixedRecord = savedAnalyses()[RECOVERY_ANALYSIS_LABEL].result as InjectionRecoveryView;
  expect(fixedRecord.settings.requested).toEqual({
    ...Object.fromEntries(Object.entries(settings).filter(([key]) => key !== 'background')),
    output_name: 'm82_renderer_fixed', observation_name: source?.name, expected_observation_id: source?.result_id,
    starts: 1, parameters: { ...settings.parameters, lorentzian_frequency: { ...settings.parameters.lorentzian_frequency, fixed: true } },
  });
  // The actual native x64 producer converged at the feasible zero-height
  // boundary in held-out trial 37; the historical producer reported an
  // unknown paired fit. Verify its native ABI, locked versions and genuine
  // source/request before using the independently replayed captured product.
  const physicalX64 = process.platform === 'win32' && process.arch === 'x64';
  const fixedReference = physicalX64
    ? JSON.parse(execFileSync('python', ['-B', '-m', 'tests.rxte_simulator_reference'], {
        cwd: 'python-backend', encoding: 'utf8', input: JSON.stringify(fixedRecord.settings.requested),
      }))
    : capture.fixed_outcome;
  compareRecoveryCapture(fixedRecord, fixedReference, true, { rendererReference: true });
  expect(fixedRecord.display.full_record_verified).toBe(true);
  expect(fixedRecord.parent_observation.result_id).toBe(source?.result_id);
  const fixedStored = await simulatorApi.getRecovery(fixedRecord.name, fixedRecord.result_id);
  expect(fixedStored.success).toBe(true);
  expect(fixedStored.data).toEqual(fixedRecord);
  const heldout = screen.getByText('Held-out null false positives').closest('tr');
  if (!heldout) throw new Error('Missing held-out summary row');
  expect(within(heldout).getByText('4 / 32')).toBeVisible();
  if (physicalX64) {
    expect(screen.getByText('Complete recovery experiment')).toBeVisible();
    expect(within(heldout).getByText('0')).toBeVisible();
    expect(within(heldout).getByText('0.125000')).toBeVisible();
    expect(within(heldout).queryByText('Withheld: unknown outcomes')).toBeNull();
  } else {
    expect(screen.getByText('Qualified recovery experiment')).toBeVisible();
    expect(within(heldout).getByText('Withheld: unknown outcomes')).toBeVisible();
    expect(within(heldout).getByText('1')).toBeVisible();
  }
}, 180_000);

it.each([
  ['generation', 'duration', 32, 'Duration (s)', '32'],
  ['generation', 'generateEvents', 'true', 'Generate event list', null],
  ['recovery', 'calibrationTrials', 32, 'Calibration trials', '32'],
  ['recovery', 'selectedObservation', { name: generation.output_name }, 'Stored observation', generation.output_name],
  ['recovery', 'parameters', 'numeric nested start', 'Noise level starting value', '2'],
] as const)('preserves malformed %s %s=%j until explicit form repair against the actual workspace', async (
  operation, field, malformed, label, repaired,
) => {
  if (operation === 'recovery') await ensureObservation();
  const first = mount();
  if (operation === 'recovery') {
    await configureRecovery();
    change('Store recovery as', 'preserved-recovery');
  } else {
    await userEvent.click(screen.getByRole('tab', { name: 'Generate observation' }));
    changeFields(observationFields);
    change('Store observation as', 'preserved-observation');
  }
  const key = operation === 'generation' ? OBSERVATION_DRAFT_KEY : RECOVERY_DRAFT_KEY;
  const original = workspaceSession();
  const previous = original.fields[key] as Record<string, unknown>;
  const value = field === 'parameters' ? {
    ...(previous.parameters as Record<string, unknown>),
    noise: { ...(previous.parameters as Record<string, Record<string, unknown>>).noise, value: 2 },
  } : malformed;
  const restored = { ...previous, [field]: value };
  first.unmount();
  act(() => restoreWorkspaceSession({ ...original, fields: { ...original.fields, [key]: restored } }));
  mount();
  const submit = screen.getByRole('button', { name: operation === 'generation' ? /^Generate observation$/ : /^Run injection recovery$/ });
  expect(submit).toBeDisabled();
  expect(workspaceSession().fields[key]).toEqual(restored);
  if (field === 'generateEvents') {
    await userEvent.click(screen.getByRole('checkbox', { name: label }));
  } else if (field === 'selectedObservation') {
    const choose = await screen.findByRole('combobox', { name: label });
    await waitFor(() => expect(choose).not.toHaveAttribute('aria-disabled', 'true'));
    await userEvent.click(choose);
    await userEvent.click(await screen.findByRole('option', { name: repaired }));
  } else {
    if (field === 'parameters') await userEvent.click(screen.getByRole('button', { name: 'Fit and search controls' }));
    change(label, repaired!);
  }
  await waitFor(() => expect(submit).toBeEnabled());
  expect((workspaceSession().fields[key] as Record<string, unknown>)[field]).not.toEqual(value);
}, 60_000);
