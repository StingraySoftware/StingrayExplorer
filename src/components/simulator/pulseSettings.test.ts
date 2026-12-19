import { expect, it } from 'vitest';
import rxte from '@/test/rxteEventCatalog.json';
import { defaults, pulseSettings, restorePulseDraft } from './pulseSettings';

const m82 = rxte.original.find(list => list.name === 'm82')!;

it('restores the RXTE M82 trial grid and preserves the seed for replay', () => {
  const request = pulseSettings(restorePulseDraft(defaults), m82.n_events);
  expect(request.settings).toEqual({
    frequency: 1.25, step_hz: 0.0025, half_steps: 16, amplitude: 0.25,
    peak_phase: 0.125, trials: 32, seed: 1909,
  });
  expect(request.range).toBe('33 frequencies from 1.21 to 1.29 Hz');
});

it('blocks incomplete, over-budget or indistinguishable M82 search steps', () => {
  for (const change of [
    { half_steps: '256', trials: '256' }, { step_hz: '1e-18' }, { amplitude: '1.1' },
    { peak_phase: '1' }, { trials: '2.5' }, { seed: '' }, { frequency: '0.04' },
  ]) {
    const draft = restorePulseDraft({ ...defaults, ...change });
    expect(pulseSettings(draft, m82.n_events).error).toBeTruthy();
  }
});
