import { parseNumber } from '@/utils/numbers';

export const defaults = {
  frequency: '1.25', step_hz: '0.0025', half_steps: '16', amplitude: '0.25',
  peak_phase: '0.125', trials: '32', seed: '1909',
};

export function restorePulseDraft(raw: typeof defaults) {
  const clean = { ...defaults };
  for (const field of Object.keys(defaults) as (keyof typeof defaults)[]) {
    clean[field] = typeof raw[field] === 'string' ? raw[field] : '';
  }
  return clean;
}

export function pulseSettings(draft: typeof defaults, count: number) {
  const frequency = parseNumber(draft.frequency);
  const step = parseNumber(draft.step_hz);
  const half = parseNumber(draft.half_steps);
  const amplitude = parseNumber(draft.amplitude);
  const phase = parseNumber(draft.peak_phase);
  const trials = parseNumber(draft.trials);
  const seed = parseNumber(draft.seed);
  if (frequency === null || step === null || step <= 0 ||
      half === null || !Number.isInteger(half) || half < 1 || half > 256)
    return { error: 'Enter a positive step and 1–256 whole steps on each side.' };
  const lower = frequency - step * half;
  const upper = frequency + step * half;
  if (lower < 1e-12 || upper > 1e6) return { error: 'Keep the grid within 1e-12 to 1e6 Hz.' };
  let previous = lower;
  for (let i = 1 - half; i <= half; i++) {
    const next = frequency + step * i;
    if (next <= previous) return { error: 'Increase the step to separate the trial frequencies.' };
    previous = next;
  }
  if (amplitude === null || amplitude < 0 || amplitude > 1 || phase === null || phase < 0 || phase >= 1)
    return { error: 'Use an amplitude of 0–1 and a peak phase from 0 up to, but excluding, 1.' };
  if (trials === null || !Number.isInteger(trials) || trials < 2 || trials > 256)
    return { error: 'Use 2–256 whole trials.' };
  if (seed === null || !Number.isInteger(seed) || seed < 0 || seed > 4294967295)
    return { error: 'Enter a whole seed from 0 to 4,294,967,295.' };
  if (count < 2 || count > 1000000) return { error: 'Choose a list of 2–1,000,000 arrivals.' };
  if ((2 * trials + 1) * (2 * half + 1) * count > 100000000)
    return { error: 'Reduce trials, grid size or input to at most 100 million event evaluations.' };
  return {
    settings: { frequency, step_hz: step, half_steps: half, amplitude, peak_phase: phase, trials, seed },
    range: `${2 * half + 1} frequencies from ${lower} to ${upper} Hz`,
  };
}
