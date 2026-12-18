import { expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { spectrumSendTo } from '@/utils/sendTo';
import { Contributions, observationInputs } from './Observations';

const rows = [{ name: 'b', id: 'later' }, { name: 'a', id: 'early' }];
const curves = rows.map(row => ({ name: row.name, result_id: row.id, n_bins: 32, dt: 1, time_range: [0, 32] as [number, number] }));

it('retains the selected observation order and never binds a replacement with the same name', () => {
  const submitted = observationInputs(rows, [...curves].reverse());
  expect(submitted.ready).toBe(true);
  expect(submitted.params).toEqual({ lightcurve_names: ['b', 'a'], expected_lightcurve_ids: ['later', 'early'] });
  const changed = observationInputs(rows, [curves[0], { ...curves[1], result_id: 'changed' }]);
  expect(changed.ready).toBe(false);
  expect(changed.missing).toEqual([rows[1]]);
  expect(changed.params).toEqual(submitted.params);
  const target = spectrumSendTo({ operation: 'averaged_power_spectrum', ...submitted.params },
    'averaged_power_spectrum', ['dynamical'], curves);
  expect(target?.actions).toEqual([]);
  expect(target?.unavailable[0].reason).toMatch(/single event list/);
});

it('blocks incomplete, duplicated or damaged observation drafts', () => {
  for (const draft of [[], [rows[1]], [rows[0], rows[0]], [null, rows[1]], [{ id: 1 }, rows[0]]]) {
    expect(observationInputs(draft, curves).ready).toBe(false);
  }
});

it('shows actual contributing exposure alongside the recorded result', () => {
  render(<Contributions result={{
    name: 'combined', power: [2], n_freq: 1, freq: [1], provenance: { input_source: { kind: 'lightcurve_collection' } },
    inputs: [{ name: 'b', n_segments: 2, exposure_s: 16 }, { name: 'a', n_segments: 5, exposure_s: 40 }],
  }} />);
  expect(screen.getByText('b · 2 segments · 16 s')).toBeInTheDocument();
  expect(screen.getByText('a · 5 segments · 40 s')).toBeInTheDocument();
});
