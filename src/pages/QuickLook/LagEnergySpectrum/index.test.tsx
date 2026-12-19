import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { checkEnergyPlot, openEnergyForm, reopenEnergyForm, selectM82 } from '@/test/rxteEnergyForms';
import { savedAnalyses } from '@/api/projectResults';
import capture from '@/test/rxteLag.json';
import LagEnergySpectrumPage from './index';

// tests.test_rxte_lag_views checks the API arrays against the measured RXTE
// photons. The real form submissions run in e2e/energy-forms.mission.test.tsx.
const page = <LagEnergySpectrumPage />;
const reopen = (key: 'default' | 'reference' | 'empty', changes: Record<string, number> = {}) =>
  reopenEnergyForm(page, 'Lag-Energy Spectrum', 'lag_energy_spectrum', capture.events, capture[key], changes);

describe('RXTE M82 lag spectrum', () => {
  it('requires an observation', () => {
    openEnergyForm(page, capture.events);
    expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
  });

  it('requires both edges of an explicit reference band', async () => {
    openEnergyForm(page, capture.events);
    await selectM82();
    const button = screen.getByRole('button', { name: 'Compute' });
    expect(button).toBeEnabled();
    await userEvent.type(screen.getByLabelText('Ref min (keV)'), '2');
    expect(button).toBeDisabled();
    await userEvent.type(screen.getByLabelText('Ref max (keV)'), '4');
    expect(button).toBeEnabled();
  });

  it('marks a partial reference edit without relabelling the original spectrum', async () => {
    await reopen('default');
    const before = savedAnalyses()['Lag-Energy Spectrum'];
    const field = screen.getByLabelText('Ref min (keV)');
    await userEvent.type(field, '2');
    expect(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
    expect(screen.getByText(/Inputs have changed/)).toBeInTheDocument();
    expect(savedAnalyses()['Lag-Energy Spectrum']).toEqual(before);
    await userEvent.clear(field);
    expect(screen.queryByText(/Inputs have changed/)).not.toBeInTheDocument();
    expect(savedAnalyses()['Lag-Energy Spectrum']).toEqual(before);
  });

  it('shows all five measured delays using the default reference', async () => {
    await reopen('default');
    const { energy, spectrum, spectrum_error } = capture.default.data;
    await checkEnergyPlot(0, 'Time lag (s)', energy, spectrum, spectrum_error, true);
  });

  it('keeps the measured delays when three 2–4 keV reference uncertainties are undefined', async () => {
    await reopen('reference', { 'Ref min (keV)': 2, 'Ref max (keV)': 4 });
    expect(screen.getByText('ref: 2–4 keV')).toBeInTheDocument();
    expect(screen.getAllByText(/undefined maths while computing this spectrum/).length).toBeGreaterThan(0);
    expect(screen.getByText(/3 of 5 lag uncertainties are undefined/)).toBeInTheDocument();
    const { energy, spectrum, spectrum_error } = capture.reference.data;
    await checkEnergyPlot(0, 'Time lag (s)', energy, spectrum, spectrum_error, true);
  });

  it('explains empty energy bands without attributing them to the Poisson floor', async () => {
    await reopen('empty', { 'Energy max (keV)': 1.1 });
    expect(screen.getByText(/No finite lag values/)).toBeInTheDocument();
    expect(screen.queryByText(/Poisson floor/)).not.toBeInTheDocument();
    expect(document.querySelector('.js-plotly-plot')).toBeNull();
  });
});
