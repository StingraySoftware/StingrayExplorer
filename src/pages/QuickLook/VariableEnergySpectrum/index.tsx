import { useEventJob } from '@/hooks/useTimingJob';
import { BACKGROUND_CANCELLED_MESSAGE } from '@/api/backgroundJobs';
import { quickLookFields } from '@/api/quickLookFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import React, {} from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  FormControlLabel,
  Grid,
  Stack,
  Switch,
  TextField,
  Typography,
  useTheme,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import RmsNoiseNote from '@/components/analysis/RmsNoiseNote';
import EventListSelector from '@/components/analysis/EventListSelector';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import { useEventListInput } from '@/hooks/useEventListInput';
import { useEventSelection } from '@/hooks/useEventSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { varenergyApi, VariableEnergySpectrumData } from '@/api/varenergyApi';
import { parsePositiveNumber } from '@/utils/numbers';

const form = quickLookFields.VariableEnergySpectrum;

/** Shared helper text for a required min/max numeric pair. */
const rangeHelperText = (raw: string, parsed: number | null, inverted: boolean): string => {
  if (raw !== '' && parsed === null) return 'Must be a positive number';
  if (inverted) return 'max must be > min';
  return ' ';
};

const VariableEnergySpectrumPage: React.FC = () => {
  const theme = useTheme();

  const { eventList, selector, identity } = useEventListInput(form);
  const { draft: selectionDraft, setDraft: setSelectionDraft, selection, error: selectionError } =
    useEventSelection(form.selection, { spectral: false });
  const [binTime, setBinTime] = useWorkspaceState(form.binTime, '0.1');
  const [segmentSize, setSegmentSize] = useWorkspaceState(form.segmentSize, '8');
  const [freqMin, setFreqMin] = useWorkspaceState(form.freqMin, '0.1');
  const [freqMax, setFreqMax] = useWorkspaceState(form.freqMax, '1');
  const [energyMin, setEnergyMin] = useWorkspaceState(form.energyMin, '0.5');
  const [energyMax, setEnergyMax] = useWorkspaceState(form.energyMax, '10');
  const [nBands, setNBands] = useWorkspaceState(form.nBands, '5');
  const [logBands, setLogBands] = useWorkspaceState(form.logBands, false);
  const [refMin, setRefMin] = useWorkspaceState(form.refMin, '');
  const [refMax, setRefMax] = useWorkspaceState(form.refMax, '');
  const [logX, setLogX] = useWorkspaceState(form.logX, false);
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');

  const {
    result,
    running,
    error,
    runWithProgress, job,
    resultInputs,
    resultIdentity,
    resultStatus,
    backendAvailable,
    resultStale,
  } = useAnalysisRunner<VariableEnergySpectrumData>(
    'Variable Energy Spectrum'
  );
  const analysisJob = useEventJob<VariableEnergySpectrumData>('varenergy/variable-energy-spectrum', running, job);

  const binTimeNum = parsePositiveNumber(binTime);
  const segNum = parsePositiveNumber(segmentSize);

  const freqMinNum = parsePositiveNumber(freqMin);
  const freqMaxNum = parsePositiveNumber(freqMax);
  const freqRangeInverted =
    freqMinNum !== null && freqMaxNum !== null && freqMaxNum <= freqMinNum;

  const energyMinNum = parsePositiveNumber(energyMin);
  const energyMaxNum = parsePositiveNumber(energyMax);
  const energyRangeInverted =
    energyMinNum !== null && energyMaxNum !== null && energyMaxNum <= energyMinNum;

  const nBandsNum = ((): number | null => {
    const n = Number(nBands);
    return Number.isInteger(n) && n >= 2 ? n : null;
  })();
  const nBandsInvalid = nBands !== '' && nBandsNum === null;

  const refMinNum = parsePositiveNumber(refMin);
  const refMaxNum = parsePositiveNumber(refMax);
  const refPartial = (refMin !== '') !== (refMax !== '');
  const refInverted = refMinNum !== null && refMaxNum !== null && refMaxNum <= refMinNum;
  const refValid =
    !refPartial &&
    !(refMin !== '' && refMinNum === null) &&
    !(refMax !== '' && refMaxNum === null) &&
    !refInverted;

  const refHelperText = (raw: string, parsed: number | null): string => {
    if (raw !== '' && parsed === null) return 'Must be a positive number';
    if (refPartial) return 'Fill both or leave both blank';
    if (refInverted) return 'max must be > min';
    return ' ';
  };

  const currentInputs = {
    ...storeAsParam(outputName),
    operation: 'variable_energy_spectrum',
    event_list_name: eventList, ...identity,
    ...(selection ? { selection } : {}),
    bin_time: binTimeNum,
    segment_size: segNum,
    freq_min: freqMinNum,
    freq_max: freqMaxNum,
    energy_min: energyMinNum,
    energy_max: energyMaxNum,
    n_bands: nBandsNum,
    log_bands: logBands,
    ref_min: refMinNum ?? null,
    ref_max: refMaxNum ?? null,
  };

  const canRun = selectionError === null &&
    storeAsError(outputName) === null &&
    backendAvailable &&
    eventList !== '' &&
    binTimeNum !== null &&
    segNum !== null &&
    freqMinNum !== null &&
    freqMaxNum !== null &&
    !freqRangeInverted &&
    energyMinNum !== null &&
    energyMaxNum !== null &&
    !energyRangeInverted &&
    nBandsNum !== null &&
    refValid &&
    !running;

  const handleRun = (): void => {
    if (!canRun) return;
    if (
      !binTimeNum ||
      !segNum ||
      !freqMinNum ||
      !freqMaxNum ||
      !energyMinNum ||
      !energyMaxNum ||
      !nBandsNum
    ) {
      return;
    }
    const parameters = {
      ...storeAsParam(outputName),
      event_list_name: eventList, ...identity,
      ...(selection ? { selection } : {}),
      bin_time: binTimeNum,
      segment_size: segNum,
      freq_min: freqMinNum,
      freq_max: freqMaxNum,
      energy_min: energyMinNum,
      energy_max: energyMaxNum,
      n_bands: nBandsNum,
      log_bands: logBands,
      ref_min: refMinNum ?? null,
      ref_max: refMaxNum ?? null,
    };
    void runWithProgress(
      analysisJob.execute(parameters, () => varenergyApi.variableEnergySpectrum(parameters)),
      { operation: 'variable_energy_spectrum', ...parameters }
    );
  };

  const energyAxis: { title: { text: string }; type: 'log' | 'linear' } = {
    title: { text: 'Energy (keV)' },
    type: logX ? 'log' : 'linear',
  };

  const countsTraces: Data[] = result
    ? [
        {
          x: result.energy,
          y: result.counts.spectrum,
          type: 'scattergl',
          mode: 'lines+markers',
          error_y: { type: 'data', array: result.counts.error, visible: true },
        } as Data,
      ]
    : [];

  const rmsTraces: Data[] = result
    ? [
        {
          x: result.energy,
          y: result.rms.spectrum,
          type: 'scattergl',
          mode: 'lines+markers',
          error_y: { type: 'data', array: result.rms.error, visible: true },
        } as Data,
      ]
    : [];

  const lagTraces: Data[] = result
    ? [
        {
          x: result.energy,
          y: result.lag.spectrum,
          type: 'scattergl',
          mode: 'lines+markers',
          error_y: { type: 'data', array: result.lag.error, visible: true },
        } as Data,
      ]
    : [];

  return (
    <PageTemplate
      title="Variable Energy Spectrum"
      description="Counts include all selected photons in good time. Fractional rms and lags use complete segments in the selected frequency range."
      category="Energy Dependent Analysis"
      status="ready"
    >
      <Grid container spacing={3}>
        <Grid
          size={{
            xs: 12,
            md: 4,
            lg: 3
          }}>
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={2}>
                <Typography variant="subtitle2">Parameters</Typography>
                <EventListSelector label="Event list" {...selector} />
                <EventSelectionField
                  eventListName={eventList}
                  value={selectionDraft}
                  onChange={setSelectionDraft}
                  spectral={false}
                />
                <TextField
                  label="Time bin dt (s)"
                  size="small"
                  value={binTime}
                  onChange={(e) => setBinTime(e.target.value)}
                  error={binTime !== '' && binTimeNum === null}
                  helperText={binTime !== '' && binTimeNum === null ? 'Must be a positive number' : ' '}
                />
                <TextField
                  label="Segment size (s)"
                  size="small"
                  value={segmentSize}
                  onChange={(e) => setSegmentSize(e.target.value)}
                  error={segmentSize !== '' && segNum === null}
                  helperText={segmentSize !== '' && segNum === null ? 'Must be a positive number' : ' '}
                />
                <Box sx={{ display: 'flex', gap: 1 }}>
                  <TextField
                    label="f min (Hz)"
                    size="small"
                    value={freqMin}
                    onChange={(e) => setFreqMin(e.target.value)}
                    error={(freqMin !== '' && freqMinNum === null) || freqRangeInverted}
                    helperText={rangeHelperText(freqMin, freqMinNum, freqRangeInverted)}
                  />
                  <TextField
                    label="f max (Hz)"
                    size="small"
                    value={freqMax}
                    onChange={(e) => setFreqMax(e.target.value)}
                    error={(freqMax !== '' && freqMaxNum === null) || freqRangeInverted}
                    helperText={rangeHelperText(freqMax, freqMaxNum, freqRangeInverted)}
                  />
                </Box>
                <Typography variant="subtitle2">Energy bands (keV)</Typography>
                <Box sx={{ display: 'flex', gap: 1 }}>
                  <TextField
                    label="E min"
                    size="small"
                    value={energyMin}
                    onChange={(e) => setEnergyMin(e.target.value)}
                    error={(energyMin !== '' && energyMinNum === null) || energyRangeInverted}
                    helperText={rangeHelperText(energyMin, energyMinNum, energyRangeInverted)}
                  />
                  <TextField
                    label="E max"
                    size="small"
                    value={energyMax}
                    onChange={(e) => setEnergyMax(e.target.value)}
                    error={(energyMax !== '' && energyMaxNum === null) || energyRangeInverted}
                    helperText={rangeHelperText(energyMax, energyMaxNum, energyRangeInverted)}
                  />
                </Box>
                <TextField
                  label="Number of bands"
                  size="small"
                  value={nBands}
                  onChange={(e) => setNBands(e.target.value)}
                  error={nBandsInvalid}
                  helperText={nBandsInvalid ? 'Must be an integer ≥ 2' : ' '}
                />
                <FormControlLabel
                  control={
                    <Switch size="small" checked={logBands} onChange={(e) => setLogBands(e.target.checked)} />
                  }
                  label="Log-spaced energy bands"
                />
                <Typography variant="subtitle2">Reference band (optional)</Typography>
                <Box sx={{ display: 'flex', gap: 1 }}>
                  <TextField
                    label="ref min (keV)"
                    size="small"
                    value={refMin}
                    onChange={(e) => setRefMin(e.target.value)}
                    error={!refValid}
                    helperText={refHelperText(refMin, refMinNum)}
                  />
                  <TextField
                    label="ref max (keV)"
                    size="small"
                    value={refMax}
                    onChange={(e) => setRefMax(e.target.value)}
                    error={!refValid}
                    helperText={refHelperText(refMax, refMaxNum)}
                  />
                </Box>
                <StoreAsField value={outputName} onChange={setOutputName} />
                {analysisJob.controls}
                <Button
                  variant="contained"
                  startIcon={running ? <CircularProgress size={16} color="inherit" /> : <PlayArrowIcon />}
                  disabled={!canRun}
                  onClick={handleRun}
                >
                  Compute
                </Button>
              </Stack>
            </CardContent>
          </Card>
        </Grid>

        <Grid
          size={{
            xs: 12,
            md: 8,
            lg: 9
          }}>
          <Card variant="outlined">
            <CardContent>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', mb: 1 }}>
                <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
                  Result
                </Typography>
                {result?.freq_range && (
                  <Chip
                    size="small"
                    variant="outlined"
                    label={`${result.freq_range[0]}–${result.freq_range[1]} Hz`}
                  />
                )}
                {result && (
                  <Chip size="small" variant="outlined" label={`≈ ${result.n_segments_hint} segments`} />
                )}
                {result?.ref_band && (
                  <Chip
                    size="small"
                    variant="outlined"
                    label={`ref ${result.ref_band[0]}–${result.ref_band[1]} keV`}
                  />
                )}
                <FormControlLabel
                  control={<Switch size="small" checked={logX} onChange={(e) => setLogX(e.target.checked)} />}
                  label="log E"
                />
              </Box>
              <StoredResultNotice
                name={resultInputs?.output_name}
                resultId={resultIdentity?.resultId}
                kind="variable_energy_spectrum"
                stale={resultStale}
                backendAvailable={backendAvailable}
              />
              <AnalysisResultIdentity
                latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE}
                inputs={resultInputs}
                identity={resultIdentity}
                status={resultStatus}
                currentInputs={currentInputs}
              />
              {error && (
                <Alert severity="error" sx={{ mb: 1 }}>
                  {error}
                </Alert>
              )}
              {result && result.warnings.length > 0 && (
                <Alert severity="warning" sx={{ mb: 1 }}>
                  <Stack spacing={0.5}>
                    {result.warnings.map((w, i) => (
                      <Typography key={i} variant="body2">
                        {w}
                      </Typography>
                    ))}
                  </Stack>
                </Alert>
              )}
              {result ? (
                <Stack spacing={3}>
                  <Box>
                    <Typography variant="subtitle2" gutterBottom>
                      Counts vs energy
                    </Typography>
                    <PlotlyChart workspaceKey={form.chart1}                       data={countsTraces}
                      layout={{
                        xaxis: energyAxis,
                        // Linear, not log: CountSpectrum legitimately returns 0 for an
                        // energy band with no photons, and a log axis silently drops
                        // those points (or the whole trace, if every band is empty).
                        yaxis: { title: { text: 'Counts (ct)' }, type: 'linear' },
                      }}
                      height={280}
                    />
                  </Box>
                  <Box>
                    <Typography variant="subtitle2" gutterBottom>
                      Fractional rms vs energy
                    </Typography>
                    {result.rms.spectrum.some(Number.isFinite) ? (
                      <>
                        <PlotlyChart workspaceKey={form.chart2} data={rmsTraces}
                          layout={{
                            xaxis: energyAxis,
                            yaxis: { title: { text: 'Fractional rms' } },
                          }}
                          height={280}
                        />
                        <RmsNoiseNote />
                      </>
                    ) : (
                      <Typography role="status" color="text.secondary">
                        No finite fractional rms values in the selected energy bands.
                        Check photon counts per complete segment.
                      </Typography>
                    )}
                  </Box>
                  <Box>
                    <Typography variant="subtitle2" gutterBottom>
                      Lag vs energy
                    </Typography>
                    {result.lag.spectrum.some(Number.isFinite) ? (
                      <PlotlyChart workspaceKey={form.chart3} data={lagTraces}
                        layout={{
                          xaxis: energyAxis,
                          yaxis: { title: { text: 'Lag (s)' } },
                          shapes: [
                            {
                              type: 'line',
                              xref: 'paper',
                              x0: 0,
                              x1: 1,
                              yref: 'y',
                              y0: 0,
                              y1: 0,
                              line: { color: theme.palette.divider, width: 1, dash: 'dash' },
                            },
                          ],
                        }}
                        height={280}
                      />
                    ) : (
                      <Typography role="status" color="text.secondary">
                        No finite lag values in the selected energy bands.
                        Check that both bands have photons in the same complete segments.
                      </Typography>
                    )}
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>
                      The reference band affects only the lag panel.
                    </Typography>
                  </Box>
                </Stack>
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Choose an event list and compute the variable-energy spectrum.
                  </Typography>
                </Box>
              )}
            </CardContent>
          </Card>
        </Grid>
      </Grid>
    </PageTemplate>
  );
};

export default VariableEnergySpectrumPage;
