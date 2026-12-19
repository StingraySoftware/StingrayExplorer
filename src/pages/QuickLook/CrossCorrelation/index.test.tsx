import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { openCorrelation, reopenCorrelation, verifyCurve } from '@/test/rxteCorrelationForms';
import CrossCorrelationPage from './index';

// e2e/energy-forms.mission.test.tsx checks live unfiltered requests,
// band overlaps, preview counts and the two-band request.
const page = <CrossCorrelationPage />;

describe('RXTE PCA M82 cross-correlation', () => {
  it('requires both input lists', () => {
    openCorrelation(page);
    expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  });

  it('plots the measured peak and the sign convention', async () => {
    await reopenCorrelation(page, 'cross');
    expect(screen.getByText(/time shift: -14.0000 s/)).toBeVisible();
    expect(screen.getByText(/Positive shift means the first list lags the second/)).toBeVisible();
    await verifyCurve('cross');
  });

  it('keeps the reason for an undefined variance without drawing an empty plot or shift', async () => {
    await reopenCorrelation(page, 'undefined');
    expect(screen.getByText(/The correlation contains NaN/)).toBeVisible();
    expect(screen.getByText(/negative noise-subtracted variance/)).toBeVisible();
    expect(screen.queryByText(/time shift:/)).toBeNull();
    expect(screen.getByText(/No finite correlation values/)).toBeVisible();
    expect(document.querySelector('.js-plotly-plot')).toBeNull();
  });
});
