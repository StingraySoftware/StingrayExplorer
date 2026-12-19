import { nameError } from '@/utils/derivedName';
import { frequencyLabel, powerAxisTitle, rebinRestriction } from '@/utils/frequencyBinning';
import { Contributions, useObservations } from './Observations';
import { useSpectrumJob } from '@/hooks/useTimingJob';
import { BACKGROUND_CANCELLED_MESSAGE } from '@/api/backgroundJobs';
import { quickLookFields } from '@/api/quickLookFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import React, { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Divider,
  FormControl,
  FormControlLabel,
  Grid,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Switch,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import EventListSelector from '@/components/analysis/EventListSelector';
import LightcurveSelector, { useSelectedLightcurve } from '@/components/analysis/LightcurveSelector';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import SendToMenu from '@/components/analysis/SendToMenu';
import PowerSpectrumToolkit, {
  isDerivedSpectrumOperation,
  RebinPresets,
  spectrumLayout,
} from '@/components/analysis/PowerSpectrumToolkit';
import SpectrumSignificance, {
  type SignificanceMarkers,
} from '@/components/analysis/SpectrumSignificance';
import { spectrumSendTo } from '@/utils/sendTo';
import { useEventSelection } from '@/hooks/useEventSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { spectrumApi, PowerSpectrumData } from '@/api/spectrumApi';
import { apiClient, type ApiResponse } from '@/api/client';
import { parsePositiveNumber } from '@/utils/numbers';

const form = quickLookFields.AvgPowerSpectrum;

const NORM_OPTIONS = ['leahy', 'frac', 'abs', 'none'];

const AvgPowerSpectrumPage: React.FC = () => {
  const [eventList, setEventList] = useWorkspaceState(form.eventList, '');
  const [datasetId, setDatasetId] = useWorkspaceState('QuickLook/AvgPowerSpectrum:datasetId', '');
  const eventIdentity = datasetId ? { expected_dataset_id: datasetId } : {};
  const selectEvents = React.useCallback((name: string) => {
    if (!name) setDatasetId('');
    setEventList(name);
  }, [setDatasetId, setEventList]);
  const { draft: selectionDraft, setDraft: setSelectionDraft, selection, error: selectionError } =
    useEventSelection(form.selection);
  const [source, setSource] = useWorkspaceState<'event_list' | 'lightcurve' | 'observations'>(form.source, 'event_list');
  const [lightcurveName, setLightcurveName] = useWorkspaceState(form.lightcurve, '');
  const [lightcurveId, setLightcurveId] = useWorkspaceState(form.lightcurveId, '');
  const fromLightcurve = source === 'lightcurve';
  const { id: curveId, available: curveAvailable } = useSelectedLightcurve(lightcurveName, lightcurveId, fromLightcurve);
  const lightcurveIdentity = curveId ? { expected_lightcurve_id: curveId } : {};
  const pooling = source === 'observations';
  const observations = useObservations(pooling);
  const [dt, setDt] = useWorkspaceState(form.dt, '0.0625');
  const [segmentSize, setSegmentSize] = useWorkspaceState(form.segmentSize, '16');
  const [streamSegments, setStreamSegments] = useWorkspaceState('QuickLook/AvgPowerSpectrum:streamSegments', false);
  const streaming = streamSegments && !fromLightcurve ? { stream_segments: true } : {};
  const [norm, setNorm] = useWorkspaceState(form.norm, 'leahy');
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');
  const [logX, setLogX] = useWorkspaceState(form.logX, true);
  const [logY, setLogY] = useWorkspaceState(form.logY, true);
  const [rebinFactor, setRebinFactor] = useWorkspaceState(form.rebinFactor, '0.02');
  const [logRebin, setLogRebin] = useWorkspaceState(form.logRebin, true);
  const [rebinOutputName, setRebinOutputName] = useWorkspaceState(form.rebinOutputName, '');
  const [noiseLevel, setNoiseLevel] = React.useState<number | null>(null);
  const [markers, setMarkers] = React.useState<SignificanceMarkers | null>(null);
  const queryClient = useQueryClient();
  const { result, running, error, warnings, run, runWithProgress, job, resultInputs, resultIdentity, resultStatus, resultStale, backendAvailable } = useAnalysisRunner<PowerSpectrumData>('Averaged Power Spectrum');
  const spectrumJob = useSpectrumJob<PowerSpectrumData>('averaged-power-spectrum', running, job);
  const scientificWarnings = [...new Set([...warnings, ...(result?.warnings ?? [])])];

  const lastStoredName = result?.name ?? null;
  const existingSpectra = useQuery({
    queryKey: ['spectra'],
    enabled: lastStoredName !== null && backendAvailable && !resultStale,
    staleTime: 0,
    refetchInterval: 5_000,
    queryFn: async () => {
      const response = await spectrumApi.listSpectra();
      if (!response.success) throw new Error(response.error || response.message);
      return response.data ?? [];
    },
  });
  const matchingStoredResult = existingSpectra.data?.some((spectrum) =>
    spectrum.name === lastStoredName &&
    (result?.result_id === undefined || spectrum.result_id === result.result_id)
  ) ?? false;
  const storedResultAvailable = backendAvailable && !resultStale && existingSpectra.isSuccess && matchingStoredResult;
  const backingResultMissing = lastStoredName !== null && !resultStale &&
    existingSpectra.isSuccess && !existingSpectra.isFetching && !matchingStoredResult;

  const suggestedFor = React.useRef(result);
  useEffect(() => {
    if (!result || suggestedFor.current === result) return;
    suggestedFor.current = result;
    void queryClient.invalidateQueries({ queryKey: ['spectra'] });
    setRebinOutputName(result.name
      ? `${result.name.slice(0, 43)}_r_${result.result_id?.slice(0, 8) ?? 'derived'}`
      : '');
  }, [result, queryClient, setRebinOutputName]);

  const dtNum = parsePositiveNumber(dt);
  const segNum = parsePositiveNumber(segmentSize);
  const rebinNum = parsePositiveNumber(rebinFactor);
  const sourceReady = pooling ? observations.ready : fromLightcurve
    ? curveAvailable
    : selectionError === null && eventList !== '' && dtNum !== null;
  const outputError = outputName === '' ? null : nameError(outputName);
  const rebinNameError = nameError(rebinOutputName);
  const canRun = outputError === null && sourceReady && segNum !== null && !running && backendAvailable;
  const rebinIssue = rebinRestriction(result, resultInputs);
  const rebinValid = logRebin ? rebinNum !== null : rebinNum !== null && rebinNum > 1;

  const createParams = pooling
    ? { ...observations.params, segment_size: segNum, norm, output_name: outputName || undefined }
    : fromLightcurve
    ? {
      lightcurve_name: lightcurveName, ...lightcurveIdentity,
      segment_size: segNum,
      norm,
      output_name: outputName || undefined,
    }
    : {
      event_list_name: eventList, ...eventIdentity, ...streaming,
      ...(selection ? { selection } : {}),
      dt: dtNum,
      segment_size: segNum,
      norm,
      output_name: outputName || undefined,
    };
  const creationInputs = { operation: 'averaged_power_spectrum', ...createParams };
  const binLabel = result ? frequencyLabel(result, resultInputs) : null;
  const currentInputs = resultInputs?.operation === 'rebin_spectrum'
    ? { ...resultInputs, rebin_factor: rebinNum, log: logRebin, creation_inputs: creationInputs }
    : isDerivedSpectrumOperation(resultInputs?.operation)
      ? { ...resultInputs, creation_inputs: creationInputs }
      : creationInputs;

  const sendTo = result && !resultStale && backendAvailable ? spectrumSendTo(resultInputs, 'averaged_power_spectrum', ['dynamical'], result.inputs) : null;

  const handleRun = (): void => {
    if (!canRun || !segNum) return;
    const output_name = outputName || undefined;
    if (pooling) {
      const endpoint = '/api/spectrum/observation-average';
      void runWithProgress(spectrumJob.execute(createParams,
        () => apiClient.post<PowerSpectrumData>(endpoint, createParams),
        body => apiClient.post<{ job_id: string }>(endpoint, { ...body, background: true }),
      ), creationInputs);
      return;
    }
    const params = fromLightcurve
      ? { lightcurve_name: lightcurveName, ...lightcurveIdentity, segment_size: segNum, norm, output_name }
      : {
        event_list_name: eventList, ...eventIdentity, ...streaming,
        ...(selection ? { selection } : {}),
        dt: dtNum ?? undefined,
        segment_size: segNum,
        norm,
        output_name,
      };
    void runWithProgress(spectrumJob.execute(params, () => spectrumApi.createAveragedPowerSpectrum(params)), { operation: 'averaged_power_spectrum', ...params });
  };

  const handleRebin = (): void => {
    if (rebinIssue || !lastStoredName || !rebinNum || !storedResultAvailable || rebinNameError !== null) return;
    const params = {
      name: lastStoredName,
      expected_result_id: result?.result_id,
      rebin_factor: rebinNum,
      log: logRebin,
      output_name: rebinOutputName,
    };
    const originalInputs = isDerivedSpectrumOperation(resultInputs?.operation)
      ? resultInputs?.creation_inputs : resultInputs;
    void run(() => spectrumApi.rebinSpectrum(params), {
      operation: 'rebin_spectrum',
      ...params,
      creation_inputs: originalInputs,
    });
  };

  const handleDerive = React.useCallback((
    call: () => Promise<ApiResponse<PowerSpectrumData>>,
    inputs: Record<string, unknown>
  ): void => {
    const originalInputs = isDerivedSpectrumOperation(resultInputs?.operation)
      ? resultInputs?.creation_inputs : resultInputs;
    void run(call, { ...inputs, creation_inputs: originalInputs });
  }, [resultInputs, run]);

  // A noise-subtracted spectrum has zero and negative powers that a log axis
  // would silently drop, so its power axis is drawn linear.
  const hasNonPositivePower = result?.power.some((value) => value !== null && value <= 0) ?? false;
  const logPower = logY && !hasNonPositivePower;
  const plotData: Data[] = result
    ? [
        {
          x: result.freq,
          y: result.power,
          type: 'scattergl',
          mode: 'lines',
          name: 'Power',
          line: { color: '#00d4aa', width: 1 },
        },
        ...(noiseLevel !== null && result.freq.length > 0
          ? [{
              x: [result.freq[0], result.freq[result.freq.length - 1]],
              y: [noiseLevel, noiseLevel],
              type: 'scatter',
              mode: 'lines',
              name: 'White-noise level',
              line: { color: '#ff9800', width: 1.5, dash: 'dash' },
            } satisfies Data]
          : []),
        ...(markers !== null && markers.points.length > 0
          ? [{
              x: markers.points.map((point) => point.frequency),
              y: markers.points.map((point) => point.power),
              type: 'scatter',
              mode: 'markers',
              name: 'Significant powers',
              marker: { color: '#e91e63', size: 8, symbol: 'circle-open' },
            } satisfies Data]
          : []),
        ...(markers?.detectionLevel != null && result.freq.length > 0
          ? [{
              x: [result.freq[0], result.freq[result.freq.length - 1]],
              y: [markers.detectionLevel, markers.detectionLevel],
              type: 'scatter',
              mode: 'lines',
              name: `Detection level (p = ${markers.threshold})`,
              line: { color: '#e91e63', width: 1, dash: 'dot' },
            } satisfies Data]
          : []),
      ]
    : [];

  return (
    <PageTemplate
      title="Averaged Power Spectrum"
      description="Welch-style averaged power spectrum over fixed-length segments"
      category="Frequency Domain"
      status="ready"
    >
      <Grid container spacing={3} sx={spectrumLayout}>
        <Grid size={12}>
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={2}>
                <Typography variant="subtitle2">Parameters</Typography>
                <ToggleButtonGroup
                  size="small"
                  exclusive
                  fullWidth
                  value={source}
                  onChange={(_event, value: 'event_list' | 'lightcurve' | 'observations' | null) => {
                    if (value) setSource(value);
                  }}
                  aria-label="Source"
                  sx={{ flexWrap: 'wrap' }}
                >
                  <ToggleButton value="event_list">Event list</ToggleButton>
                  <ToggleButton value="lightcurve">Light curve</ToggleButton>
                  <ToggleButton value="observations">Observations</ToggleButton>
                </ToggleButtonGroup>
                {pooling ? observations.controls : fromLightcurve ? (
                  <>
                    <LightcurveSelector
                      label="Light curve"
                      value={lightcurveName}
                      expectedResultId={curveId}
                      onChange={(name, id) => { setLightcurveId(id ?? ''); setLightcurveName(name); }}
                    />
                    <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                      Uses the light curve&apos;s own bins; rebin it on the Light Curve page to
                      change dt.
                    </Typography>
                  </>
                ) : (
                  <>
                    <EventListSelector
                      label="Event list"
                      value={eventList}
                      expectedDatasetId={datasetId}
                      onDatasetIdChange={setDatasetId}
                      onChange={selectEvents}
                    />
                    <EventSelectionField
                      eventListName={eventList}
                      value={selectionDraft}
                      onChange={setSelectionDraft}
                    />
                    <TextField
                      label="Time bin dt (s)"
                      size="small"
                      value={dt}
                      onChange={(e) => setDt(e.target.value)}
                      error={dt !== '' && dtNum === null}
                      helperText={dt !== '' && dtNum === null ? 'Must be a positive number' : ' '}
                    />
                  </>
                )}
                <TextField
                  label="Segment size (s)"
                  size="small"
                  value={segmentSize}
                  onChange={(e) => setSegmentSize(e.target.value)}
                  error={segmentSize !== '' && segNum === null}
                  helperText={segmentSize !== '' && segNum === null ? 'Must be a positive number' : ' '}
                />
                <FormControl size="small">
                  <InputLabel id="ps-norm-label">Normalization</InputLabel>
                  <Select
                    labelId="ps-norm-label"
                    label="Normalization"
                    value={norm}
                    onChange={(e) => setNorm(e.target.value)}
                  >
                    {NORM_OPTIONS.map((n) => (
                      <MenuItem key={n} value={n}>
                        {n}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
                <TextField
                  label="Store as (optional)"
                  size="small"
                  value={outputName}
                  onChange={(e) => setOutputName(e.target.value)}
                  placeholder={pooling ? 'pooled_aps' : eventList ? `${eventList}_aps` : ''}
                  error={outputError !== null}
                  helperText={outputError ?? 'Required to enable rebinning'}
                />
                {!fromLightcurve && !pooling && (
                  <Box>
                    <FormControlLabel
                      label="Stream segments"
                      control={<Switch checked={streamSegments} disabled={running}
                        onChange={(event) => setStreamSegments(event.target.checked)} />}
                    />
                    {streamSegments && (
                      <Typography variant="caption" component="p" color="text.secondary">
                        Bins the loaded events one segment at a time. The event list stays in memory.
                        Align segment lengths and GTI boundaries with the time bins.
                        A final bin below 99% exposure is discarded.
                      </Typography>
                    )}
                  </Box>
                )}
                {spectrumJob.controls}
                <Button
                  variant="contained"
                  startIcon={running ? <CircularProgress size={16} color="inherit" /> : <PlayArrowIcon />}
                  disabled={!canRun}
                  onClick={handleRun}
                >
                  Compute
                </Button>
              </Stack>

              {lastStoredName && (
                <>
                  <Divider sx={{ my: 2 }} />
                  <Stack spacing={2}>
                    <Typography variant="subtitle2">Rebin '{lastStoredName}'</Typography>
                    {rebinIssue && <Alert severity="info">{rebinIssue}</Alert>}
                    <TextField
                      label={logRebin ? 'Log rebin fraction f' : 'Linear rebin factor (× df)'}
                      size="small"
                      value={rebinFactor}
                      onChange={(e) => setRebinFactor(e.target.value)}
                      error={rebinFactor !== '' && !rebinValid}
                      helperText={logRebin ? 'Each bin grows by (1 + f)' : 'Must be > 1'}
                    />
                    <FormControlLabel
                      control={
                        <Switch
                          checked={logRebin}
                          onChange={(e) => {
                            const checked = e.target.checked;
                            setLogRebin(checked);
                            if (!checked && rebinNum !== null && rebinNum <= 1) {
                              setRebinFactor('2');
                            }
                          }}
                        />
                      }
                      label="Logarithmic"
                    />
                    <RebinPresets
                      disabled={running}
                      onPick={(factor, log) => {
                        setRebinFactor(factor);
                        setLogRebin(log);
                      }}
                    />
                    <TextField
                      label="Store rebinned as"
                      size="small"
                      value={rebinOutputName}
                      onChange={(event) => setRebinOutputName(event.target.value)}
                      error={rebinNameError !== null}
                      helperText={rebinNameError ?? 'Creates a separate stored spectrum available in General I/O.'}
                    />
                    <Button
                      variant="outlined"
                      disabled={!!rebinIssue || !rebinValid || running || !storedResultAvailable || rebinNameError !== null}
                      onClick={handleRebin}
                    >
                      Rebin
                    </Button>
                  </Stack>
                  <Box sx={{ mt: 2 }}>
                    <PowerSpectrumToolkit
                      workspaceKey={form.prefix}
                      spectrumName={lastStoredName}
                      resultId={result?.result_id}
                      norm={result?.norm}
                      whiteNoiseSubtracted={result?.white_noise_subtracted === true}
                      available={storedResultAvailable}
                      running={running}
                      onDerive={handleDerive}
                      onNoiseLevelChange={setNoiseLevel}
                    />
                    <SpectrumSignificance
                      spectrum={result}
                      workspaceKey={form.prefix}
                      spectrumName={lastStoredName}
                      resultId={result?.result_id}
                      norm={result?.norm}
                      whiteNoiseSubtracted={result?.white_noise_subtracted === true}
                      available={storedResultAvailable}
                      running={running}
                      onMarkersChange={setMarkers}
                    />
                  </Box>
                </>
              )}
            </CardContent>
          </Card>
        </Grid>

        <Grid size={12}>
          <Card variant="outlined">
            <CardContent>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', mb: 1 }}>
                <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
                  Result
                </Typography>
                {result && !resultStale && backendAvailable && (sendTo || lastStoredName) && (
                  <SendToMenu
                    actions={sendTo?.actions ?? []}
                    unavailable={sendTo?.unavailable}
                    spectrum={storedResultAvailable ? result : null}
                  />
                )}
                {result?.norm && <Chip size="small" label={`norm: ${result.norm}`} />}
                {result && <Chip size="small" label={`${result.n_freq.toLocaleString()} freqs`} variant="outlined" />}
                {typeof result?.n_segments === 'number' && (
                  <Chip size="small" label={`${result.n_segments} segments`} variant="outlined" />
                )}
                {binLabel && <Chip size="small" label={binLabel} variant="outlined" />}
                <FormControlLabel
                  control={<Switch size="small" checked={logX} onChange={(e) => setLogX(e.target.checked)} />}
                  label="log f"
                />
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={logPower}
                      disabled={hasNonPositivePower}
                      onChange={(e) => setLogY(e.target.checked)}
                    />
                  }
                  label="log P"
                />
              </Box>
              {error && (
                <Alert severity="error" sx={{ mb: 1 }}>
                  {error}
                </Alert>
              )}
              <AnalysisResultIdentity
                latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE}
                exportType={storedResultAvailable ? 'spectrum' : undefined}
                inputs={resultInputs}
                identity={resultIdentity}
                status={resultStatus}
                currentInputs={currentInputs}
                result={result}
              />
              {result && <Contributions result={result} />}
              {scientificWarnings.length > 0 ? (
                <Box sx={{ mb: 1 }}>
                  <UtilityWarnings warnings={scientificWarnings} />
                </Box>
              ) : null}
              {backingResultMissing ? (
                <Alert severity="warning" sx={{ mb: 1 }}>
                  The stored spectrum was deleted or replaced. This plot is a read-only snapshot.
                </Alert>
              ) : null}
              {existingSpectra.isError && lastStoredName && !resultStale ? (
                <Alert severity="warning" sx={{ mb: 1 }}>
                  The stored spectrum could not be verified. Rebinning is unavailable until its list refreshes.
                </Alert>
              ) : null}
              {hasNonPositivePower ? (
                <Typography variant="caption" component="p" sx={{ color: 'text.secondary', mb: 1 }}>
                  The power axis is linear because this spectrum has zero or negative powers.
                </Typography>
              ) : null}
              {result ? (
                <PlotlyChart workspaceKey={form.chart1}                   data={plotData}
                  layout={{
                    xaxis: { title: { text: 'Frequency (Hz)' }, type: logX ? 'log' : 'linear' },
                    yaxis: { title: { text: powerAxisTitle(result) }, type: logPower ? 'log' : 'linear' },
                  }}
                />
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Choose a source and compute a power spectrum.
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

export default AvgPowerSpectrumPage;
