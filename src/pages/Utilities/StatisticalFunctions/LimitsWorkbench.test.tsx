import { expect, it } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import capture from '@/test/missionStatisticsWorkbench.json';
import StatisticalFunctionsPage from './index';

it('validates confidence, Nyquist response and counts before requesting measured limits', async () => {
  renderWithProviders(<StatisticalFunctionsPage />);
  await userEvent.click(screen.getByRole('tab', { name: 'Confidence & limits' }));
  const panel = screen.getByRole('tabpanel');
  const change = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } });
  change(within(panel).getAllByLabelText('Confidence')[0], '1');
  expect(within(panel).getByRole('button', { name: 'Calculate limits' })).toBeDisabled();
  change(within(panel).getAllByLabelText('Confidence')[0], '0.68');
  expect(within(panel).getByRole('button', { name: 'Calculate limits' })).toBeEnabled();
  await userEvent.click(within(panel).getByRole('button', { name: 'Upper limits' }));
  change(within(panel).getByLabelText('Frequency / Nyquist'), '1.5');
  expect(within(panel).getByRole('button', { name: 'Calculate upper limits' })).toBeDisabled();
  change(within(panel).getByLabelText('Frequency / Nyquist'), String(capture.cases.upper.request.nyq_ratio));
  expect(within(panel).getByRole('button', { name: 'Calculate upper limits' })).toBeEnabled();
  await userEvent.click(within(panel).getByRole('button', { name: 'Convert modulation' }));
  await userEvent.click(within(panel).getByLabelText('Convert from'));
  await userEvent.click(await screen.findByRole('option', { name: 'Signal power' }));
  change(within(panel).getByLabelText('Value'), String(capture.cases.conversion.data.signal_power));
  expect(within(panel).getByRole('button', { name: 'Convert' })).toBeDisabled();
  change(within(panel).getByLabelText('Counts (needed for signal power)'), String(capture.cases.conversion.request.counts));
  expect(within(panel).getByRole('button', { name: 'Convert' })).toBeEnabled();
});
