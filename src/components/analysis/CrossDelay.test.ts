import { expect, it } from 'vitest';
import { delayTraces } from './CrossDelay';

const values = {
  freq: [1, 2, 3], cross_real: [2, -3, 5], cross_imag: [-4, 5, 6],
  model_real: [-1, 1, -1], model_imag: [1, -1, 1],
  residual_real: [3, -4, 6], residual_imag: [-5, 6, 5],
};

it.each(['real', 'imag'] as const)('plots signed %s values without mutating the recorded fit', part => {
  const traces = delayTraces(values, part);
  expect(traces).toMatchObject([
    { x: values.freq, y: values[`cross_${part}`], mode: 'markers' },
    { x: values.freq, y: values[`model_${part}`], mode: 'lines' },
    { x: values.freq, y: values[`residual_${part}`], visible: 'legendonly' },
  ]);
  expect((traces[1] as { y: number[] }).y).not.toBe(values[`model_${part}`]);
});
