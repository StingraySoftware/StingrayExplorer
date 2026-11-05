import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { renormalizeSpectrum, whiteNoiseLevel, subtractWhiteNoise, bandRms } = vi.hoisted(() => ({
  renormalizeSpectrum: vi.fn(), whiteNoiseLevel: vi.fn(), subtractWhiteNoise: vi.fn(), bandRms: vi.fn(),
}));
vi.mock('@/api/spectrumApi', () => ({
  spectrumApi: { renormalizeSpectrum, whiteNoiseLevel, subtractWhiteNoise, bandRms },
}));
import PowerSpectrumToolkit, {
  isDerivedSpectrumOperation,
  RebinPresets,
  type PowerSpectrumToolkitProps,
} from './PowerSpectrumToolkit';

const resultId = '11111111-1111-4111-8111-111111111111';
let workspace = 0;

function renderToolkit(overrides: Partial<PowerSpectrumToolkitProps> = {}) {
  const props: PowerSpectrumToolkitProps = {
    workspaceKey: `toolkit-test-${workspace}`,
    spectrumName: 'saved_psd',
    resultId,
    norm: 'leahy',
    whiteNoiseSubtracted: false,
    available: true,
    running: false,
    onDerive: vi.fn(),
    onNoiseLevelChange: vi.fn(),
    ...overrides,
  };
  return { ...render(<PowerSpectrumToolkit {...props} />), props };
}

const level = {
  name: 'saved_psd', result_id: resultId, norm: 'leahy', level: 2, mean_rate: 312.5,
  n_photons: 20000, white_noise_subtracted: false, assumption: 'Ideal Poisson noise.',
};

describe('PowerSpectrumToolkit', () => {
  beforeEach(() => {
    workspace += 1;
    renormalizeSpectrum.mockReset(); whiteNoiseLevel.mockReset();
    subtractWhiteNoise.mockReset(); bandRms.mockReset();
  });

  it('renormalises into a new stored spectrum named after the target norm', async () => {
    renormalizeSpectrum.mockResolvedValue({ success: true, data: {}, message: '', error: null });
    const { props } = renderToolkit();
    await userEvent.click(screen.getByLabelText('Convert to'));
    const options = screen.getAllByRole('option').map((option) => option.textContent);
    expect(options).toEqual(['frac', 'abs', 'none']);
    await userEvent.click(screen.getByRole('option', { name: 'abs' }));
    expect(screen.getByLabelText('Store renormalised as')).toHaveValue('saved_psd_abs');
    await userEvent.click(screen.getByRole('button', { name: 'Renormalise' }));
    const expected = {
      name: 'saved_psd', expected_result_id: resultId, norm: 'abs', output_name: 'saved_psd_abs',
    };
    expect(props.onDerive).toHaveBeenCalledWith(expect.any(Function), {
      operation: 'renormalize_spectrum', ...expected,
    });
    const [call] = vi.mocked(props.onDerive).mock.calls[0];
    await call();
    expect(renormalizeSpectrum).toHaveBeenCalledWith(expected);
  });

  it('shows the white-noise level and draws it until switched off', async () => {
    whiteNoiseLevel.mockResolvedValue({ success: true, data: level, message: '', error: null });
    const { props } = renderToolkit();
    await userEvent.click(screen.getByRole('button', { name: 'Show white-noise level' }));
    expect(await screen.findByText(/Level 2\.000 \(leahy\) at 312\.5 ct\/s/)).toBeInTheDocument();
    expect(whiteNoiseLevel).toHaveBeenCalledWith({ name: 'saved_psd', expected_result_id: resultId });
    await waitFor(() => expect(props.onNoiseLevelChange).toHaveBeenLastCalledWith(2));
    await userEvent.click(screen.getByLabelText('Draw on plot'));
    await waitFor(() => expect(props.onNoiseLevelChange).toHaveBeenLastCalledWith(null));
  });

  it('reports why an ideal level is unavailable', async () => {
    whiteNoiseLevel.mockResolvedValue({
      success: false, data: null, error: null,
      message: 'The ideal white-noise level assumes Poisson counts',
    });
    renderToolkit();
    await userEvent.click(screen.getByRole('button', { name: 'Show white-noise level' }));
    expect(await screen.findByText(/assumes Poisson counts/)).toBeInTheDocument();
  });

  it('subtracts the ideal level, or a valid custom level', async () => {
    const { props } = renderToolkit();
    expect(screen.getByLabelText('Store noise-subtracted as')).toHaveValue('saved_psd_nsub');
    await userEvent.click(screen.getByRole('button', { name: 'Subtract white noise' }));
    expect(props.onDerive).toHaveBeenLastCalledWith(expect.any(Function), {
      operation: 'subtract_white_noise', name: 'saved_psd', expected_result_id: resultId,
      output_name: 'saved_psd_nsub',
    });
    await userEvent.type(screen.getByLabelText('Custom level (optional)'), '-1');
    expect(screen.getByRole('button', { name: 'Subtract white noise' })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText('Custom level (optional)'));
    await userEvent.type(screen.getByLabelText('Custom level (optional)'), '1.9');
    await userEvent.click(screen.getByRole('button', { name: 'Subtract white noise' }));
    expect(props.onDerive).toHaveBeenLastCalledWith(expect.any(Function), expect.objectContaining({
      level: 1.9,
    }));
  });

  it('offers no second subtraction and defaults rms to no further noise removal', async () => {
    renderToolkit({ whiteNoiseSubtracted: true });
    expect(screen.getByText(/already been subtracted/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Subtract white noise' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Noise')).toHaveTextContent('None (already subtracted)');
  });

  it('computes the band rms and shows it with its error and warnings', async () => {
    bandRms.mockResolvedValue({
      success: true, message: '', error: null,
      warnings: ['All power spectral bins have M<30.'],
      data: {
        name: 'saved_psd', result_id: resultId, norm: 'leahy', band: [4, 6], n_bins: 33,
        rms: 0.2121, rms_err: 0.0042, integrated_power: 12.5, integrated_power_err: 0.8,
        noise: 'poisson', white_noise_level: 2, white_noise_subtracted: false, stingray_version: '2.3.2',
      },
    });
    renderToolkit();
    const compute = screen.getByRole('button', { name: 'Compute rms' });
    expect(compute).toBeDisabled();
    await userEvent.type(screen.getByLabelText('From (Hz)'), '6');
    await userEvent.type(screen.getByLabelText('To (Hz)'), '4');
    expect(compute).toBeDisabled();
    await userEvent.clear(screen.getByLabelText('From (Hz)'));
    await userEvent.type(screen.getByLabelText('From (Hz)'), '4');
    await userEvent.clear(screen.getByLabelText('To (Hz)'));
    await userEvent.type(screen.getByLabelText('To (Hz)'), '6');
    await userEvent.click(compute);
    expect(bandRms).toHaveBeenCalledWith({
      name: 'saved_psd', expected_result_id: resultId, min_freq: 4, max_freq: 6, noise: 'poisson',
    });
    const output = await screen.findByLabelText('Band rms result');
    expect(within(output).getByText('rms 4–6 Hz: 21.2 ± 0.42 %')).toBeInTheDocument();
    expect(within(output).getByText(/over 33 bins/)).toBeInTheDocument();
    expect(within(output).getByText('All power spectral bins have M<30.')).toBeInTheDocument();
  });

  it('sends a custom rms noise level only when one is chosen', async () => {
    bandRms.mockResolvedValue({ success: false, data: null, message: 'outside the range', error: null });
    renderToolkit();
    await userEvent.type(screen.getByLabelText('From (Hz)'), '1');
    await userEvent.type(screen.getByLabelText('To (Hz)'), '2');
    await userEvent.click(screen.getByLabelText('Noise'));
    await userEvent.click(screen.getByRole('option', { name: 'Subtract a custom level' }));
    expect(screen.getByRole('button', { name: 'Compute rms' })).toBeDisabled();
    await userEvent.type(screen.getByLabelText('Noise level'), '1.95');
    await userEvent.click(screen.getByRole('button', { name: 'Compute rms' }));
    expect(bandRms).toHaveBeenCalledWith(expect.objectContaining({ noise: 'custom', noise_level: 1.95 }));
    expect(await screen.findByText('outside the range')).toBeInTheDocument();
  });

  it('disables every action while the displayed spectrum is not the stored one', () => {
    renderToolkit({ available: false });
    for (const name of ['Renormalise', 'Show white-noise level', 'Subtract white noise', 'Compute rms']) {
      expect(screen.getByRole('button', { name })).toBeDisabled();
    }
  });
});

describe('RebinPresets', () => {
  it('picks log fractions and linear factors', async () => {
    const onPick = vi.fn();
    render(<RebinPresets onPick={onPick} />);
    await userEvent.click(screen.getByText('log 0.05'));
    expect(onPick).toHaveBeenLastCalledWith('0.05', true);
    await userEvent.click(screen.getByText('×4'));
    expect(onPick).toHaveBeenLastCalledWith('4', false);
  });
});

it('recognises every derived spectrum operation', () => {
  expect(isDerivedSpectrumOperation('rebin_spectrum')).toBe(true);
  expect(isDerivedSpectrumOperation('renormalize_spectrum')).toBe(true);
  expect(isDerivedSpectrumOperation('subtract_white_noise')).toBe(true);
  expect(isDerivedSpectrumOperation('power_spectrum')).toBe(false);
});
