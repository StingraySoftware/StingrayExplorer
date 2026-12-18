import { expect, it } from 'vitest';
import { correctionOptions } from './correctionOptions';

const draft = { minimum: '0.9', source: 'curve', scale: '0.25', smoothing: '1e5', asymmetry: '.01', iterations: '10' };

it('only sends the parameters of the active correction', () => {
  expect(correctionOptions('trim', draft).params).toEqual({});
  expect(correctionOptions('exposure', draft).params).toEqual({ min_exposure: 0.9 });
  expect(correctionOptions('baseline', draft).params).toEqual({ smoothing: 100000, asymmetry: 0.01, iterations: 10 });
  expect(correctionOptions('subtract_background', draft).params).toEqual({ background_scale: 0.25 });
  expect(correctionOptions('subtract_background', { ...draft, source: 'columns', scale: '' }))
    .toMatchObject({ valid: true, paired: false, params: {} });
});

it('bounds exposure and rejects unknown background modes and invalid scales', () => {
  for (const minimum of ['0', '1']) expect(correctionOptions('exposure', { ...draft, minimum }).valid).toBe(true);
  for (const minimum of ['-1', '1.00001', '']) expect(correctionOptions('exposure', { ...draft, minimum }).valid).toBe(false);
  for (const invalid of [{ scale: '0' }, { scale: 'NaN' }, { source: 'invalid' }]) {
    expect(correctionOptions('subtract_background', { ...draft, ...invalid }).valid).toBe(false);
  }
});

it('checks baseline limits without blocking unrelated operations', () => {
  for (const invalid of [{ smoothing: '2e9' }, { asymmetry: '1' }, { asymmetry: '0' }, { iterations: '1.5' }, { iterations: '101' }]) {
    const edited = { ...draft, ...invalid };
    expect(correctionOptions('baseline', edited).valid).toBe(false);
    expect(correctionOptions('join', edited).valid).toBe(true);
  }
});
