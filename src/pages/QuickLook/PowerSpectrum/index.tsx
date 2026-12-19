import { nameError } from '@/utils/derivedName';
import { frequencyLabel, powerAxisTitle, rebinRestriction } from '@/utils/frequencyBinning';
import Multitaper from './Multitaper';
import GtiPeriodogram from './GtiPeriodogram';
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
import type { ApiResponse } from '@/api/client';
import { parsePositiveNumber } from '@/utils/numbers';

const form = quickLookFields.PowerSpectrum;

const NORM_OPTIONS = ['leahy', 'frac', 'abs', 'none'];

const PowerSpectrumPage: React.FC = () => {
  const [eventList, setEventList] = useWorkspaceState(form.eventList, '');
  const [datasetId, setDatasetId] = useWorkspaceState('QuickLook/PowerSpectrum:datasetId', '');
  const eventIdentity = datasetId ? { expected_dataset_id: datasetId } : {};
  const selectEvents = React.useCallback((name: string) => {
    if (!name) setDatasetId('');
    setEventList(name);
  }, [setDatasetId, setEventList]);
  const { draft: selectionDraft, setDraft: setSelectionDraft, selection, error: selectionError } =
    useEventSelection(form.selection);
  const [source, setSource] = useWorkspaceState<'event_list' | 'lightcurve'>(form.source, 'event_list');
  const [lightcurveName, setLightcurveName] = useWorkspaceState(form.lightcurve, '');
  const [lightcurveId, setLightcurveId] = useWorkspaceState(form.lightcurveId, '');
  const fromLightcurve = source === 'lightcurve';
  const { id: curveId, available: curveAvailable } = useSelectedLightcurve(lightcurveName, lightcurveId, fromLightcurve);
  const lightcurveIdentity = curveId ? { expected_lightcurve_id: curveId } : {};
  const [dt, setDt] = useWorkspaceState(form.dt, '0.0625');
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
  const { result, running, error, warnings, run, runWithProgress, job, resultInputs, resultIdentity, resultStatus, resultStale, backendAvailable } = useAnalysisRunner<PowerSpectrumData>('Power Spectrum');
  const spectrumJob = useSpectrumJob<PowerSpectrumData>('power-spectrum', running, job);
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
  const rebinNum = parsePositiveNumber(rebinFactor);
  const sourceReady = fromLightcurve
    ? curveAvailable
    : selectionError === null && eventList !== '' && dtNum !== null;
  const outputError = outputName === '' ? null : nameError(outputName);
  const rebinNameError = nameError(rebinOutputName);
  const canRun = outputError === null && sourceReady && !running && backendAvailable;
  const rebinIssue = rebinRestriction(result, resultInputs);
  const rebinValid = logRebin ? rebinNum !== null : rebinNum !== null && rebinNum > 1;

  const createParams = fromLightcurve
    ? {
      lightcurve_name: lightcurveName, ...lightcurveIdentity,
      norm,
      output_name: outputName || undefined,
    }
    : {
      event_list_name: eventList, ...eventIdentity,
      ...(selection ? { selection } : {}),
      dt: dtNum,
      norm,
      output_name: outputName || undefined,
    };
  const creationInputs = { operation: 'power_spectrum', ...createParams };
  const binLabel = result ? frequencyLabel(result, resultInputs) : null;
  const currentInputs = resultInputs?.operation === 'rebin_spectrum'
    ? { ...resultInputs, rebin_factor: rebinNum, log: logRebin, creation_inputs: creationInputs }
    : isDerivedSpectrumOperation(resultInputs?.operation)
      ? { ...resultInputs, creation_inputs: creationInputs }
      : creationInputs;

  const sendTo = result && !resultStale && backendAvailable ? spectrumSendTo(resultInputs, 'power_spectrum', ['averaged', 'dynamical'], result.inputs) : null;

  const handleRun = (): void => {
    if (!canRun) return;
    const output_name = outputName || undefined;
    const params = fromLightcurve
      ? { lightcurve_name: lightcurveName, ...lightcurveIdentity, norm, output_name }
      : {
        event_list_name: eventList, ...eventIdentity,
        ...(selection ? { selection } : {}),
        dt: dtNum ?? undefined,
        norm,
        output_name,
      };
    void runWithProgress(spectrumJob.execute(params, () => spectrumApi.createPowerSpectrum(params)), { operation: 'power_spectrum', ...params });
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
      title="Power Spectrum"
      description={fromLightcurve
        ? 'Compute a single (non-averaged) power spectrum from a stored light curve'
        : 'Compute a single (non-averaged) power spectrum from an event list'}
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
                  onChange={(_event, value: 'event_list' | 'lightcurve' | null) => {
                    if (value) setSource(value);
                  }}
                  aria-label="Source"
                >
                  <ToggleButton value="event_list">Event list</ToggleButton>
                  <ToggleButton value="lightcurve">Light curve</ToggleButton>
                </ToggleButtonGroup>
                {fromLightcurve ? (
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
                  placeholder={eventList ? `${eventList}_ps` : ''}
                  error={outputError !== null}
                  helperText={outputError ?? 'Required to enable rebinning'}
                />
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
          {fromLightcurve && <GtiPeriodogram name={lightcurveName} id={curveAvailable && curveId ? curveId : ''} norm={norm} />}
          {fromLightcurve && <Multitaper name={lightcurveName} id={curveAvailable && curveId ? curveId : ''} norm={norm} />}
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
                    Choose {fromLightcurve ? 'a light curve' : 'an event list'} and compute a power spectrum.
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

export default PowerSpectrumPage;
