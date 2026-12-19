import { expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { phasePrecisionColumns, phasePrecisionRows } from '@/test/utilityPrecision';
import { NumericResultTable } from './UtilityResult';

it('renders original measured phase precision, tiny values and a signed zero without truncation', () => {
  expect(Math.abs(phasePrecisionRows[1].value)).toBeLessThan(1e-10);
  expect(Object.is(phasePrecisionRows[2].value, -0)).toBe(true);
  render(<NumericResultTable title="Measured phase precision" columns={phasePrecisionColumns} rows={phasePrecisionRows} />);
  expect(screen.getByText('Phase (rad)')).toBeVisible();
  expect(screen.getByText(phasePrecisionRows[0].value.toString())).toBeVisible();
  expect(screen.getByText(phasePrecisionRows[1].value.toString())).toBeVisible();
  expect(screen.getByText('-0')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Copy' })).toBeEnabled();
});
