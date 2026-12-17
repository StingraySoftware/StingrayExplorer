import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { OBSERVATION_DRAFT_KEY, RECOVERY_DRAFT_KEY } from '@/api/simulatorDraft';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import type { GenerateObservationRequest, InjectionRecoveryRequest, ObservationInput } from '@/types/simulator';
import SimulatorWorkbench from './SimulatorWorkbench';
import { jsonResponse, observationA, observationB, observationRecipe, recoveryParameters, response } from './simulatorTestFixtures';

const clients: QueryClient[] = [];
let catalog: ObservationInput[];
let generated: GenerateObservationRequest[];
let recovered: InjectionRecoveryRequest[];
let unexpectedRequests: string[];

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } }); clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}>
      <MemoryRouter><SimulatorWorkbench /></MemoryRouter>
    </BackendContext.Provider>
  </QueryClientProvider>);
}
function change(label: string, value: string) { fireEvent.change(screen.getByLabelText(label), { target: { value } }); }
async function selectObservation(name = observationA.name) {
  await userEvent.click(await screen.findByRole('combobox', { name: 'Stored observation' }));
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name}(?:\\s|$)`) }));
}
async function recoveryTab() { await userEvent.click(screen.getByRole('tab', { name: 'Injection recovery' })); }

beforeEach(() => {
  publishBackendEpoch(1, true); catalog = structuredClone([observationA, observationB]);
  generated = []; recovered = []; unexpectedRequests = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path === '/api/simulator/observations') return jsonResponse(response(catalog));
    if (path === '/api/simulator/generate') {
      generated.push(JSON.parse(String(options?.body)) as GenerateObservationRequest);
      return jsonResponse({ success: false, data: null, message: 'Controlled observation request received', error: null, warnings: [] });
    }
    if (path === '/api/simulator/recover') {
      recovered.push(JSON.parse(String(options?.body)) as InjectionRecoveryRequest);
      return jsonResponse({ success: false, data: null, message: 'Controlled recovery request received', error: null, warnings: [] });
    }
    unexpectedRequests.push(path); throw new Error(`Unexpected request: ${path}`);
  }));
});
afterEach(() => {
  expect(unexpectedRequests).toEqual([]); cleanup();
  for (const client of clients.splice(0)) client.clear();
  vi.unstubAllGlobals(); publishBackendEpoch(null, true);
});

describe('positive observation generation controls', () => {
  it('submits the complete declared recipe and event-list choice without fitting or sampling', async () => {
    mount();
    change('Store observation as', '  generated-case  '); change('Observation seed', '139');
    await userEvent.click(screen.getByRole('checkbox', { name: 'Generate event list' }));
    const submit = screen.getByRole('button', { name: /^Generate observation$/ });
    expect(submit).toBeEnabled(); await userEvent.click(submit);
    await waitFor(() => expect(generated).toHaveLength(1));
    expect(generated[0]).toEqual({ output_name: 'generated-case', recipe: { ...observationRecipe(), gti: null, generate_events: true }, seed: 139, background: true });
    expect(recovered).toHaveLength(0);
    await screen.findByText('Controlled observation request received');
  });

  it('refuses nonfinite, invalid physical and misaligned grid fields without silently repairing them', async () => {
    mount(); const submit = screen.getByRole('button', { name: /^Generate observation$/ });
    const defaults: Record<string, string> = {
      'Store observation as': 'valid-observation', 'Duration (s)': '64', 'Time bin (s)': '0.015625', 'Mean rate (counts/s)': '200',
      'Red-noise fractional rms': '0.1', 'Red-noise timescale (s)': '2', 'Oscillator fractional rms': '0.2',
      'Oscillator centroid (Hz)': '8', 'Latent oscillator FWHM (Hz)': '1', 'PSD segment length (s)': '8', 'Observation seed': '41',
    };
    const invalid = [
      ['Store observation as', ''], ['Store observation as', '../not-a-name'], ['Duration (s)', '0'], ['Duration (s)', 'NaN'],
      ['Duration (s)', '64.0001'], ['Time bin (s)', '0'], ['Time bin (s)', 'Infinity'], ['Mean rate (counts/s)', '0'],
      ['Mean rate (counts/s)', '-1'], ['Red-noise fractional rms', '-0.1'], ['Red-noise fractional rms', '1.01'],
      ['Red-noise timescale (s)', '0'], ['Oscillator fractional rms', '-0.1'], ['Oscillator fractional rms', '1.01'],
      ['Oscillator centroid (Hz)', '0'], ['Oscillator centroid (Hz)', '32'], ['Latent oscillator FWHM (Hz)', '0'],
      ['PSD segment length (s)', '0'], ['PSD segment length (s)', '7.99'], ['Observation seed', '-1'],
      ['Observation seed', '4294967296'], ['Observation seed', '1.5'],
    ];
    for (const [label, value] of invalid) {
      for (const [field, initial] of Object.entries(defaults)) change(field, initial);
      expect(submit).toBeEnabled(); change(label, value); expect(submit, `${label}=${value}`).toBeDisabled();
      fireEvent.click(submit); expect(generated).toHaveLength(0);
    }
  });

  it('enforces the grid-bin limit without changing the requested duration or time bin', async () => {
    mount(); change('Duration (s)', '4096.015625');
    const submit = screen.getByRole('button', { name: /^Generate observation$/ });
    expect(submit).toBeDisabled(); fireEvent.click(submit);
    expect(generated).toHaveLength(0);
    expect(screen.getByLabelText('Duration (s)')).toHaveValue('4096.015625');
    expect(screen.getByLabelText('Time bin (s)')).toHaveValue('0.015625');
  });

  it('checks the optional event-list photon budget independently of the counts-only path', async () => {
    mount(); change('Mean rate (counts/s)', '1300');
    const submit = screen.getByRole('button', { name: /^Generate observation$/ });
    expect(submit).toBeEnabled();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Generate event list' }));
    expect(submit).toBeDisabled(); fireEvent.click(submit); expect(generated).toHaveLength(0);
    await userEvent.click(screen.getByRole('checkbox', { name: 'Generate event list' }));
    expect(submit).toBeEnabled();
    expect(screen.getByLabelText('Mean rate (counts/s)')).toHaveValue('1300');
  });

  it('uses the declared GTI exposure for event admission while retaining the full hypothetical grid', async () => {
    mount(); change('Mean rate (counts/s)', '3000');
    await userEvent.click(screen.getByRole('checkbox', { name: 'Generate event list' }));
    const submit = screen.getByRole('button', { name: /^Generate observation$/ });
    expect(submit).toBeDisabled();
    change('Good-time intervals (s)', '[[0,16]]');
    expect(submit).toBeEnabled(); await userEvent.click(submit);
    await waitFor(() => expect(generated).toHaveLength(1));
    expect(generated[0].recipe).toMatchObject({ duration: 64, dt: 0.015625, mean_rate: 3000, gti: [[0, 16]], generate_events: true });
  });

  it('refuses malformed, overlapping, unaligned and too-short GTIs without dropping or merging entries', () => {
    mount(); const submit = screen.getByRole('button', { name: /^Generate observation$/ });
    for (const value of ['[]', '0,,16', '0,16,', 'not an interval', '[[0,16],[8,24]]', '[[0,16],[24,65]]', '[[0.1,16]]', '[[0,4]]']) {
      change('Good-time intervals (s)', ''); expect(submit).toBeEnabled();
      change('Good-time intervals (s)', value); expect(submit, value).toBeDisabled();
      fireEvent.click(submit); expect(generated).toHaveLength(0);
      expect(screen.getByLabelText('Good-time intervals (s)')).toHaveValue(value);
    }
    change('Good-time intervals (s)', '0,16\n24,64'); expect(submit).toBeEnabled();
  });
});

describe('observation-bound injection recovery controls', () => {
  it('requires an eligible immutable observation and preserves catalog refusal reasons', async () => {
    catalog.push({ ...observationA, name: 'historical-preview', result_id: 'historical-id', eligible: false, reason: 'The complete canonical observation is unavailable.' });
    mount(); await recoveryTab();
    const submit = screen.getByRole('button', { name: /^Run injection recovery$/ });
    expect(submit).toBeDisabled();
    await userEvent.click(await screen.findByRole('combobox', { name: 'Stored observation' }));
    expect(await screen.findByRole('option', { name: /historical-preview.*canonical observation/ })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}'); await selectObservation();
    expect(submit).toBeEnabled(); expect(recovered).toHaveLength(0);
    expect(screen.getByText('Stored observation advisory.')).toBeInTheDocument();
  });

  it('submits the exact stored parent ID and separate calibration, held-out and injection settings', async () => {
    mount(); await recoveryTab(); await selectObservation();
    change('Store recovery as', '  tested-recovery  '); change('Calibration trials', '64'); change('Held-out null trials', '32');
    change('Trials per injection level', '32'); change('Injection rms levels', '0.1, 0.25');
    change('Tail probability alpha', '0.05'); change('Localization tolerance (Hz)', '0.5'); change('Recovery seed', '42');
    await userEvent.click(screen.getByRole('button', { name: /^Run injection recovery$/ }));
    await waitFor(() => expect(recovered).toHaveLength(1));
    expect(recovered[0]).toEqual({
      observation_name: observationA.name, expected_observation_id: observationA.result_id, output_name: 'tested-recovery',
      calibration_trials: 64, null_trials: 32, injection_trials: 32, injection_rms: [0.1, 0.25], alpha: 0.05,
      localization_tolerance_hz: 0.5, min_freq: 2, max_freq: 16, parameters: recoveryParameters(),
      seed: 42, max_iterations: 500, starts: 3, background: true,
    });
    expect(recovered[0]).not.toHaveProperty('recipe'); expect(recovered[0]).not.toHaveProperty('priors');
    expect(generated).toHaveLength(0); await screen.findByText('Controlled recovery request received');
  });

  it.each([
    ['trial counts', [
      ['Calibration trials', '31'], ['Calibration trials', '2049'], ['Calibration trials', '32.5'], ['Held-out null trials', '31'],
      ['Trials per injection level', '31'], ['Trials per injection level', 'NaN'],
    ]],
    ['injection grids', [
      ['Injection rms levels', ''],
      ['Injection rms levels', '0.1,,0.2'], ['Injection rms levels', '-0.1'], ['Injection rms levels', '1.01'],
      ['Injection rms levels', '0.1,NaN'], ['Injection rms levels', '0.1,0.2,0.3,0.4,0.5,0.6,0.7,0.8,0.9'],
    ]],
    ['tail precision and localization', [
      ['Tail probability alpha', '0'], ['Tail probability alpha', '1'], ['Tail probability alpha', '0.001'],
      ['Localization tolerance (Hz)', '-1'], ['Localization tolerance (Hz)', 'Infinity'],
    ]],
    ['seeds and output names', [
      ['Recovery seed', '-1'],
      ['Recovery seed', '4294967296'], ['Recovery seed', '0.5'], ['Store recovery as', '../not-a-name'],
    ]],
  ] as const)('refuses invalid recovery %s', async (_group, invalid) => {
    mount(); await recoveryTab(); await selectObservation();
    const submit = screen.getByRole('button', { name: /^Run injection recovery$/ });
    const defaults: Record<string, string> = {
      'Store recovery as': 'valid-recovery', 'Calibration trials': '64', 'Held-out null trials': '32', 'Trials per injection level': '32',
      'Injection rms levels': '0.1, 0.25', 'Tail probability alpha': '0.05', 'Localization tolerance (Hz)': '', 'Recovery seed': '42',
    };
    for (const [label, value] of invalid) {
      for (const [field, initial] of Object.entries(defaults)) change(field, initial);
      expect(submit).toBeEnabled(); change(label, value); expect(submit, `${label}=${value}`).toBeDisabled();
      fireEvent.click(submit); expect(recovered).toHaveLength(0);
    }
  });

  it('rejects excessive recovery trajectory work without shrinking counts or injection levels', async () => {
    mount(); await recoveryTab(); await selectObservation();
    change('Calibration trials', '256'); change('Held-out null trials', '256'); change('Trials per injection level', '256');
    const submit = screen.getByRole('button', { name: /^Run injection recovery$/ });
    expect(submit).toBeDisabled(); fireEvent.click(submit); expect(recovered).toHaveLength(0);
    expect(screen.getByLabelText('Calibration trials')).toHaveValue('256');
    expect(screen.getByLabelText('Held-out null trials')).toHaveValue('256');
    expect(screen.getByLabelText('Trials per injection level')).toHaveValue('256');
    expect(screen.getByLabelText('Injection rms levels')).toHaveValue('0.1, 0.25');
  });

  it('enforces the zero-amplitude nesting boundary, Fourier resolution and searched-versus-fixed starts', async () => {
    mount(); await recoveryTab(); await selectObservation();
    await userEvent.click(screen.getByRole('button', { name: 'Fit and search controls' }));
    const submit = screen.getByRole('button', { name: /^Run injection recovery$/ });
    expect(submit).toBeEnabled();
    change('Lorentzian peak height lower bound', '0.1'); expect(submit).toBeDisabled();
    change('Lorentzian peak height lower bound', '0'); expect(submit).toBeEnabled();
    change('Lorentzian FWHM (Hz) lower bound', '0.01'); expect(submit).toBeDisabled();
    change('Lorentzian FWHM (Hz) lower bound', '0.125'); expect(submit).toBeEnabled();
    change('Lorentzian centroid (Hz) lower bound', '1'); expect(submit).toBeDisabled();
    change('Lorentzian centroid (Hz) lower bound', '4'); expect(submit).toBeEnabled();
    change('Deterministic starts', '1'); expect(submit).toBeDisabled();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Fix Lorentzian centroid (Hz)' }));
    expect(submit).toBeEnabled();
    await userEvent.click(submit); await waitFor(() => expect(recovered).toHaveLength(1));
    expect(recovered[0].starts).toBe(1); expect(recovered[0].parameters.lorentzian_frequency.fixed).toBe(true);
  });
});

it.each([
  ['generation', 'duration', 64, 'Duration (s)', '64'],
  ['generation', 'generateEvents', 'true', 'Generate event list', null],
  ['recovery', 'calibrationTrials', 64, 'Calibration trials', '64'],
  ['recovery', 'selectedObservation', { name: observationA.name }, 'Stored observation', observationA.name],
  ['recovery', 'parameters', 'numeric nested start', 'Noise level starting value', '2'],
] as const)('keeps malformed %s %s=%j preserved until explicit form repair', async (operation, field, malformed, label, repaired) => {
  const first = mount();
  if (operation === 'recovery') { await recoveryTab(); await selectObservation(); }
  else change('Store observation as', 'preserved-observation');
  const key = operation === 'generation' ? OBSERVATION_DRAFT_KEY : RECOVERY_DRAFT_KEY;
  const saved = workspaceSession(); const previous = saved.fields[key] as Record<string, unknown>;
  const value = field === 'parameters' ? { ...(previous.parameters as Record<string, unknown>), noise: { ...((previous.parameters as Record<string, unknown>).noise as Record<string, unknown>), value: 2 } } : malformed;
  const restored = { ...previous, [field]: value };
  first.unmount(); act(() => restoreWorkspaceSession({ ...saved, fields: { ...saved.fields, [key]: restored } }));
  expect(() => mount()).not.toThrow();
  const submit = await screen.findByRole('button', { name: operation === 'generation' ? /^Generate observation$/ : /^Run injection recovery$/ });
  expect(submit).toBeDisabled(); expect(workspaceSession().fields[key]).toEqual(restored);
  expect(generated).toHaveLength(0); expect(recovered).toHaveLength(0);
  if (field === 'generateEvents') await userEvent.click(screen.getByRole('checkbox', { name: label }));
  else if (field === 'selectedObservation') await selectObservation();
  else {
    if (field === 'parameters') await userEvent.click(screen.getByRole('button', { name: 'Fit and search controls' }));
    change(label, repaired!);
  }
  await waitFor(() => expect(submit).toBeEnabled());
  expect((workspaceSession().fields[key] as Record<string, unknown>)[field]).not.toEqual(value);
});
