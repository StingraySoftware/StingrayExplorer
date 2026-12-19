import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import ShiftChip from './ShiftChip';

it('retains the signed RXTE PCA one-bin shift and omits the ambiguous peak', () => {
  // tests.test_rxte_fine_shift checks the saved desktop value against Stingray
  // and a direct sum. The two longer-window results are verified in
  // tests.test_rxte_correlation (PI <64 vs >=64 and PI 25 vs 26).
  const { rerender } = render(<ShiftChip shift={-3.0517578125e-05} />);
  expect(screen.getByText('time shift: -0.000030517578125 s')).toBeInTheDocument();
  rerender(<ShiftChip shift={-11.875} />);
  expect(screen.getByText('time shift: -11.8750 s')).toBeInTheDocument();
  rerender(<ShiftChip shift={null} />);
  expect(screen.queryByText(/time shift:/)).not.toBeInTheDocument();
});
