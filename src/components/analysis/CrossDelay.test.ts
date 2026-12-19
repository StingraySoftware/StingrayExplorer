import { expect, it } from 'vitest';
import { delayTraces } from './CrossDelay';

import { traces as values } from '@/test/rxteSpectrumViews.json';

it.each(['real', 'imag'] as const)('plots signed %s values without mutating the recorded fit', part => {
  for (const column of [values[`cross_${part}`], values[`model_${part}`], values[`residual_${part}`]]) {
    expect(Math.min(...column)).toBeLessThan(0);
    expect(Math.max(...column)).toBeGreaterThan(0);
  }
  const traces = delayTraces(values, part);
  expect(traces).toMatchObject([
    { x: values.freq, y: values[`cross_${part}`], mode: 'markers' },
    { x: values.freq, y: values[`model_${part}`], mode: 'lines' },
    { x: values.freq, y: values[`residual_${part}`], visible: 'legendonly' },
  ]);
  expect((traces[1] as { y: number[] }).y).not.toBe(values[`model_${part}`]);
});
