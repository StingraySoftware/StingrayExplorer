import React, { useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Divider,
  FormControl,
  FormControlLabel,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import { useWorkspaceState } from '@/api/workspaceSession';
import type { ApiResponse } from '@/api/client';
import {
  spectrumApi,
  type BandRmsData,
  type BandRmsNoise,
  type PowerNorm,
  type PowerSpectrumData,
  type WhiteNoiseLevelData,
} from '@/api/spectrumApi';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';

const POWER_NORMS: PowerNorm[] = ['leahy', 'frac', 'abs', 'none'];

/** Operations that derive a stored spectrum from another stored spectrum. */
export const DERIVED_SPECTRUM_OPERATIONS = [
  'rebin_spectrum',
  'renormalize_spectrum',
  'subtract_white_noise',
] as const;

export function isDerivedSpectrumOperation(operation: unknown): boolean {
  return (DERIVED_SPECTRUM_OPERATIONS as readonly unknown[]).includes(operation);
}

const LOG_PRESETS = ['0.01', '0.02', '0.05', '0.1'];
const LINEAR_PRESETS = ['2', '4', '8', '16'];

/** One-click rebin settings: log fractions f, or linear factors of df. */
export const RebinPresets: React.FC<{
  onPick: (factor: string, log: boolean) => void;
  disabled?: boolean;
}> = ({ onPick, disabled = false }) => (
  <Box role="group" aria-label="Rebin presets" sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
    {LOG_PRESETS.map((factor) => (
      <Chip
        key={`log-${factor}`}
        size="small"
        label={`log ${factor}`}
        disabled={disabled}
        onClick={() => onPick(factor, true)}
      />
    ))}
    {LINEAR_PRESETS.map((factor) => (
      <Chip
        key={`linear-${factor}`}
        size="small"
        variant="outlined"
        label={`×${factor}`}
        disabled={disabled}
        onClick={() => onPick(factor, false)}
      />
    ))}
  </Box>
);

function derivedName(name: string, suffix: string): string {
  return `${name.slice(0, 48)}_${suffix}`;
}

function formatRms(data: BandRmsData): string {
  if (data.rms === null) return 'undefined (no power above the noise)';
  const error = data.rms_err === null ? '' : ` ± ${(100 * data.rms_err).toPrecision(2)}`;
  return `${(100 * data.rms).toPrecision(3)}${error} %`;
}

export interface PowerSpectrumToolkitProps {
  /** Prefix for this page's persisted form fields. */
  workspaceKey: string;
  /** Name of the stored spectrum on display. */
  spectrumName: string;
  resultId?: string;
  norm?: string;
  whiteNoiseSubtracted: boolean;
  /** Whether the displayed spectrum is still the stored, current one. */
  available: boolean;
  running: boolean;
  /** Run a request that stores and displays a derived spectrum. */
  onDerive: (
    call: () => Promise<ApiResponse<PowerSpectrumData>>,
    inputs: Record<string, unknown>
  ) => void;
  /** The white-noise level to draw on the plot, or null for none. */
  onNoiseLevelChange: (level: number | null) => void;
}

const PowerSpectrumToolkit: React.FC<PowerSpectrumToolkitProps> = ({
  workspaceKey,
  spectrumName,
  resultId,
  norm,
  whiteNoiseSubtracted,
  available,
  running,
  onDerive,
  onNoiseLevelChange,
}) => {
  const key = (field: string) => `${workspaceKey}:toolkit:${field}`;
  // A null field follows the suggestion for the spectrum on display; typing
  // replaces it, and a new result restores the suggestions.
  const [targetNormChoice, setTargetNorm] = useWorkspaceState<PowerNorm | null>(key('targetNorm'), null);
  const [normOutputChoice, setNormOutput] = useWorkspaceState<string | null>(key('normOutput'), null);
  const [noiseOutputChoice, setNoiseOutput] = useWorkspaceState<string | null>(key('noiseOutput'), null);
  const [customLevel, setCustomLevel] = useWorkspaceState(key('customLevel'), '');
  const [showNoise, setShowNoise] = useWorkspaceState(key('showNoise'), false);
  const [minFreq, setMinFreq] = useWorkspaceState(key('minFreq'), '');
  const [maxFreq, setMaxFreq] = useWorkspaceState(key('maxFreq'), '');
  const [rmsNoiseChoice, setRmsNoise] = useWorkspaceState<BandRmsNoise | null>(key('rmsNoise'), null);
  const [rmsNoiseLevel, setRmsNoiseLevel] = useWorkspaceState(key('rmsNoiseLevel'), '');
  const [level, setLevel] = useState<WhiteNoiseLevelData | null>(null);
  const [levelError, setLevelError] = useState<string | null>(null);
  const [levelLoading, setLevelLoading] = useState(false);
  const [rms, setRms] = useState<BandRmsData | null>(null);
  const [rmsWarnings, setRmsWarnings] = useState<string[]>([]);
  const [rmsError, setRmsError] = useState<string | null>(null);
  const [rmsLoading, setRmsLoading] = useState(false);

  const targetNorm = targetNormChoice !== null && targetNormChoice !== norm
    ? targetNormChoice
    : POWER_NORMS.find((candidate) => candidate !== norm) ?? 'frac';
  const normOutput = normOutputChoice ?? derivedName(spectrumName, targetNorm);
  const noiseOutput = noiseOutputChoice ?? derivedName(spectrumName, 'nsub');
  const rmsNoise: BandRmsNoise = rmsNoiseChoice === null || (whiteNoiseSubtracted && rmsNoiseChoice === 'poisson')
    ? (whiteNoiseSubtracted ? 'none' : 'poisson')
    : rmsNoiseChoice;

  const shownResult = React.useRef(resultId);
  useEffect(() => {
    if (shownResult.current === resultId) return;
    shownResult.current = resultId;
    setLevel(null);
    setLevelError(null);
    setRms(null);
    setRmsWarnings([]);
    setRmsError(null);
    setNormOutput(null);
    setNoiseOutput(null);
    setRmsNoise(null);
  }, [resultId, setNormOutput, setNoiseOutput, setRmsNoise]);

  useEffect(() => {
    onNoiseLevelChange(showNoise && level !== null ? level.level : null);
  }, [showNoise, level, onNoiseLevelChange]);

  const busy = running || !available;
  const customLevelNum = parsePositiveNumber(customLevel);
  const minNum = parseNumber(minFreq);
  const maxNum = parsePositiveNumber(maxFreq);
  const bandValid = minNum !== null && minNum >= 0 && maxNum !== null && minNum < maxNum;
  const rmsLevelNum = parseNumber(rmsNoiseLevel);
  const rmsLevelValid = rmsNoise !== 'custom' || (rmsLevelNum !== null && rmsLevelNum >= 0);
  const identity = { name: spectrumName, expected_result_id: resultId };

  const handleRenormalize = (): void => {
    if (busy || targetNorm === norm || !normOutput.trim()) return;
    const params = { ...identity, norm: targetNorm, output_name: normOutput.trim() };
    onDerive(() => spectrumApi.renormalizeSpectrum(params), {
      operation: 'renormalize_spectrum', ...params,
    });
  };

  const handleShowLevel = async (): Promise<void> => {
    setLevelLoading(true);
    setLevelError(null);
    try {
      const response = await spectrumApi.whiteNoiseLevel(identity);
      if (response.success && response.data) {
        setLevel(response.data);
        setShowNoise(true);
      } else {
        setLevel(null);
        setLevelError(response.message || 'The white-noise level is unavailable');
      }
    } catch (caught) {
      setLevelError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setLevelLoading(false);
    }
  };

  const handleSubtract = (): void => {
    if (busy || whiteNoiseSubtracted || !noiseOutput.trim()) return;
    if (customLevel.trim() !== '' && customLevelNum === null) return;
    const params = {
      ...identity,
      output_name: noiseOutput.trim(),
      ...(customLevelNum !== null ? { level: customLevelNum } : {}),
    };
    onDerive(() => spectrumApi.subtractWhiteNoise(params), {
      operation: 'subtract_white_noise', ...params,
    });
  };

  const handleRms = async (): Promise<void> => {
    if (!bandValid || !rmsLevelValid || minNum === null || maxNum === null) return;
    setRmsLoading(true);
    setRmsError(null);
    try {
      const response = await spectrumApi.bandRms({
        ...identity,
        min_freq: minNum,
        max_freq: maxNum,
        noise: rmsNoise,
        ...(rmsNoise === 'custom' && rmsLevelNum !== null ? { noise_level: rmsLevelNum } : {}),
      });
      if (response.success && response.data) {
        setRms(response.data);
        setRmsWarnings(response.warnings ?? []);
      } else {
        setRms(null);
        setRmsWarnings([]);
        setRmsError(response.message || 'The band rms could not be computed');
      }
    } catch (caught) {
      setRmsError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setRmsLoading(false);
    }
  };

  return (
    <Stack spacing={2}>
      <Divider />
      <Typography variant="subtitle2">Normalisation</Typography>
      <FormControl size="small">
        <InputLabel id={key('norm-label')}>Convert to</InputLabel>
        <Select
          labelId={key('norm-label')}
          label="Convert to"
          value={targetNorm}
          onChange={(event) => {
            setTargetNorm(event.target.value as PowerNorm);
            setNormOutput(null);
          }}
        >
          {POWER_NORMS.filter((candidate) => candidate !== norm).map((candidate) => (
            <MenuItem key={candidate} value={candidate}>{candidate}</MenuItem>
          ))}
        </Select>
      </FormControl>
      <TextField
        label="Store renormalised as"
        size="small"
        value={normOutput}
        onChange={(event) => setNormOutput(event.target.value)}
      />
      <Button
        variant="outlined"
        disabled={busy || targetNorm === norm || !normOutput.trim()}
        onClick={handleRenormalize}
      >
        Renormalise
      </Button>

      <Divider />
      <Typography variant="subtitle2">White noise</Typography>
      {whiteNoiseSubtracted ? (
        <Alert severity="info">White noise has already been subtracted from this spectrum.</Alert>
      ) : (
        <>
          <Button
            variant="outlined"
            disabled={busy || levelLoading}
            startIcon={levelLoading ? <CircularProgress size={16} color="inherit" /> : undefined}
            onClick={() => void handleShowLevel()}
          >
            Show white-noise level
          </Button>
          {levelError && <Alert severity="warning">{levelError}</Alert>}
          {level && (
            <Stack spacing={0.5}>
              <Typography variant="body2">
                Level {level.level.toPrecision(4)} ({level.norm}) at {level.mean_rate.toPrecision(4)} ct/s
              </Typography>
              <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                {level.assumption}
              </Typography>
              <FormControlLabel
                control={
                  <Switch
                    size="small"
                    checked={showNoise}
                    onChange={(event) => setShowNoise(event.target.checked)}
                  />
                }
                label="Draw on plot"
              />
            </Stack>
          )}
          <TextField
            label="Custom level (optional)"
            size="small"
            value={customLevel}
            onChange={(event) => setCustomLevel(event.target.value)}
            error={customLevel.trim() !== '' && customLevelNum === null}
            helperText={`In ${norm ?? 'the spectrum'} units; empty uses the ideal Poisson level`}
          />
          <TextField
            label="Store noise-subtracted as"
            size="small"
            value={noiseOutput}
            onChange={(event) => setNoiseOutput(event.target.value)}
          />
          <Button
            variant="outlined"
            disabled={busy || !noiseOutput.trim() || (customLevel.trim() !== '' && customLevelNum === null)}
            onClick={handleSubtract}
          >
            Subtract white noise
          </Button>
        </>
      )}

      <Divider />
      <Typography variant="subtitle2">Fractional rms in a band</Typography>
      <Stack direction="row" spacing={1}>
        <TextField
          label="From (Hz)"
          size="small"
          value={minFreq}
          onChange={(event) => setMinFreq(event.target.value)}
          error={minFreq !== '' && (minNum === null || minNum < 0)}
        />
        <TextField
          label="To (Hz)"
          size="small"
          value={maxFreq}
          onChange={(event) => setMaxFreq(event.target.value)}
          error={maxFreq !== '' && !bandValid}
        />
      </Stack>
      <FormControl size="small">
        <InputLabel id={key('rms-noise-label')}>Noise</InputLabel>
        <Select
          labelId={key('rms-noise-label')}
          label="Noise"
          value={rmsNoise}
          onChange={(event) => setRmsNoise(event.target.value as BandRmsNoise)}
        >
          <MenuItem value="poisson" disabled={whiteNoiseSubtracted}>Subtract ideal Poisson level</MenuItem>
          <MenuItem value="custom">Subtract a custom level</MenuItem>
          <MenuItem value="none">None (already subtracted)</MenuItem>
        </Select>
      </FormControl>
      {rmsNoise === 'custom' && (
        <TextField
          label="Noise level"
          size="small"
          value={rmsNoiseLevel}
          onChange={(event) => setRmsNoiseLevel(event.target.value)}
          error={rmsNoiseLevel !== '' && !rmsLevelValid}
          helperText={`In ${norm ?? 'the spectrum'} units`}
        />
      )}
      <Button
        variant="outlined"
        disabled={busy || rmsLoading || !bandValid || !rmsLevelValid}
        startIcon={rmsLoading ? <CircularProgress size={16} color="inherit" /> : undefined}
        onClick={() => void handleRms()}
      >
        Compute rms
      </Button>
      {rmsError && <Alert severity="warning">{rmsError}</Alert>}
      {rms && (
        <Stack spacing={0.5} aria-label="Band rms result">
          <Typography variant="body2">
            rms {rms.band[0]}–{rms.band[1]} Hz: {formatRms(rms)}
          </Typography>
          {rms.integrated_power !== null && (
            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
              Integrated power {rms.integrated_power.toPrecision(4)}
              {rms.integrated_power_err !== null ? ` ± ${rms.integrated_power_err.toPrecision(2)}` : ''}
              {' '}({rms.norm} × Hz) over {rms.n_bins} bins, noise {rms.white_noise_level.toPrecision(4)}
            </Typography>
          )}
          {rmsWarnings.map((warning) => (
            <Alert key={warning} severity="warning">{warning}</Alert>
          ))}
        </Stack>
      )}
    </Stack>
  );
};

export default PowerSpectrumToolkit;
