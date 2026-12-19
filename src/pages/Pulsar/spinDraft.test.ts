import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { PULSAR_DEFAULTS, PULSAR_DRAFT_KEYS, usePulsarDraft } from '@/api/pulsarDraft';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { pulsarInputs } from './validation';
import observed from '@/test/nustarPulsarUnderflow.json';

const measured = {
  name: observed.search.source_event_list.name,
  dataset_id: observed.search.source_event_list.result_id,
  time_range: [null, null] as [null, null],
  n_events: observed.search.input_snapshot.event_count,
  gti_count: observed.search.input_snapshot.gti_count,
};

afterEach(() => {
  cleanup();
  restoreWorkspaceSession({ version: 1, fields: {} });
});

it('keeps constant frequency for older drafts and preserves explicitly invalid derivatives', () => {
  const key = PULSAR_DRAFT_KEYS.fold;
  const legacy: Record<string, unknown> = { ...PULSAR_DEFAULTS.fold };
  delete legacy.fdot;
  delete legacy.fddot;
  restoreWorkspaceSession({ version: 1, fields: { [key]: legacy } });
  const { result } = renderHook(() => usePulsarDraft('fold'));
  const parsed = () => pulsarInputs('fold', result.current, undefined);
  expect(parsed().request).toMatchObject({ frequency: 1 });
  expect(parsed().request).not.toHaveProperty('fdot');
  expect(workspaceSession().fields[key]).toEqual(legacy);
  for (const bad of ['', 'NaN', '1e-500', '1e900', '0x10']) {
    act(() => result.current.update('fdot', bad));
    expect(parsed().request).toBeNull();
    expect(result.current.text('fdot')).toBe(bad);
  }
  act(() => result.current.update('fdot', '-2e-6'));
  act(() => result.current.update('fddot', '3e-9'));
  expect(parsed().request).toMatchObject({ fdot: -2e-6, fddot: 3e-9 });
});

it('requires explicit calibration, validates the requested work and retains the unsent seed', () => {
  const { result } = renderHook(() => usePulsarDraft('search'));
  const parsed = () => pulsarInputs('search', result.current, measured);
  expect(parsed().request).not.toHaveProperty('calibration');
  act(() => result.current.update('frequencyCount', '2000'));
  act(() => result.current.update('calibration', 'poisson'));
  expect(parsed().error).toMatch(/calibration work budget/);
  act(() => result.current.update('frequencyCount', '5'));
  act(() => result.current.update('seed', '186'));
  expect(parsed().request).toMatchObject({ calibration: { seed: 186, simulations: 99, null_model: 'conditional_homogeneous_poisson' } });
  act(() => result.current.update('seed', '-1'));
  expect(parsed().request).toBeNull();
  act(() => result.current.update('calibration', 'off'));
  expect(parsed().request).not.toHaveProperty('calibration');
  expect(result.current.text('seed')).toBe('-1');
});

it('applies refinement only to the unbinned search and preserves the original grid', () => {
  const { result } = renderHook(() => usePulsarDraft('search'));
  const parsed = () => pulsarInputs('search', result.current, undefined);
  act(() => result.current.update('method', 'z2_n'));
  act(() => result.current.update('refinePeak', 'on'));
  expect(parsed().request).toMatchObject({ refine_peak: true, frequency_count: 101, method: 'z2_n' });
  act(() => result.current.update('method', 'epoch_folding'));
  expect(parsed().request).not.toHaveProperty('refine_peak');
  expect(result.current.text('refinePeak')).toBe('on');
});

it('keeps arrival measurement opt-in for old phaseogram drafts', () => {
  const older: Record<string, unknown> = { ...PULSAR_DEFAULTS.phaseogram };
  delete older.measureArrivals;
  restoreWorkspaceSession({ version: 1, fields: { [PULSAR_DRAFT_KEYS.phaseogram]: older } });
  const { result } = renderHook(() => usePulsarDraft('phaseogram'));
  const parsed = () => pulsarInputs('phaseogram', result.current, undefined);
  expect(parsed().request).not.toHaveProperty('measure_arrivals');
  act(() => result.current.update('measureArrivals', 'on'));
  expect(parsed().request).toMatchObject({ measure_arrivals: true });
});

it('charges every H-test harmonic to both budgets and omits the fixed-order fit', () => {
  const { result } = renderHook(() => usePulsarDraft('search'));
  const parsed = () => pulsarInputs('search', result.current, measured);
  act(() => result.current.update('method', 'h_test'));
  act(() => result.current.update('refinePeak', 'on'));
  act(() => result.current.update('frequencyCount', '300'));
  act(() => result.current.update('nharm', '4'));
  act(() => result.current.update('calibration', 'poisson'));
  expect(parsed().request).toMatchObject({ method: 'h_test', nharm: 4 });
  expect(parsed().request).not.toHaveProperty('refine_peak');
  act(() => result.current.update('nharm', '5'));
  expect(parsed().error).toMatch(/calibration work budget/);
  act(() => result.current.update('frequencyCount', '8192'));
  act(() => result.current.update('nharm', '16'));
  expect(parsed().error).toMatch(/event-frequency work budget/);
});

it('retains the checked spin model for bin edits and detaches it for source or timing edits', () => {
  const { result } = renderHook(() => usePulsarDraft('fold'));
  const parsed = () => pulsarInputs('fold', result.current, undefined);
  const model = 'UNITS TDB\nTIMEREF SOURCE\nEPHEM DE440\nPEPOCH 58000\nF0 1';
  for (const field of ['frequency', 'fdot', 'fddot', 'referenceTime', 'selectedSource'] as const) {
    act(() => result.current.update('spinEphemeris', model));
    act(() => result.current.update('nbin', '16'));
    expect(parsed().request).toMatchObject({ spin_ephemeris: model, nbin: 16 });
    act(() => result.current.update(field, '2'));
    expect(parsed().request).not.toHaveProperty('spin_ephemeris');
  }
});
