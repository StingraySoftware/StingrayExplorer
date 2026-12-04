import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
vi.mock('./client', () => ({
  apiClient: { post: (...args: unknown[]) => post(...args) },
}));

import { varenergyApi } from './varenergyApi';
import { correlationApi } from './correlationApi';
import { deadtimeApi } from './deadtimeApi';

const VARENERGY = {
  event_list_name: 'obs',
  bin_time: 0.1,
  segment_size: 8,
  freq_min: 0.1,
  freq_max: 1,
  energy_min: 0.5,
  energy_max: 10,
};

const CALLS: Array<[string, string, (output?: { output_name?: string }) => Promise<unknown>]> = [
  ['rms', '/api/varenergy/rms-spectrum', (o) => varenergyApi.rmsSpectrum({ ...VARENERGY, ...o })],
  ['lag', '/api/varenergy/lag-spectrum', (o) => varenergyApi.lagSpectrum({ ...VARENERGY, ...o })],
  ['excess', '/api/varenergy/excess-variance', (o) => varenergyApi.excessVariance({ ...VARENERGY, ...o })],
  ['variable', '/api/varenergy/variable-energy-spectrum', (o) => varenergyApi.variableEnergySpectrum({ ...VARENERGY, ...o })],
  ['covariance', '/api/varenergy/covariance-spectrum', (o) => varenergyApi.covarianceSpectrum({ ...VARENERGY, ...o })],
  ['avg covariance', '/api/varenergy/avg-covariance-spectrum', (o) => varenergyApi.avgCovarianceSpectrum({ ...VARENERGY, ...o })],
  ['auto', '/api/correlation/auto-correlation', (o) => correlationApi.autoCorrelation({ event_list_name: 'obs', dt: 0.1, ...o })],
  ['cross', '/api/correlation/cross-correlation', (o) => correlationApi.crossCorrelation({
    event_list_1_name: 'a', event_list_2_name: 'b', dt: 0.1, ...o,
  })],
  ['pds', '/api/deadtime/pds-correction', (o) => deadtimeApi.pdsCorrection({
    event_list_name: 'obs', dt: 0.001, segment_size: 20, dead_time: 0.0025, ...o,
  })],
  ['colours', '/api/varenergy/color-evolution', (o) => varenergyApi.colorEvolution({
    event_list_name: 'obs', color1_soft: [0.5, 2], color1_hard: [2, 4], intensity_band: [0.5, 10], ...o,
  })],
  ['fad', '/api/deadtime/fad-correction', (o) => deadtimeApi.fadCorrection({
    event_list_1_name: 'a', event_list_2_name: 'b', dt: 0.001, segment_size: 8, ...o,
  })],
];

describe('stored-result output names in analysis requests', () => {
  beforeEach(() => {
    post.mockReset();
    post.mockResolvedValue({ success: true, data: null, message: '', error: null });
  });

  it.each(CALLS)('%s sends output_name only when one is given', async (_label, path, call) => {
    await call();
    expect(post).toHaveBeenLastCalledWith(path, expect.any(Object));
    expect(post.mock.lastCall?.[1]).not.toHaveProperty('output_name');

    await call({ output_name: 'kept result' });
    expect(post).toHaveBeenLastCalledWith(path, expect.objectContaining({ output_name: 'kept result' }));
  });
});
