import { expect, it } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import capture from '@/test/missionStatisticsWorkbench.json';
import StatisticalFunctionsPage from './index';

// The scientific submissions are exercised against the genuine routes in
// e2e/statistics.mission.test.tsx. These quick checks need no transport.
it('renders six linked and ready workbench tabs', () => {
  renderWithProviders(<StatisticalFunctionsPage />);
  const tabs = screen.getAllByRole('tab');
  expect(tabs.map(tab => tab.textContent)).toEqual([
    'Probability & trials', 'Power spectrum', 'Z-squared', 'Epoch folding',
    'Phase dispersion', 'Confidence & limits',
  ]);
  expect(tabs[0]).toHaveAttribute('aria-controls', 'statistics-panel-0');
  expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', 'statistics-tab-0');
  expect(screen.queryByText(/coming soon/i)).not.toBeInTheDocument();
});

it('refuses invalid PDM statistics and equal observed sample and phase-bin counts before submission', async () => {
  renderWithProviders(<StatisticalFunctionsPage />);
  await userEvent.click(screen.getByRole('tab', { name: 'Phase dispersion' }));
  const panel = screen.getByRole('tabpanel');
  const observed = within(panel).getByLabelText('Observed inverse PDM peak statistic');
  const submit = within(panel).getByRole('button', { name: 'Evaluate false-alarm probability' });
  fireEvent.change(observed, { target: { value: '1.1' } });
  expect(within(panel).getByText(/PDM statistic must be at most 1/)).toBeVisible();
  expect(submit).toBeDisabled();
  const measured = capture.cases.pdm_eval.request;
  fireEvent.change(observed, { target: { value: String(measured.statistic) } });
  fireEvent.change(within(panel).getByLabelText('Time-series samples'), { target: { value: String(measured.n_samples) } });
  fireEvent.change(within(panel).getByLabelText('Phase bins'), { target: { value: String(measured.n_samples) } });
  expect(within(panel).getAllByText(/samples must be greater than phase bins/i).length).toBeGreaterThan(0);
  expect(submit).toBeDisabled();
  fireEvent.change(within(panel).getByLabelText('Phase bins'), { target: { value: String(measured.n_phase_bins) } });
  expect(submit).toBeEnabled();
});
