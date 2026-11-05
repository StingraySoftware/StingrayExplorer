import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import type {
  ConfidenceLimitsResult,
  ModulationConversionResult,
  UpperLimitsResult,
} from '@/api/statisticsApi';

const apiMocks = vi.hoisted(() => ({
  confidenceLimits: vi.fn(),
  upperLimits: vi.fn(),
  convertModulation: vi.fn(),
}));

vi.mock('@/api/statisticsApi', () => ({ statisticsApi: apiMocks }));

import StatisticalFunctionsPage from './index';

const provenance = {
  operation: 'statistics.test',
  parameters: {},
  stingray_version: '2.3.2',
  public_api_calls: ['stingray.stats.test'],
};
const leahy = 'Leahy-normalized power';
const amplitudeUnit = 'fractional amplitude a in p(1 + a sin x)';
const fractionUnit = 'pulsed fraction 2a / (1 + a)';

function success<T>(data: T) {
  return { success: true, data, message: 'done', error: null };
}

const confidenceResult: ConfidenceLimitsResult = {
  calculation: 'power_confidence_limits',
  signal_power: 150, n: 8, confidence: 0.68, averaged: true,
  lower: 143.2, upper: 159.8, interval: 'central',
  units: { signal_power: leahy, limits: leahy }, warnings: [], provenance,
};

const upperResult: UpperLimitsResult = {
  calculation: 'power_upper_limits',
  measured_power: 40, n: 1, confidence: 0.99, averaged: false, counts: 30000,
  fft_corr: true, nyq_ratio: 0.4,
  power_upper_limit: 74.6, amplitude_upper_limit: 0.0812, pulsed_fraction_upper_limit: 0.150,
  units: {
    measured_power: leahy, power_upper_limit: leahy,
    amplitude_upper_limit: amplitudeUnit, pulsed_fraction_upper_limit: fractionUnit,
  },
  warnings: [], provenance,
};

const conversionResult: ModulationConversionResult = {
  calculation: 'modulation_conversion', quantity: 'pulsed_fraction', counts: 30000,
  amplitude: 0.1, pulsed_fraction: 0.1818, signal_power: 150,
  units: { amplitude: amplitudeUnit, pulsed_fraction: fractionUnit, signal_power: leahy },
  warnings: [], provenance,
};

async function replaceValue(element: HTMLElement, value: string): Promise<void> {
  await userEvent.clear(element);
  if (value !== '') await userEvent.type(element, value);
}

async function chooseSelect(label: string, option: string, scope: HTMLElement): Promise<void> {
  await userEvent.click(within(scope).getByLabelText(label));
  await userEvent.click(await screen.findByRole('option', { name: option }));
}

async function openLimits(): Promise<HTMLElement> {
  renderWithProviders(<StatisticalFunctionsPage />);
  await userEvent.click(screen.getByRole('tab', { name: 'Confidence & limits' }));
  return screen.getByRole('tabpanel');
}

describe('Confidence & limits workbench', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.confidenceLimits.mockResolvedValue(success(confidenceResult));
    apiMocks.upperLimits.mockResolvedValue(success(upperResult));
    apiMocks.convertModulation.mockResolvedValue(success(conversionResult));
  });

  it('binds the limit methods to their explicit routes', async () => {
    const { statisticsApi: actualApi } = await vi.importActual<
      typeof import('@/api/statisticsApi')
    >('@/api/statisticsApi');
    const { apiClient } = await vi.importActual<typeof import('@/api/client')>('@/api/client');
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({
      success: false, data: null, message: 'stub', error: null,
    });
    const confidence = { power: 1, n: 2, confidence: 0.9, averaged: false };
    const upper = { power: 1, n: 2, confidence: 0.9, averaged: true, fft_corr: false, nyq_ratio: 0 };
    const conversion = { quantity: 'amplitude' as const, value: 0.2 };
    await actualApi.confidenceLimits(confidence);
    await actualApi.upperLimits(upper);
    await actualApi.convertModulation(conversion);
    expect(post.mock.calls).toEqual([
      ['/api/utilities/statistics/limits/confidence', confidence],
      ['/api/utilities/statistics/limits/upper', upper],
      ['/api/utilities/statistics/limits/convert', conversion],
    ]);
  });

  it('computes central confidence limits for averaged powers', async () => {
    const panel = await openLimits();
    await replaceValue(within(panel).getByLabelText('Signal power'), '150');
    await replaceValue(within(panel).getAllByLabelText('Number of powers (n)')[0], '8');
    await replaceValue(within(panel).getAllByLabelText('Confidence')[0], '0.68');
    await chooseSelect('The n powers are', 'Averaged (an averaged spectrum)', panel);
    await userEvent.click(within(panel).getByRole('button', { name: 'Calculate limits' }));
    await waitFor(() =>
      expect(apiMocks.confidenceLimits).toHaveBeenCalledWith({
        power: 150, n: 8, confidence: 0.68, averaged: true,
      })
    );
    expect(await within(panel).findByText('143.2')).toBeInTheDocument();
    expect(within(panel).getByText('159.8')).toBeInTheDocument();
  });

  it('validates the confidence before calculating', async () => {
    const panel = await openLimits();
    await replaceValue(within(panel).getAllByLabelText('Confidence')[0], '1');
    expect(within(panel).getByRole('button', { name: 'Calculate limits' })).toBeDisabled();
  });

  it('sends upper-limit corrections and shows all three limits', async () => {
    const panel = await openLimits();
    await userEvent.click(within(panel).getByRole('button', { name: 'Upper limits' }));
    await replaceValue(within(panel).getByLabelText('Measured power'), '40');
    await replaceValue(within(panel).getAllByLabelText('Confidence')[1], '0.99');
    await replaceValue(within(panel).getByLabelText('Counts (optional)'), '30000');
    await userEvent.click(within(panel).getByLabelText('FFT bin response correction'));
    await replaceValue(within(panel).getByLabelText('Frequency / Nyquist'), '0.4');
    await userEvent.click(within(panel).getByRole('button', { name: 'Calculate upper limits' }));
    await waitFor(() =>
      expect(apiMocks.upperLimits).toHaveBeenCalledWith({
        power: 40, n: 1, confidence: 0.99, averaged: false, counts: 30000,
        fft_corr: true, nyq_ratio: 0.4,
      })
    );
    expect(await within(panel).findByText('74.6')).toBeInTheDocument();
    expect(within(panel).getByText('0.0812')).toBeInTheDocument();
    expect(within(panel).getByText('0.15')).toBeInTheDocument();
  });

  it('asks for counts before an amplitude limit and rejects a Nyquist ratio above 1', async () => {
    apiMocks.upperLimits.mockResolvedValueOnce(success({
      ...upperResult, counts: null, amplitude_upper_limit: null, pulsed_fraction_upper_limit: null,
    }));
    const panel = await openLimits();
    await userEvent.click(within(panel).getByRole('button', { name: 'Upper limits' }));
    await replaceValue(within(panel).getByLabelText('Frequency / Nyquist'), '1.5');
    expect(within(panel).getByRole('button', { name: 'Calculate upper limits' })).toBeDisabled();
    await replaceValue(within(panel).getByLabelText('Frequency / Nyquist'), '0');
    await userEvent.click(within(panel).getByRole('button', { name: 'Calculate upper limits' }));
    await waitFor(() => expect(apiMocks.upperLimits).toHaveBeenCalled());
    expect(apiMocks.upperLimits.mock.calls[0][0]).not.toHaveProperty('counts');
    expect(await within(panel).findAllByText('needs counts')).toHaveLength(2);
  });

  it('converts a pulsed fraction and needs counts for a signal power', async () => {
    const panel = await openLimits();
    await userEvent.click(within(panel).getByRole('button', { name: 'Convert modulation' }));
    await chooseSelect('Convert from', 'Signal power', panel);
    await replaceValue(within(panel).getByLabelText('Value'), '150');
    expect(within(panel).getByRole('button', { name: 'Convert' })).toBeDisabled();
    await chooseSelect('Convert from', 'Pulsed fraction', panel);
    await replaceValue(within(panel).getByLabelText('Value'), '0.1818');
    await replaceValue(within(panel).getByLabelText('Counts (needed for signal power)'), '30000');
    await userEvent.click(within(panel).getByRole('button', { name: 'Convert' }));
    await waitFor(() =>
      expect(apiMocks.convertModulation).toHaveBeenCalledWith({
        quantity: 'pulsed_fraction', value: 0.1818, counts: 30000,
      })
    );
    expect(await within(panel).findByText('150')).toBeInTheDocument();
  });
});
