import { powerAxisTitle, rebinRestriction } from '@/utils/frequencyBinning';
import { storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { nameError } from '@/utils/derivedName';
import DynamicCross from './DynamicCross';
import CrossProducts from '@/components/analysis/CrossProducts';
import { useCurvePair } from '@/hooks/useCurvePair';
import { useSpectrumJob } from '@/hooks/useTimingJob';
import { BACKGROUND_CANCELLED_MESSAGE } from '@/api/backgroundJobs';
import { quickLookFields } from '@/api/quickLookFields';
import { crossSpectrumSendTo } from '@/utils/sendTo';
import SendToMenu from '@/components/analysis/SendToMenu';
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
  Typography,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import PairedEventInputs from '@/components/analysis/PairedEventInputs';
import { useTimingSources } from '@/hooks/useTimingSources';
import { usePairedSelection } from '@/hooks/usePairedSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { spectrumApi, PowerSpectrumData } from '@/api/spectrumApi';
import { parsePositiveNumber } from '@/utils/numbers';

const form = quickLookFields.AvgCrossSpectrum;

const NORM_OPTIONS = ['leahy', 'frac', 'abs', 'none'];

const AvgCrossSpectrumPage: React.FC = () => {
  const [eventList1, setEventList1] = useWorkspaceState(form.eventList1, '');
  const [eventList2, setEventList2] = useWorkspaceState(form.eventList2, '');
  const curves = useCurvePair('AvgCrossSpectrum');
  const pair = usePairedSelection(form.prefix, curves.active);
  const sources = useTimingSources('AvgCrossSpectrum', pair.twoBand);
  const effectiveEventList2 = pair.twoBand ? eventList1 : eventList2;
  const [dt, setDt] = useWorkspaceState(form.dt, '0.0625');
  const [segmentSize, setSegmentSize] = useWorkspaceState(form.segmentSize, '16');
  const [norm, setNorm] = useWorkspaceState(form.norm, 'leahy');
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');
  const [logX, setLogX] = useWorkspaceState(form.logX, true);
  const [logY, setLogY] = useWorkspaceState(form.logY, true);
  const [rebinFactor, setRebinFactor] = useWorkspaceState(form.rebinFactor, '0.02');
  const [logRebin, setLogRebin] = useWorkspaceState(form.logRebin, true);
  const [rebinOutputName, setRebinOutputName] = useWorkspaceState(form.rebinOutputName, '');
  const queryClient = useQueryClient();
  const { result, running, error, warnings, run, runWithProgress, job, resultInputs, resultIdentity, resultStatus, resultStale, backendAvailable } = useAnalysisRunner<PowerSpectrumData>('Averaged Cross Spectrum');
  const spectrumJob = useSpectrumJob<PowerSpectrumData>('averaged-cross-spectrum', running, job);

  const sendTo = result && backendAvailable && !resultStale ? crossSpectrumSendTo(resultInputs, result.inputs, result.parameters) : null;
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
  const outputError = storeAsError(outputName);
  const rebinNameError = nameError(rebinOutputName);
  const canRunEvents = sources.canSubmit && outputError === null && pair.error === null && eventList1 !== '' && effectiveEventList2 !== '' && dtNum !== null && segNum !== null && !running && backendAvailable;
  const canRun = curves.active ? curves.valid && outputError === null && !running && backendAvailable && segNum !== null : canRunEvents;
  const rebinIssue = rebinRestriction(result, resultInputs);
  const rebinValid = logRebin ? rebinNum !== null : rebinNum !== null && rebinNum > 1;

  const createParams = {
    event_list_1_name: eventList1,
    event_list_2_name: effectiveEventList2,
    ...pair.requestSelections,
    ...sources.request,
    dt: dtNum,
    segment_size: segNum,
    norm,
    ...storeAsParam(outputName),
  };
  const creationInputs = curves.active
    ? { operation: 'averaged_cross_spectrum', ...curves.request, norm, output_name: createParams.output_name, segment_size: segNum }
    : { operation: 'averaged_cross_spectrum', ...createParams };
  const currentInputs = resultInputs?.operation === 'rebin_spectrum'
    ? { ...resultInputs, rebin_factor: rebinNum, log: logRebin, creation_inputs: creationInputs }
    : creationInputs;

  const handleRun = (): void => {
    if (!canRun) return;
    if (curves.active) {
      void runWithProgress(spectrumJob.executeCurvePair(creationInputs), creationInputs);
      return;
    }
    if (!sources.canSubmit || !dtNum || !backendAvailable || !segNum) return;
    const params = { ...createParams, dt: dtNum, segment_size: segNum };
    void runWithProgress(spectrumJob.execute(params, () => spectrumApi.createAveragedCrossSpectrum(params)), { operation: 'averaged_cross_spectrum', ...params });
  };

  const handleRebin = (): void => {
    if (rebinIssue || !lastStoredName || rebinNum === null || !rebinValid || !storedResultAvailable || rebinNameError !== null || running) return;
    const params = {
      name: lastStoredName,
      expected_result_id: result?.result_id,
      rebin_factor: rebinNum,
      log: logRebin,
      output_name: rebinOutputName,
    };
    const originalInputs = resultInputs?.operation === 'rebin_spectrum'
      ? resultInputs.creation_inputs : resultInputs;
    void run(() => spectrumApi.rebinSpectrum(params), {
      operation: 'rebin_spectrum',
      ...params,
      creation_inputs: originalInputs,
    });
  };

  const magnitudeTrace: Data[] = result
    ? [
        {
          x: result.freq,
          y: result.power,
          type: 'scattergl',
          mode: 'lines',
          line: { color: '#00d4aa', width: 1 },
        },
      ]
    : [];

  const phaseTrace: Data[] =
    result && result.power_phase
      ? [
          {
            x: result.freq,
            y: result.power_phase,
            type: 'scattergl',
            mode: 'markers',
            marker: { color: '#3b82f6', size: 3 },
          },
        ]
      : [];

  return (
    <PageTemplate
      title="Averaged Cross Spectrum"
      description={`Segment-averaged cross spectrum between ${pair.inputLabel}`}
      category="Frequency Domain"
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
                {curves.controls}
                {!curves.active && <>
                  <PairedEventInputs
                    pair={pair}
                    sourceIds={sources.sourceIds}
                    eventList1={eventList1}
                    onEventList1={(name) => { sources.select(0, name); setEventList1(name); }}
                    eventList2={eventList2}
                    onEventList2={(name) => { sources.select(1, name); setEventList2(name); }}
                  />
                  {!sources.canSubmit && eventList1 && effectiveEventList2 && (
                    <Alert severity="warning">Reselect the missing observation to verify its dataset ID.</Alert>
                  )}
                  <TextField
                    label="Time bin dt (s)"
                    size="small"
                    value={dt}
                    onChange={(e) => setDt(e.target.value)}
                    error={dt !== '' && dtNum === null}
                    helperText={dt !== '' && dtNum === null ? 'Must be a positive number' : ' '}
                  />
                </>}
                <TextField
                  label="Segment size (s)"
                  size="small"
                  value={segmentSize}
                  onChange={(e) => setSegmentSize(e.target.value)}
                  error={segmentSize !== '' && segNum === null}
                  helperText={segmentSize !== '' && segNum === null ? 'Must be a positive number' : ' '}
                />
                <FormControl size="small">
                  <InputLabel id="acs-norm-label">Normalization</InputLabel>
                  <Select
                    labelId="acs-norm-label"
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
                  error={outputError !== null}
                  helperText={outputError ?? "Required to enable rebinning"}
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
                    <Typography variant="subtitle2">Rebin &apos;{lastStoredName}&apos;</Typography>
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
                    <TextField
                      label="Store rebinned as"
                      size="small"
                      value={rebinOutputName}
                      onChange={(event) => setRebinOutputName(event.target.value)}
                      error={rebinOutputName !== '' && rebinNameError !== null}
                      helperText={rebinOutputName !== '' && rebinNameError ? rebinNameError : "Creates a separate stored spectrum available in General I/O."}
                    />
                    <Button
                      variant="outlined"
                      disabled={!!rebinIssue || !rebinValid || running || !storedResultAvailable || rebinNameError !== null}
                      onClick={handleRebin}
                    >
                      Rebin
                    </Button>
                  </Stack>
                </>
              )}
            </CardContent>
          </Card>
        </Grid>

        <Grid
          size={{
            xs: 12,
            md: 8,
            lg: 9
          }}>
          {curves.active && <DynamicCross pair={curves.request} duration={segNum} norm={norm} enabled={canRun} />}
          <Card variant="outlined">
            <CardContent>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', mb: 1 }}>
                <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
                  Result
                </Typography>
                {sendTo && <SendToMenu {...sendTo} />}
                {result?.norm && <Chip size="small" label={`norm: ${result.norm}`} />}
                {result && <Chip size="small" label={`${result.n_freq.toLocaleString()} freqs`} variant="outlined" />}
                {result?.segment_size !== undefined && (
                  <Chip size="small" label={`segment ${result.segment_size} s`} variant="outlined" />
                )}
                {typeof result?.n_segments === 'number' && (
                  <Chip size="small" label={`${result.n_segments} segments`} variant="outlined" />
                )}
                <FormControlLabel
                  control={<Switch size="small" checked={logX} onChange={(e) => setLogX(e.target.checked)} />}
                  label="log f"
                />
                <FormControlLabel
                  control={<Switch size="small" checked={logY} onChange={(e) => setLogY(e.target.checked)} />}
                  label="log |C|"
                />
              </Box>
              {error && (
                <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'} sx={{ mb: 1 }}>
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
              <UtilityWarnings warnings={[...warnings, ...(result?.warnings ?? [])]} />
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
              {result ? (
                <Stack spacing={2}>
                  <Box>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>
                      Cross-power magnitude
                    </Typography>
                    <PlotlyChart workspaceKey={form.chart1}                       data={magnitudeTrace}
                      layout={{
                        xaxis: { title: { text: 'Frequency (Hz)' }, type: logX ? 'log' : 'linear' },
                        yaxis: { title: { text: powerAxisTitle(result, '|C(f)|') }, type: logY ? 'log' : 'linear' },
                      }}
                      height={320}
                    />
                  </Box>
                  {phaseTrace.length > 0 && (
                    <Box>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>
                        Cross-spectrum phase
                      </Typography>
                      <PlotlyChart workspaceKey={form.chart2}                         data={phaseTrace}
                        layout={{
                          xaxis: { title: { text: 'Frequency (Hz)' }, type: logX ? 'log' : 'linear' },
                          yaxis: { title: { text: 'Phase (rad)' }, range: [-3.5, 3.5] },
                        }}
                        height={240}
                      />
                    </Box>
                  )}
                  {lastStoredName && result.result_id && (
                    <CrossProducts page="AvgCrossSpectrum" name={lastStoredName} id={result.result_id}
                      norm={result.norm} disabled={running || !storedResultAvailable}
                      catalog={existingSpectra.isSuccess ? existingSpectra.data : undefined} />
                  )}
                </Stack>
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Choose {pair.inputLabel} and compute their averaged cross spectrum.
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

export default AvgCrossSpectrumPage;
