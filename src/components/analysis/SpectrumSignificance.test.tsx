import { screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { savedDiagnostics } from '@/api/diagnosticResults';
import { reopenAveragedPower } from '@/test/rxtePowerForms';
import capture from '@/test/rxtePower.json';

// Peak selection, annotations, solver failures, late results and catalogue
// availability use the live backend in e2e/single-power.mission.test.tsx.
it('restores the measured RXTE limit exclusively on the matching parent', () => {
  const openChild = reopenAveragedPower('modulation-upper-limit');
  const original = savedDiagnostics();
  expect(Object.values(original)).toHaveLength(1);
  expect(Object.values(original)[0]).toMatchObject({
    stale: true, result: { parentResultId: capture.averaged.result_id, data: capture['modulation-upper-limit'] },
  });
  const limit = screen.getByLabelText('Modulation upper limit result');
  expect(limit).toHaveTextContent('Amplitude < 0.185, pulsed fraction < 31.3 % (95 % confidence)');
  expect(limit).toHaveTextContent('3.74 (Leahy) at 0.375 Hz, M = 12');
  expect(limit).toHaveTextContent('frac powers were converted to Leahy');
  expect(screen.getByRole('button', { name: 'Compute upper limit' })).toBeDisabled();
  openChild();
  expect(screen.queryByLabelText('Modulation upper limit result')).toBeNull();
  expect(screen.getByRole('button', { name: 'Find significant powers' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Compute upper limit' })).toBeDisabled();
  expect(savedDiagnostics()).toEqual(original);
});
