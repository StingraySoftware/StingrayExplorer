import PeakSearch from './PeakSearch';
import React, { useEffect } from 'react';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Divider,
  FormControlLabel,
  Stack,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useWorkspaceState } from '@/api/workspaceSession';
import {
  spectrumApi,
  type ModulationUpperLimitData,
  type PowerSpectrumData,
  type SignificantPowerRow,
  type SignificantPowersData,
} from '@/api/spectrumApi';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';
import { useSpectrumDiagnostic } from '@/hooks/useSpectrumDiagnostic';

/** Significant powers and the detection level, in the spectrum's normalisation. */
export interface SignificanceMarkers {
  points: Array<{ frequency: number; power: number }>;
  detectionLevel: number | null;
  threshold: number;
}

export interface SpectrumSignificanceProps {
  /** Prefix for this page's persisted form fields. */
  workspaceKey: string;
  /** Name of the stored spectrum on display. */
  spectrumName: string;
  resultId?: string;
  spectrum?: PowerSpectrumData | null;
  norm?: string;
  whiteNoiseSubtracted: boolean;
  /** Whether the displayed spectrum is still the stored, current one. */
  available: boolean;
  running: boolean;
  /** The significant powers to mark on the plot, or null for none. */
  onMarkersChange: (markers: SignificanceMarkers | null) => void;
}

function shortNumber(value: number, digits = 6): string {
  return Number(value.toPrecision(digits)).toString();
}

function formatProbability(row: SignificantPowerRow): string {
  if (row.p_value !== null && row.p_value > 0) return row.p_value.toExponential(2);
  return row.log_p_value === null ? '—' : `ln p = ${row.log_p_value.toFixed(1)}`;
}

function percent(confidence: number): string {
  return `${Math.round(confidence * 1000) / 10} %`;
}

const SpectrumSignificance: React.FC<SpectrumSignificanceProps> = ({
  workspaceKey,
  spectrumName,
  resultId,
  spectrum,
  norm,
  whiteNoiseSubtracted,
  available,
  running,
  onMarkersChange,
}) => {
  const key = (field: string) => `${workspaceKey}:significance:${field}`;
  const [rawThreshold, setRawThreshold] = useWorkspaceState(key('threshold'), '0.01');
  const [trialCorrection, setTrialCorrection] = useWorkspaceState(key('trialCorrection'), true);
  const [showMarkers, setShowMarkers] = useWorkspaceState(key('showMarkers'), true);
  const [minFreq, setMinFreq] = useWorkspaceState(key('minFreq'), '');
  const [maxFreq, setMaxFreq] = useWorkspaceState(key('maxFreq'), '');
  const [rawConfidence, setRawConfidence] = useWorkspaceState(key('confidence'), '0.95');
  const diagnosticSource = {
    workspaceKey, spectrumName, resultId, available: available && !running && !whiteNoiseSubtracted,
  };
  const foundDiagnostic = useSpectrumDiagnostic<SignificantPowersData>({ ...diagnosticSource, kind: 'significance' });
  const limitDiagnostic = useSpectrumDiagnostic<ModulationUpperLimitData>({ ...diagnosticSource, kind: 'modulation-upper-limit' });
  const { data: found, warnings: foundWarnings, error: foundError, loading: searching } = foundDiagnostic;
  // Keep the table stable while the reopened project's catalogue is loading.
  // Identity controls the displayed data, availability controls new actions.
  const peakSource = spectrum?.result_id && spectrum.result_id === found?.result_id &&
    spectrum.name === found.name ? spectrum : null;
  const { data: limit, warnings: limitWarnings, error: limitError, loading: limiting } = limitDiagnostic;

  useEffect(() => {
    if (!showMarkers || found === null) {
      onMarkersChange(null);
      return;
    }
    onMarkersChange({
      points: found.rows
        .filter((row) => row.power !== null)
        .map((row) => ({ frequency: row.frequency, power: row.power as number })),
      detectionLevel: found.detection_level_in_norm,
      threshold: found.threshold,
    });
    return () => onMarkersChange(null);
  }, [showMarkers, found, onMarkersChange]);

  const busy = running || !available || whiteNoiseSubtracted || !resultId;
  const threshold = parsePositiveNumber(rawThreshold);
  const thresholdValid = threshold !== null && threshold <= 1;
  const confidence = parsePositiveNumber(rawConfidence);
  const confidenceValid = confidence !== null && confidence < 1;
  const minNum = minFreq.trim() === '' ? null : parseNumber(minFreq);
  const maxNum = maxFreq.trim() === '' ? null : parsePositiveNumber(maxFreq);
  const bandValid =
    (minFreq.trim() === '' || (minNum !== null && minNum >= 0)) &&
    (maxFreq.trim() === '' || maxNum !== null) &&
    (minNum === null || maxNum === null || minNum < maxNum);
  const identity = { name: spectrumName, expected_result_id: resultId };

  const handleSearch = async (): Promise<void> => {
    if (busy || !thresholdValid || threshold === null) return;
    const params = { ...identity, threshold, trial_correction: trialCorrection };
    await foundDiagnostic.run(() => spectrumApi.significantPowers(params), params,
      'The significances could not be computed');
  };

  const handleLimit = async (): Promise<void> => {
    if (busy || !bandValid || !confidenceValid || confidence === null) return;
    const params = {
      ...identity, ...(minNum !== null ? { min_freq: minNum } : {}),
      ...(maxNum !== null ? { max_freq: maxNum } : {}), confidence,
    };
    await limitDiagnostic.run(() => spectrumApi.modulationUpperLimit(params), params,
      'The upper limit could not be computed');
  };

  return (
    <Stack spacing={2}>
      <Divider />
      <Typography variant="subtitle2">Significance and limits</Typography>
      {whiteNoiseSubtracted && (
        <Alert severity="info">
          These statistics need the spectrum as it was before its white noise was subtracted.
        </Alert>
      )}
      <TextField
        label="False-alarm probability"
        size="small"
        value={rawThreshold}
        onChange={(event) => setRawThreshold(event.target.value)}
        error={!thresholdValid}
        helperText={thresholdValid ? 'Report powers with p below this' : 'Between 0 and 1'}
      />
      <FormControlLabel
        control={
          <Switch
            size="small"
            checked={trialCorrection}
            onChange={(event) => setTrialCorrection(event.target.checked)}
          />
        }
        label="Correct for every frequency bin"
      />
      <Button
        variant="outlined"
        disabled={busy || searching || !thresholdValid}
        startIcon={searching ? <CircularProgress size={16} color="inherit" /> : undefined}
        onClick={() => void handleSearch()}
      >
        Find significant powers
      </Button>
      {foundError && <Alert severity="warning">{foundError}</Alert>}
      {found && (
        <Stack spacing={1} aria-label="Significant powers result">
          <Typography variant="body2">
            {found.n_significant === 0
              ? `No power is below p = ${found.threshold} (${found.p_value_scope}).`
              : `${found.n_significant} of ${found.n_bins} bins below p = ${found.threshold} (${found.p_value_scope})`}
          </Typography>
          {found.detection_level !== null && (
            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
              Detection level {found.detection_level.toPrecision(3)} (Leahy)
              {found.converted_to_leahy && found.detection_level_in_norm !== null
                ? `, ${found.detection_level_in_norm.toPrecision(3)} (${found.norm})`
                : ''}
            </Typography>
          )}
          {found.rows.length > 0 && (
            <Box sx={{ maxHeight: 240, overflow: 'auto' }}>
              <Table size="small" stickyHeader aria-label="Significant powers" sx={{
                '& .MuiTableCell-root': {
                  px: 0.5, fontSize: '0.8125rem', fontVariantNumeric: 'tabular-nums',
                  overflowWrap: 'anywhere',
                },

              }}>
                <TableHead>
                  <TableRow>
                    <TableCell>f (Hz)</TableCell>
                    <TableCell>Power</TableCell>
                    <TableCell>p</TableCell>
                    <TableCell>σ</TableCell>
                  </TableRow>
                </TableHead>
                {found.rows.map((row) => (
                  <TableBody key={row.index}>
                    <TableRow>
                      <TableCell>{shortNumber(row.frequency)}</TableCell>
                      <TableCell>{row.power === null ? '—' : row.power.toPrecision(3)}</TableCell>
                      <TableCell>{formatProbability(row)}</TableCell>
                      <TableCell>{row.sigma === null ? '—' : row.sigma.toPrecision(3)}</TableCell>
                    </TableRow>
                    {peakSource && (
                      <TableRow>
                        <TableCell colSpan={4} sx={{ py: 0.5 }}>
                          <PeakSearch disabled={busy} spectrum={peakSource} frequency={row.frequency} />
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                ))}
              </Table>
            </Box>
          )}
          {found.n_significant > found.rows.length && (
            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
              Showing the {found.rows.length} most significant.
            </Typography>
          )}
          <Typography variant="caption" sx={{ color: 'text.secondary' }}>
            {found.assumption}
          </Typography>
          <FormControlLabel
            control={
              <Switch
                size="small"
                checked={showMarkers}
                onChange={(event) => setShowMarkers(event.target.checked)}
              />
            }
            label="Mark on plot"
          />
          {foundWarnings.map((warning) => (
            <Alert key={warning} severity="warning">{warning}</Alert>
          ))}
        </Stack>
      )}

      <Typography variant="body2" sx={{ color: 'text.secondary' }}>
        Upper limit on a sinusoidal modulation, from the highest power in a band (empty for the
        whole spectrum).
      </Typography>
      <Box role="group" aria-label="Modulation search band" sx={{
        display: 'grid', gap: 1, gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 160px), 1fr))',
      }}>
        <TextField
          label="Search from (Hz)"
          size="small"
          value={minFreq}
          onChange={(event) => setMinFreq(event.target.value)}
          error={!bandValid && minFreq !== ''}
        />
        <TextField
          label="Search to (Hz)"
          size="small"
          value={maxFreq}
          onChange={(event) => setMaxFreq(event.target.value)}
          error={!bandValid && maxFreq !== ''}
        />
      </Box>
      <TextField
        label="Confidence"
        size="small"
        value={rawConfidence}
        onChange={(event) => setRawConfidence(event.target.value)}
        error={!confidenceValid}
        helperText={confidenceValid ? undefined : 'Between 0 and 1'}
      />
      <Button
        variant="outlined"
        disabled={busy || limiting || !bandValid || !confidenceValid}
        startIcon={limiting ? <CircularProgress size={16} color="inherit" /> : undefined}
        onClick={() => void handleLimit()}
      >
        Compute upper limit
      </Button>
      {limitError && <Alert severity="warning">{limitError}</Alert>}
      {limit && (
        <Stack spacing={0.5} aria-label="Modulation upper limit result">
          <Typography variant="body2">
            {limit.amplitude_upper_limit === null || limit.pulsed_fraction_upper_limit === null
              ? 'No upper limit is reported for this spectrum.'
              : `Amplitude < ${limit.amplitude_upper_limit.toPrecision(3)}, pulsed fraction < ${(
                  100 * limit.pulsed_fraction_upper_limit
                ).toPrecision(3)} % (${percent(limit.confidence)} confidence)`}
          </Typography>
          <Typography variant="caption" sx={{ color: 'text.secondary' }}>
            From the highest power {limit.peak_leahy_power.toPrecision(3)} (Leahy) at{' '}
            {shortNumber(limit.peak_frequency)} Hz, M = {limit.m},{' '}
            {limit.n_photons_per_segment.toPrecision(4)} photons per spectrum
            {norm && norm !== 'leahy' ? `; ${norm} powers were converted to Leahy` : ''}.
          </Typography>
          {limitWarnings.map((warning) => (
            <Alert key={warning} severity="warning">{warning}</Alert>
          ))}
        </Stack>
      )}
    </Stack>
  );
};

export default SpectrumSignificance;
