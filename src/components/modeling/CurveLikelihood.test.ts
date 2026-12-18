import { expect, it } from 'vitest';
import { kernelParameters } from './CurveLikelihood';

it('keeps unsent kernel edits outside the Poisson request', () => {
  expect(kernelParameters('poisson', '10', '3')).toEqual({ method: 'poisson' });
  expect(kernelParameters('ou', '10', '3')).toEqual({ method: 'ou', stationary_rms: 10, correlation_time: 3 });
});

it('blocks unsupported saved methods and invalid kernel parameters', () => {
  expect(kernelParameters('unknown', '1', '1')).toBeNull();
  for (const value of ['0', '-1', '', 'Infinity', '1x']) {
    expect(kernelParameters('ou', value, '1')).toBeNull();
    expect(kernelParameters('ou', '1', value)).toBeNull();
  }
});
