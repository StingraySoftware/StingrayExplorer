import { confidenceFields, modulationFields, upperLimitFields } from '@/api/workbenchFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import { type FormEvent, type ReactNode } from 'react';
import {
  Alert,
  Card,
  CardContent,
  FormControl,
  FormControlLabel,
  Grid,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import type {
  ConfidenceLimitsResult,
  ModulationConversionResult,
  ModulationQuantity,
  UpperLimitsResult,
} from '@/api/statisticsApi';
import { statisticsApi } from '@/api/statisticsApi';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { ResultFrame, SubmitButton } from './WorkbenchComponents';
import { type ParsedField, count, finiteNumber, probability } from './validation';


function nonNegative(raw: string, label: string): ParsedField {
  const parsed = finiteNumber(raw, label);
  if (parsed.value === null || parsed.value >= 0) return parsed;
  return { value: null, error: `${label} must be at least 0` };
}

/** An empty field is "not given"; anything typed must be a positive number. */
function optionalPositive(raw: string, label: string): ParsedField {
  if (raw.trim() === '') return { value: null, error: null };
  const parsed = finiteNumber(raw, label);
  if (parsed.value === null || parsed.value > 0) return parsed;
  return { value: null, error: `${label} must be greater than 0` };
}

function LimitLayout({ form, result }: { form: ReactNode; result: ReactNode }) {
  return (
    <Grid container spacing={3}>
      <Grid size={{ xs: 12, md: 5, lg: 4 }}>
        <Card variant="outlined">{form}</Card>
      </Grid>
      <Grid size={{ xs: 12, md: 7, lg: 8 }}>{result}</Grid>
    </Grid>
  );
}

function PowerConventionSelect({
  id,
  label,
  averaged,
  onChange,
}: {
  id: string;
  label: string;
  averaged: boolean;
  onChange: (averaged: boolean) => void;
}) {
  return (
    <FormControl size="small" fullWidth>
      <InputLabel id={id}>{label}</InputLabel>
      <Select
        labelId={id}
        label={label}
        value={averaged ? 'averaged' : 'summed'}
        onChange={(event) => onChange(event.target.value === 'averaged')}
      >
        <MenuItem value="summed">Summed (harmonics, adjacent bins, Z²ₙ)</MenuItem>
        <MenuItem value="averaged">Averaged (an averaged spectrum)</MenuItem>
      </Select>
    </FormControl>
  );
}

export function ConfidenceLimitsPanel() {
  const [rawPower, setRawPower] = useWorkspaceState(confidenceFields.power, '150');
  const [rawN, setRawN] = useWorkspaceState(confidenceFields.n, '1');
  const [rawConfidence, setRawConfidence] = useWorkspaceState(confidenceFields.c, '0.95');
  const [averaged, setAveraged] = useWorkspaceState(confidenceFields.averaged, false);
  const runner = useAnalysisRunner<ConfidenceLimitsResult>('Power Confidence Limits');

  const power = nonNegative(rawPower, 'Signal power');
  const n = count(rawN, 'Number of powers');
  const confidence = probability(rawConfidence, 'Confidence');
  const valid = power.value !== null && n.value !== null && confidence.value !== null;

  const submit = (event: FormEvent): void => {
    event.preventDefault();
    if (!valid || runner.running) return;
    const params = {
      power: power.value as number,
      n: n.value as number,
      confidence: confidence.value as number,
      averaged,
    };
    void runner.run(() => statisticsApi.confidenceLimits(params));
  };

  const rows = runner.result
    ? [
        { quantity: 'Lower limit', value: runner.result.lower, unit: runner.result.units.limits },
        { quantity: 'Upper limit', value: runner.result.upper, unit: runner.result.units.limits },
        { quantity: 'Confidence (central)', value: runner.result.confidence, unit: 'probability' },
        {
          quantity: runner.result.averaged ? 'Averaged powers' : 'Summed powers',
          value: runner.result.n,
          unit: 'count',
        },
      ]
    : [];

  return (
    <LimitLayout
      form={
        <CardContent component="form" onSubmit={submit}>
          <Stack spacing={2}>
            <Typography variant="subtitle2">Confidence limits on a measured power</Typography>
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
              The central interval a measured power falls in, given the signal power you expect
              (for example from an earlier pulsed fraction). Vaughan et al. (1994).
            </Typography>
            <TextField
              label="Signal power"
              size="small"
              value={rawPower}
              onChange={(event) => setRawPower(event.target.value)}
              error={power.error !== null}
              helperText={power.error ?? 'Leahy-normalised signal power'}
            />
            <TextField
              label="Number of powers (n)"
              size="small"
              value={rawN}
              onChange={(event) => setRawN(event.target.value)}
              error={n.error !== null}
              helperText={n.error ?? 'Harmonics, summed bins, or averaged spectra'}
            />
            <PowerConventionSelect
              id="confidence-convention-label"
              label="The n powers are"
              averaged={averaged}
              onChange={setAveraged}
            />
            <TextField
              label="Confidence"
              size="small"
              value={rawConfidence}
              onChange={(event) => setRawConfidence(event.target.value)}
              error={confidence.error !== null}
              helperText={confidence.error ?? 'For example 0.68 or 0.95'}
            />
            <SubmitButton running={runner.running} disabled={!valid || runner.running} label="Calculate limits" />
          </Stack>
        </CardContent>
      }
      result={
        <ResultFrame
          title="Confidence limits"
          running={runner.running}
          error={runner.error}
          requestWarnings={runner.warnings}
          result={runner.result}
          rows={rows}
          emptyText="Enter the expected signal power."
        />
      }
    />
  );
}

export function UpperLimitsPanel() {
  const [rawPower, setRawPower] = useWorkspaceState(upperLimitFields.power, '40');
  const [rawN, setRawN] = useWorkspaceState(upperLimitFields.n, '1');
  const [rawConfidence, setRawConfidence] = useWorkspaceState(upperLimitFields.c, '0.95');
  const [averaged, setAveraged] = useWorkspaceState(upperLimitFields.averaged, false);
  const [rawCounts, setRawCounts] = useWorkspaceState(upperLimitFields.counts, '');
  const [fftCorr, setFftCorr] = useWorkspaceState(upperLimitFields.fftCorr, false);
  const [rawNyquist, setRawNyquist] = useWorkspaceState(upperLimitFields.nyquist, '0');
  const runner = useAnalysisRunner<UpperLimitsResult>('Signal Upper Limits');

  const power = nonNegative(rawPower, 'Measured power');
  const n = count(rawN, 'Number of powers');
  const confidence = probability(rawConfidence, 'Confidence');
  const counts = optionalPositive(rawCounts, 'Counts');
  const parsedNyquist = nonNegative(rawNyquist, 'Frequency / Nyquist');
  const nyquist: ParsedField =
    parsedNyquist.value !== null && parsedNyquist.value > 1
      ? { value: null, error: 'Frequency / Nyquist must be at most 1' }
      : parsedNyquist;
  const valid =
    power.value !== null &&
    n.value !== null &&
    confidence.value !== null &&
    counts.error === null &&
    nyquist.value !== null;

  const submit = (event: FormEvent): void => {
    event.preventDefault();
    if (!valid || runner.running) return;
    const params = {
      power: power.value as number,
      n: n.value as number,
      confidence: confidence.value as number,
      averaged,
      ...(counts.value !== null ? { counts: counts.value } : {}),
      fft_corr: fftCorr,
      nyq_ratio: nyquist.value as number,
    };
    void runner.run(() => statisticsApi.upperLimits(params));
  };

  const result = runner.result;
  const needsCounts = result?.counts === null ? 'needs counts' : null;
  const rows = result
    ? [
        {
          quantity: 'Signal power upper limit',
          value: result.power_upper_limit ?? 'not reported',
          unit: result.units.power_upper_limit,
        },
        {
          quantity: 'Amplitude upper limit',
          value: needsCounts ?? result.amplitude_upper_limit ?? 'not reported',
          unit: result.units.amplitude_upper_limit,
        },
        {
          quantity: 'Pulsed fraction upper limit',
          value: needsCounts ?? result.pulsed_fraction_upper_limit ?? 'not reported',
          unit: result.units.pulsed_fraction_upper_limit,
        },
      ]
    : [];

  return (
    <LimitLayout
      form={
        <CardContent component="form" onSubmit={submit}>
          <Stack spacing={2}>
            <Typography variant="subtitle2">Upper limits from a measured power</Typography>
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
              The largest signal that could still give a power at or below the one measured, at
              the chosen confidence (Vaughan et al. 1994). Counts turn it into an amplitude and a
              pulsed fraction.
            </Typography>
            <TextField
              label="Measured power"
              size="small"
              value={rawPower}
              onChange={(event) => setRawPower(event.target.value)}
              error={power.error !== null}
              helperText={power.error ?? 'Leahy-normalised power'}
            />
            <TextField
              label="Number of powers (n)"
              size="small"
              value={rawN}
              onChange={(event) => setRawN(event.target.value)}
              error={n.error !== null}
              helperText={n.error ?? 'Harmonics, summed bins, or averaged spectra'}
            />
            <PowerConventionSelect
              id="upper-convention-label"
              label="The n measured powers are"
              averaged={averaged}
              onChange={setAveraged}
            />
            <TextField
              label="Confidence"
              size="small"
              value={rawConfidence}
              onChange={(event) => setRawConfidence(event.target.value)}
              error={confidence.error !== null}
              helperText={confidence.error ?? 'For example 0.95 or 0.99'}
            />
            <TextField
              label="Counts (optional)"
              size="small"
              value={rawCounts}
              onChange={(event) => setRawCounts(event.target.value)}
              error={counts.error !== null}
              helperText={
                counts.error ?? 'Photons in the light curve (per segment for an averaged spectrum)'
              }
            />
            <FormControlLabel
              control={
                <Switch
                  size="small"
                  checked={fftCorr}
                  onChange={(event) => setFftCorr(event.target.checked)}
                />
              }
              label="FFT bin response correction"
            />
            <TextField
              label="Frequency / Nyquist"
              size="small"
              value={rawNyquist}
              onChange={(event) => setRawNyquist(event.target.value)}
              error={nyquist.error !== null}
              helperText={nyquist.error ?? '0 for no correction; the response falls towards Nyquist'}
            />
            <SubmitButton
              running={runner.running}
              disabled={!valid || runner.running}
              label="Calculate upper limits"
            />
          </Stack>
        </CardContent>
      }
      result={
        <ResultFrame
          title="Upper limits"
          running={runner.running}
          error={runner.error}
          requestWarnings={runner.warnings}
          result={result}
          rows={rows}
          emptyText="Enter the measured power."
        />
      }
    />
  );
}

const QUANTITY_LABELS: Record<ModulationQuantity, string> = {
  amplitude: 'Amplitude',
  pulsed_fraction: 'Pulsed fraction',
  signal_power: 'Signal power',
};

export function ModulationConversionPanel() {
  const [quantity, setQuantity] = useWorkspaceState<ModulationQuantity>(modulationFields.quantity, 'amplitude');
  const [rawValue, setRawValue] = useWorkspaceState(modulationFields.value, '0.1');
  const [rawCounts, setRawCounts] = useWorkspaceState(modulationFields.counts, '');
  const runner = useAnalysisRunner<ModulationConversionResult>('Modulation Conversion');

  const parsedValue = nonNegative(rawValue, 'Value');
  const value: ParsedField =
    quantity !== 'signal_power' && parsedValue.value !== null && parsedValue.value > 1
      ? { value: null, error: `${QUANTITY_LABELS[quantity]} must be at most 1` }
      : parsedValue;
  const counts = optionalPositive(rawCounts, 'Counts');
  const countsMissing = quantity === 'signal_power' && counts.value === null;
  const valid = value.value !== null && counts.error === null && !countsMissing;

  const submit = (event: FormEvent): void => {
    event.preventDefault();
    if (!valid || runner.running) return;
    const params = {
      quantity,
      value: value.value as number,
      ...(counts.value !== null ? { counts: counts.value } : {}),
    };
    void runner.run(() => statisticsApi.convertModulation(params));
  };

  const result = runner.result;
  const rows = result
    ? [
        { quantity: 'Amplitude', value: result.amplitude, unit: result.units.amplitude },
        { quantity: 'Pulsed fraction', value: result.pulsed_fraction, unit: result.units.pulsed_fraction },
        {
          quantity: 'Signal power',
          value: result.signal_power ?? 'needs counts',
          unit: result.units.signal_power,
        },
      ]
    : [];

  return (
    <LimitLayout
      form={
        <CardContent component="form" onSubmit={submit}>
          <Stack spacing={2}>
            <Typography variant="subtitle2">Amplitude, pulsed fraction and power</Typography>
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
              For a profile p(1 + a sin x): pulsed fraction 2a / (1 + a), and a signal power of
              N a² / 2 for N counts.
            </Typography>
            <FormControl size="small" fullWidth>
              <InputLabel id="conversion-quantity-label">Convert from</InputLabel>
              <Select
                labelId="conversion-quantity-label"
                label="Convert from"
                value={quantity}
                onChange={(event) => setQuantity(event.target.value as ModulationQuantity)}
              >
                {(Object.keys(QUANTITY_LABELS) as ModulationQuantity[]).map((option) => (
                  <MenuItem key={option} value={option}>{QUANTITY_LABELS[option]}</MenuItem>
                ))}
              </Select>
            </FormControl>
            <TextField
              label="Value"
              size="small"
              value={rawValue}
              onChange={(event) => setRawValue(event.target.value)}
              error={value.error !== null}
              helperText={
                value.error ??
                (quantity === 'signal_power' ? 'Leahy-normalised signal power' : 'Between 0 and 1')
              }
            />
            <TextField
              label="Counts (needed for signal power)"
              size="small"
              value={rawCounts}
              onChange={(event) => setRawCounts(event.target.value)}
              error={counts.error !== null}
              helperText={counts.error ?? 'Photons in the light curve'}
            />
            {countsMissing && (
              <Alert severity="info">A signal power converts to an amplitude only with counts.</Alert>
            )}
            <SubmitButton running={runner.running} disabled={!valid || runner.running} label="Convert" />
          </Stack>
        </CardContent>
      }
      result={
        <ResultFrame
          title="Converted modulation"
          running={runner.running}
          error={runner.error}
          requestWarnings={runner.warnings}
          result={result}
          rows={rows}
          emptyText="Enter an amplitude, pulsed fraction or signal power."
        />
      }
    />
  );
}
