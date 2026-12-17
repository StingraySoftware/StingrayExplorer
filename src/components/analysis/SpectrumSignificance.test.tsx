import { MemoryRouter } from 'react-router';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ModulationUpperLimitData, SignificantPowersData } from '@/api/spectrumApi';

const { significantPowers, modulationUpperLimit } = vi.hoisted(() => ({
  significantPowers: vi.fn(), modulationUpperLimit: vi.fn(),
}));
vi.mock('@/api/spectrumApi', () => ({ spectrumApi: { significantPowers, modulationUpperLimit } }));
import SpectrumSignificance, { type SpectrumSignificanceProps } from './SpectrumSignificance';
import { clearDiagnostics, savedDiagnostics } from '@/api/diagnosticResults';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';

const resultId = '22222222-2222-4222-8222-222222222222';
let workspace = 0;

function renderPanel(overrides: Partial<SpectrumSignificanceProps> = {}) {
  const props: SpectrumSignificanceProps = {
    workspaceKey: `significance-test-${workspace}`,
    spectrumName: 'saved_psd',
    resultId,
    norm: 'frac',
    whiteNoiseSubtracted: false,
    available: true,
    running: false,
    onMarkersChange: vi.fn(),
    ...overrides,
  };
  return { ...render(<SpectrumSignificance {...props} />), props };
}

const significant: SignificantPowersData = {
  name: 'saved_psd', result_id: resultId, norm: 'frac', converted_to_leahy: true,
  threshold: 0.01, trial_correction: true, n_trials: 8192, p_value_scope: 'post-trial',
  n_bins: 8192, m: 1, n_significant: 2,
  rows: [
    { index: 1855, frequency: 7.25, power: 0.41, leahy_power: 820, m: 1, p_value: 0,
      log_p_value: -801.3, sigma: 39.9 },
    { index: 3710, frequency: 14.5, power: 0.02, leahy_power: 40, m: 1, p_value: 0.0166,
      log_p_value: -4.1, sigma: 2.13 },
  ],
  detection_level: 36.4, detection_level_in_norm: 0.0182,
  assumption: 'Powers follow the white-noise distribution.', stingray_version: '2.3.2',
};

const limit: ModulationUpperLimitData = {
  name: 'saved_psd', result_id: resultId, norm: 'frac', band: [1, 4], confidence: 0.95,
  peak_frequency: 2.75, peak_power: 0.006, peak_leahy_power: 12.1, m: 64,
  n_photons_per_segment: 3206.7, nyq_ratio: 0.086, signal_power_upper_limit: 0.42,
  amplitude_upper_limit: 0.0612, pulsed_fraction_upper_limit: 0.1153, stingray_version: '2.3.2',
};

function ok<T>(data: T, warnings: string[] = []) {
  return { success: true, data, message: '', error: null, warnings };
}

describe('SpectrumSignificance', () => {
  beforeEach(() => {
    publishBackendEpoch(null, true);
    clearDiagnostics();
    workspace += 1;
    significantPowers.mockReset();
    modulationUpperLimit.mockReset();
  });

  it('finds significant powers with trial correction and marks them on the plot', async () => {
    significantPowers.mockResolvedValue(ok(significant));
    const { props } = renderPanel();
    await userEvent.click(screen.getByRole('button', { name: 'Find significant powers' }));
    expect(significantPowers).toHaveBeenCalledWith({
      name: 'saved_psd', expected_result_id: resultId, threshold: 0.01, trial_correction: true,
    });
    const output = await screen.findByLabelText('Significant powers result');
    expect(within(output).getByText('2 of 8192 bins below p = 0.01 (post-trial)')).toBeInTheDocument();
    expect(within(output).getByText(/Detection level 36\.4 \(Leahy\), 0\.0182 \(frac\)/)).toBeInTheDocument();
    const rows = within(output).getAllByRole('row');
    expect(rows).toHaveLength(3);
    expect(within(rows[1]).getByText('7.25')).toBeInTheDocument();
    expect(within(rows[1]).getByText('ln p = -801.3')).toBeInTheDocument();
    expect(within(rows[1]).getByText('39.9')).toBeInTheDocument();
    expect(within(rows[2]).getByText('1.66e-2')).toBeInTheDocument();
    await waitFor(() => expect(props.onMarkersChange).toHaveBeenLastCalledWith({
      points: [{ frequency: 7.25, power: 0.41 }, { frequency: 14.5, power: 0.02 }],
      detectionLevel: 0.0182,
      threshold: 0.01,
    }));
    await userEvent.click(screen.getByLabelText('Mark on plot'));
    await waitFor(() => expect(props.onMarkersChange).toHaveBeenLastCalledWith(null));
  });

  it('sends single-trial searches and validates the probability', async () => {
    significantPowers.mockResolvedValue(ok({ ...significant, threshold: 0.05, n_significant: 0, rows: [] }));
    renderPanel();
    const field = screen.getByLabelText('False-alarm probability');
    await userEvent.clear(field);
    await userEvent.type(field, '1.5');
    expect(screen.getByRole('button', { name: 'Find significant powers' })).toBeDisabled();
    await userEvent.clear(field);
    await userEvent.type(field, '0.05');
    await userEvent.click(screen.getByLabelText('Correct for every frequency bin'));
    await userEvent.click(screen.getByRole('button', { name: 'Find significant powers' }));
    expect(significantPowers).toHaveBeenCalledWith(expect.objectContaining({
      threshold: 0.05, trial_correction: false,
    }));
    expect(await screen.findByText(/No power is below p = 0\.05/)).toBeInTheDocument();
  });

  it('computes a modulation upper limit in an optional band', async () => {
    modulationUpperLimit.mockResolvedValue(ok(limit, ['A warning from Stingray.']));
    renderPanel();
    await userEvent.type(screen.getByLabelText('Search from (Hz)'), '1');
    await userEvent.type(screen.getByLabelText('Search to (Hz)'), '4');
    await userEvent.click(screen.getByRole('button', { name: 'Compute upper limit' }));
    expect(modulationUpperLimit).toHaveBeenCalledWith({
      name: 'saved_psd', expected_result_id: resultId, min_freq: 1, max_freq: 4, confidence: 0.95,
    });
    const output = await screen.findByLabelText('Modulation upper limit result');
    expect(within(output).getByText('Amplitude < 0.0612, pulsed fraction < 11.5 % (95 % confidence)')).toBeInTheDocument();
    expect(within(output).getByText(/highest power 12\.1 \(Leahy\) at 2\.75 Hz, M = 64/)).toBeInTheDocument();
    expect(within(output).getByText('A warning from Stingray.')).toBeInTheDocument();
  });

  it('searches the whole spectrum when no band is given and rejects a reversed band', async () => {
    modulationUpperLimit.mockResolvedValue(ok({ ...limit, amplitude_upper_limit: null,
      pulsed_fraction_upper_limit: null, signal_power_upper_limit: null }));
    renderPanel();
    await userEvent.type(screen.getByLabelText('Search from (Hz)'), '5');
    await userEvent.type(screen.getByLabelText('Search to (Hz)'), '4');
    expect(screen.getByRole('button', { name: 'Compute upper limit' })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText('Search from (Hz)'));
    await userEvent.clear(screen.getByLabelText('Search to (Hz)'));
    await userEvent.click(screen.getByRole('button', { name: 'Compute upper limit' }));
    expect(modulationUpperLimit).toHaveBeenCalledWith({
      name: 'saved_psd', expected_result_id: resultId, confidence: 0.95,
    });
    expect(await screen.findByText(/No upper limit is reported/)).toBeInTheDocument();
  });

  it('reports a refusal from the backend', async () => {
    significantPowers.mockResolvedValue({
      success: false, data: null, error: null, message: 'assume Poisson counts',
    });
    renderPanel();
    await userEvent.click(screen.getByRole('button', { name: 'Find significant powers' }));
    expect(await screen.findByText('assume Poisson counts')).toBeInTheDocument();
  });

  it('is unavailable for a noise-subtracted or replaced spectrum', () => {
    const { unmount } = renderPanel({ whiteNoiseSubtracted: true });
    expect(screen.getByText(/before its white noise was subtracted/)).toBeInTheDocument();
    for (const name of ['Find significant powers', 'Compute upper limit']) {
      expect(screen.getByRole('button', { name })).toBeDisabled();
    }
    unmount();
    renderPanel({ available: false });
    for (const name of ['Find significant powers', 'Compute upper limit']) {
      expect(screen.getByRole('button', { name })).toBeDisabled();
    }
  });

  it('does not publish significant powers or markers after the displayed parent changes and returns', async () => {
    let resolve!: (value: unknown) => void;
    significantPowers.mockReturnValue(new Promise((yes) => { resolve = yes; }));
    const { props, rerender } = renderPanel();
    await userEvent.click(screen.getByRole('button', { name: 'Find significant powers' }));
    rerender(<SpectrumSignificance {...props} resultId="replacement" />);
    rerender(<SpectrumSignificance {...props} />);
    await act(async () => { resolve(ok(significant)); });
    expect(screen.queryByLabelText('Significant powers result')).not.toBeInTheDocument();
    expect(props.onMarkersChange).toHaveBeenLastCalledWith(null);
    expect(savedDiagnostics()).toEqual({});
    expect(screen.getByRole('button', { name: 'Find significant powers' })).toBeEnabled();
  });

  it('rejects an old upper-limit response across a same-port backend restart', async () => {
    publishBackendEpoch(7, true);
    let resolve!: (value: unknown) => void;
    modulationUpperLimit.mockReturnValue(new Promise((yes) => { resolve = yes; }));
    const { props, rerender } = renderPanel();
    await userEvent.click(screen.getByRole('button', { name: 'Compute upper limit' }));
    publishBackendEpoch(7, false);
    publishBackendEpoch(7, true);
    await act(async () => { resolve(ok(limit)); });
    rerender(<SpectrumSignificance {...props} />);
    expect(screen.queryByLabelText('Modulation upper limit result')).not.toBeInTheDocument();
    expect(savedDiagnostics()).toEqual({});
    expect(screen.getByRole('button', { name: 'Compute upper limit' })).toBeEnabled();
  });

  it('keeps restored peak rows stable while waiting for the catalogue to confirm their identity', async () => {
    significantPowers.mockResolvedValue(ok(significant));
    const { props, unmount } = renderPanel();
    await userEvent.click(screen.getByRole('button', { name: 'Find significant powers' }));
    await screen.findByLabelText('Significant powers result');
    const records = savedAnalyses();
    unmount();
    act(() => restoreAnalyses(records));
    const spectrum = {
      name: props.spectrumName, result_id: resultId, freq: [7.25, 14.5], power: [0.41, 0.02],
      n_freq: 2, df: 0.01, inputs: [{ name: 'events', dataset_id: 'event-1' }],
    };
    const panel = (available: boolean) => (
      <MemoryRouter><SpectrumSignificance {...props} spectrum={spectrum} available={available} /></MemoryRouter>
    );
    const view = render(panel(false));
    const text = screen.getByLabelText('Significant powers result').textContent;
    expect(screen.getByRole('button', { name: 'Search around 7.25 Hz' })).toBeDisabled();
    view.rerender(panel(true));
    expect(screen.getByLabelText('Significant powers result').textContent).toBe(text);
    expect(screen.getByRole('button', { name: 'Search around 7.25 Hz' })).toBeEnabled();
  });

  it('restores saved significance, upper limits, warnings and annotations as read-only', async () => {
    significantPowers.mockResolvedValue(ok(significant, ['saved search warning']));
    modulationUpperLimit.mockResolvedValue(ok(limit, ['saved limit warning']));
    const { unmount } = renderPanel();
    await userEvent.click(screen.getByRole('button', { name: 'Find significant powers' }));
    await userEvent.click(screen.getByRole('button', { name: 'Compute upper limit' }));
    expect(await screen.findByLabelText('Modulation upper limit result')).toBeInTheDocument();
    const records = savedAnalyses();
    const workspace = workspaceSession();
    unmount();
    act(() => { restoreAnalyses(records); restoreWorkspaceSession(workspace); });
    const { props } = renderPanel({ available: false });
    expect(screen.getByText('saved search warning')).toBeInTheDocument();
    expect(screen.getByText('saved limit warning')).toBeInTheDocument();
    expect(screen.getByLabelText('Significant powers result')).toBeInTheDocument();
    expect(screen.getByLabelText('Modulation upper limit result')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Find significant powers' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Compute upper limit' })).toBeDisabled();
    await waitFor(() => expect(props.onMarkersChange).toHaveBeenLastCalledWith(expect.objectContaining({
      detectionLevel: 0.0182, threshold: 0.01,
    })));
    expect(significantPowers).toHaveBeenCalledTimes(1);
    expect(modulationUpperLimit).toHaveBeenCalledTimes(1);
  });
});
