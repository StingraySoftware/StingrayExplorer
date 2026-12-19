import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { savedAnalyses } from '@/api/projectResults';
import { chooseVariance, openCorrelation, reopenCorrelation, verifyCurve } from '@/test/rxteCorrelationForms';
import capture from '@/test/rxteCorrelations.json';
import AutoCorrelationPage from './index';

// Submission at 50 ms, the clock warning and named 100 ms run are
// exercised over HTTP in e2e/energy-forms.mission.test.tsx.
const page = <AutoCorrelationPage />;

describe('RXTE PCA M82 autocorrelation', () => {
  it('requires an event list', () => {
    openCorrelation(page);
    expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  });

  it('keeps the original counts-squared label and array after an edit', async () => {
    await reopenCorrelation(page, 'auto');
    const before = savedAnalyses()['Auto Correlation'];
    await verifyCurve('auto');
    await chooseVariance();
    expect(screen.getByText(/Inputs have changed since this result/)).toBeVisible();
    await verifyCurve('auto');
    expect(savedAnalyses()['Auto Correlation']).toEqual(before);
  });

  it('explains why measured variance-normalized peaks can exceed unity', async () => {
    await reopenCorrelation(page, 'normalized');
    expect(Math.max(...capture.normalized.data.corr)).toBeCloseTo(13.712518044159099, 10);
    await verifyCurve('normalized');
    expect(screen.getByText(/can exceed one/)).toBeVisible();
    expect(screen.queryByText(/roughly \[-1, 1\]/)).toBeNull();
  });
});
