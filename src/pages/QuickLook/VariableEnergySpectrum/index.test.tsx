import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { checkEnergyPlot, openEnergyForm, reopenEnergyForm } from '@/test/rxteEnergyForms';
import capture from '@/test/rxteVariable.json';
import VariableEnergySpectrumPage from './index';

const page = <VariableEnergySpectrumPage />;
const reopen = (key: 'default' | 'sparse' | 'empty', changes: Record<string, number> = {}) =>
  reopenEnergyForm(page, 'Variable Energy Spectrum', 'variable_energy_spectrum', capture.events, capture[key], changes);

describe('RXTE M82 variable energy spectrum', () => {
  it('requires an observation', () => {
    openEnergyForm(page, capture.events);
    expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  });

  it('shows true counts, fractional rms and lags with the measured uncertainties', async () => {
    await reopen('default');
    const { energy, counts, rms, lag } = capture.default.data;
    await checkEnergyPlot(0, 'Counts (ct)', energy, counts.spectrum, counts.error, true);
    await checkEnergyPlot(1, 'Fractional rms', energy, rms.spectrum, rms.error);
    await checkEnergyPlot(2, 'Lag (s)', energy, lag.spectrum, lag.error);
    expect(screen.getByText('The reference band affects only the lag panel.')).toBeInTheDocument();
    expect(screen.getByText(/below the Poisson noise level/)).toBeInTheDocument();
  });

  it('keeps both zero counts and a single finite lag when rms is unavailable', async () => {
    await reopen('sparse', { 'E min': 106, 'E max': 110 });
    const { energy, counts, lag } = capture.sparse.data;
    expect(counts.spectrum).toEqual([3, 0, 9, 0, 6]);
    await checkEnergyPlot(0, 'Counts (ct)', energy, counts.spectrum, counts.error, true);
    expect(screen.getByText(/No finite fractional rms values/)).toBeInTheDocument();
    await checkEnergyPlot(1, 'Lag (s)', energy, lag.spectrum, lag.error);
    expect(document.querySelectorAll('.js-plotly-plot')).toHaveLength(2);
  });

  it('plots five zero counts and explains both missing Fourier panels', async () => {
    await reopen('empty', { 'E max': 1.1 });
    const { energy, counts } = capture.empty.data;
    expect(counts.spectrum).toEqual([0, 0, 0, 0, 0]);
    await checkEnergyPlot(0, 'Counts (ct)', energy, counts.spectrum, counts.error, true);
    expect(screen.getByText(/No finite fractional rms values/)).toBeInTheDocument();
    expect(screen.getByText(/No finite lag values/)).toBeInTheDocument();
    expect(document.querySelectorAll('.js-plotly-plot')).toHaveLength(1);
  });
});
