import { expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { LightcurveSummary } from '@/api/lightcurveApi';
import type { PowerSpectrumData } from '@/api/spectrumApi';
import capture from '@/test/rxteObservationAverage.json';
import { spectrumSendTo } from '@/utils/sendTo';
import { Contributions, observationInputs } from './Observations';

// The response was calculated from disjoint RXTE M82 PI 12–14 selections.
const rows = capture.request.lightcurve_names.map((name, i) => ({ name, id: capture.request.expected_lightcurve_ids[i] }));
function catalogue(items: typeof capture.catalogue): LightcurveSummary[] {
  return items.map(({ time_range, ...row }) => ({ ...row, time_range: [time_range[0], time_range[1]] }));
}
const curves = catalogue(capture.catalogue);

it('retains the selected observation order and never binds a replacement with the same name', () => {
  expect(curves.map(curve => curve.name)).toEqual(['first', 'second']);
  const submitted = observationInputs(rows, curves);
  expect(submitted.ready).toBe(true);
  expect(submitted.params).toEqual({ lightcurve_names: ['second', 'first'], expected_lightcurve_ids: capture.request.expected_lightcurve_ids });
  expect(capture.result.inputs.map(input => input.result_id)).toEqual(submitted.params.expected_lightcurve_ids);
  const changed = observationInputs(rows, catalogue(capture.replacement));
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
  render(<Contributions result={capture.result as unknown as PowerSpectrumData} />);
  const second = screen.getByText('second · 4 segments · 16 s');
  const first = screen.getByText('first · 2 segments · 8 s');
  expect(second).toBeInTheDocument();
  expect(first).toBeInTheDocument();
  expect(second.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});
