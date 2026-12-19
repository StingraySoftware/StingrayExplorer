import BayesianBlocks from './BayesianBlocks';
import BayesianVariance from './BayesianVariance';
import HarmonicWaveform from './HarmonicWaveform';
import EnergyTransfer from './EnergyTransfer';
import Segments from './Segments';
import Transforms from './Transforms';
import { plotSeries } from './plotSeries';
import { quickLookFields } from '@/api/quickLookFields';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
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
  Grid,
  IconButton,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import DeleteIcon from '@mui/icons-material/Delete';
import VisibilityIcon from '@mui/icons-material/Visibility';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import EventListSelector from '@/components/analysis/EventListSelector';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import SendToMenu from '@/components/analysis/SendToMenu';
import { lightcurveToSpectra } from '@/utils/sendTo';
import { useEventSelection } from '@/hooks/useEventSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { lightcurveApi, LightcurveData, LightcurveSummary } from '@/api/lightcurveApi';
import { nameError } from '@/utils/derivedName';
import { parsePositiveNumber } from '@/utils/numbers';
import { useUIStore } from '@/store/uiStore';
import { useBackendContext } from '@/context/BackendContext';

const form = quickLookFields.LightCurve;

const LIGHTCURVES_QUERY_KEY = ['lightcurves'] as const;

const LightCurvePage: React.FC = () => {
  const [eventList, setEventList] = useWorkspaceState(form.eventList, '');
  const [datasetId, setDatasetId] = useWorkspaceState('QuickLook/LightCurve:datasetId', '');
  const [weightDraft, setWeightDraft] = useWorkspaceState('QuickLook/LightCurve:weightColumn', { datasetId: '', column: '' });
  const weightText = datasetId && datasetId === weightDraft.datasetId ? weightDraft.column : '';
  const column = weightText.trim();
  const validColumn = !column || (/^[a-zA-Z][a-zA-Z0-9_.]{0,67}$/.test(column) &&
    !['time', 'energy', 'pi', 'mask', 'dt', 'gti', 'detector_id'].includes(column.toLowerCase()));
  const weights = column ? { weight_column: column } : {};
  const [cancelError, setCancelError] = React.useState('');
  const eventIdentity = datasetId ? { expected_dataset_id: datasetId } : {};
  const selectEvents = React.useCallback((name: string) => {
    if (!name) setDatasetId('');
    setEventList(name);
  }, [setDatasetId, setEventList]);
  const { draft: selectionDraft, setDraft: setSelectionDraft, selection, error: selectionError } =
    useEventSelection(form.selection);
  const [dt, setDt] = useWorkspaceState(form.dt, '1.0');
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');
  const [existingSelection, setExistingSelection] = useWorkspaceState('QuickLook/LightCurve:existingSelection', '');
  const [selectedId, setSelectedId] = useWorkspaceState('QuickLook/LightCurve:existingSelection:resultId', '');
  const [rebinFactor, setRebinFactor] = useWorkspaceState(form.rebinFactor, '2');
  const addNotification = useUIStore((s) => s.addNotification);
  const queryClient = useQueryClient();
  const { generation } = useBackendContext();
  const { result, running, error, warnings, job, runWithProgress, run, resultInputs, resultIdentity, resultStatus, resultStale, backendAvailable } = useAnalysisRunner<LightcurveData>('Light Curve');
  const scientificWarnings = [...new Set([...warnings, ...(result?.warnings ?? [])])];
  // Rebinned curves record the factor in parameters and retain the original
  // weighting in provenance. The editable form may now refer to other data.
  const savedWeight = result?.parameters?.weight_column ??
    result?.provenance?.original_parameters?.weight_column;
  const weightColumn = typeof savedWeight === 'string' ? savedWeight : undefined;

  const selectionBackend = React.useRef(`${generation}:${backendAvailable}`);
  useEffect(() => {
    const key = `${generation}:${backendAvailable}`;
    if (selectionBackend.current === key) return;
    selectionBackend.current = key;
    setExistingSelection('');
    setSelectedId('');
  }, [generation, backendAvailable, setExistingSelection, setSelectedId]);

  const existingQuery = useQuery({
    queryKey: LIGHTCURVES_QUERY_KEY,
    enabled: backendAvailable,
    refetchInterval: 5_000,
    queryFn: async (): Promise<LightcurveSummary[]> => {
      const res = await lightcurveApi.listLightcurves();
      if (!res.success) throw new Error(res.error || res.message);
      return res.data ?? [];
    },
  });

  // Any successful create/rebin changes the stored set — refresh the list.
  useEffect(() => {
    if (result) void queryClient.invalidateQueries({ queryKey: LIGHTCURVES_QUERY_KEY });
  }, [result, queryClient]);

  const selectedAvailable = Boolean(existingSelection && existingQuery.data?.some(curve =>
    curve.name === existingSelection && (curve.result_id ?? '') === selectedId
  ));
  const selectedIdentity = selectedId ? { expected_result_id: selectedId } : {};

  // Auto-clear a stored-curve selection that no longer exists in the list
  // (deleted elsewhere or backend restart) so we never act on stale names.
  useEffect(() => {
    if (
      !existingQuery.isLoading &&
      !existingQuery.isFetching &&
      existingSelection !== '' &&
      existingQuery.data !== undefined &&
      !selectedAvailable
    ) {
      setExistingSelection('');
      setSelectedId('');
    }
  }, [selectedAvailable, setSelectedId, existingQuery.data, existingQuery.isLoading, existingQuery.isFetching, existingSelection, setExistingSelection]);

  const dtNum = parsePositiveNumber(dt);
  const destination = outputName || `${eventList}_lc`;
  const destinationError = outputName !== outputName.trim()
    ? 'Name must not start or end with whitespace'
    : column && eventList ? nameError(destination) : null;
  const canRun = validColumn && destinationError === null && selectionError === null &&
    eventList !== '' && dtNum !== null && !running && backendAvailable;
  const rebinNum = parsePositiveNumber(rebinFactor);

  const creationInputs = {
    operation: column ? 'weighted_lightcurve' : 'lightcurve_from_event_list',
    event_list_name: eventList, ...eventIdentity, ...weights,
    ...(selection ? { selection } : {}),
    dt: dtNum,
    output_name: destination,
  };
  const currentInputs = resultInputs?.operation === 'rebin_lightcurve'
    ? { ...resultInputs, rebin_factor: rebinNum, creation_inputs: creationInputs }
    : resultInputs?.operation === 'view_lightcurve'
      ? { operation: 'view_lightcurve', name: existingSelection, ...selectedIdentity }
      : creationInputs;
  const matchingStoredResult = existingQuery.data?.some((curve) =>
    curve.name === result?.name &&
    (result?.result_id === undefined || curve.result_id === result.result_id)
  ) ?? false;
  const storedResultAvailable = backendAvailable && !resultStale && existingQuery.isSuccess && matchingStoredResult;
  const backingResultMissing = result !== null && !resultStale &&
    existingQuery.isSuccess && !existingQuery.isFetching && !matchingStoredResult;

  const handleGenerate = (): void => {
    if (!canRun || !dtNum) return;
    setCancelError('');
    const params = {
      event_list_name: eventList, ...eventIdentity, dt: dtNum,
      ...(selection ? { selection } : {}),
      output_name: destination,
    };
    if (column) {
      void runWithProgress(onJob => runBackgroundAnalysis<LightcurveData>(
        () => apiClient.post<{ job_id: string }>('/api/lightcurve/weighted', { ...params, ...weights, background: true }),
        { onJob }
      ), creationInputs);
      return;
    }
    void run(() => lightcurveApi.createFromEventList(params), {
      operation: 'lightcurve_from_event_list', ...params,
    });
  };

  const cancelWeighted = async () => {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  };

  const handleView = (): void => {
    if (!selectedAvailable || !backendAvailable) return;
    const name = existingSelection;
    void run(() => lightcurveApi.getLightcurveData(name, undefined, selectedId || undefined), {
      operation: 'view_lightcurve', name, ...selectedIdentity,
    });
  };

  const handleRebin = (): void => {
    if (!result?.name || !rebinNum || !storedResultAvailable) return;
    const params = {
      name: result.name,
      rebin_factor: rebinNum,
      output_name: `${result.name}_r${rebinNum}`,
      expected_result_id: result.result_id,
    };
    const originalInputs = resultInputs?.operation === 'rebin_lightcurve'
      ? resultInputs.creation_inputs : resultInputs;
    void run(() => lightcurveApi.rebin(params), {
      operation: 'rebin_lightcurve', ...params, creation_inputs: originalInputs,
    });
  };

  const handleDelete = async (name: string): Promise<void> => {
    if (!backendAvailable || !selectedAvailable) return;
    const res = await lightcurveApi.deleteLightcurve(name, selectedId || undefined);
    if (res.success) {
      addNotification({ type: 'success', title: 'Light Curve', message: `Deleted '${name}'` });
      await queryClient.invalidateQueries({ queryKey: LIGHTCURVES_QUERY_KEY });
    } else {
      addNotification({
        type: 'error',
        title: 'Light Curve',
        message: res.error || res.message || 'Delete failed',
      });
    }
  };

  const plotData: Data[] = result
    ? [
        {
          ...plotSeries(result),
          type: 'scattergl',
          mode: 'lines',
          line: { color: '#00d4aa', width: 1 },
        },
      ]
    : [];

  return (
    <PageTemplate
      title="Light Curve"
      description="Bin event arrival times into a light curve, rebin it, and inspect stored light curves"
      category="Time Domain"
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
                <Typography variant="subtitle2">Generate from event list</Typography>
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
                  label="Event weight column (optional)"
                  size="small"
                  value={weightText}
                  disabled={!datasetId}
                  onChange={event => setWeightDraft({ datasetId, column: event.target.value })}
                  error={!validColumn}
                  helperText={!validColumn ? 'Use the name of a numeric additional column.' :
                    'Leave blank to count photons. Load weights via Additional Columns in Data Ingestion.'}
                />
                {column && <Alert severity="info">
                  Sum fixed weights per bin. Errors assume independent arrivals. Up to 2 million events and 2 million observed bins.
                </Alert>}
                <TextField
                  label="Time bin dt (s)"
                  size="small"
                  value={dt}
                  onChange={(e) => setDt(e.target.value)}
                  error={dt !== '' && dtNum === null}
                  helperText={dt !== '' && dtNum === null ? 'Must be a positive number' : ' '}
                />
                <TextField
                  label="Store as"
                  size="small"
                  value={outputName}
                  error={destinationError !== null}
                  helperText={destinationError}
                  onChange={(e) => setOutputName(e.target.value)}
                  placeholder={eventList ? `${eventList}_lc` : 'name'}
                />
                <Button
                  variant="contained"
                  startIcon={running ? <CircularProgress size={16} color="inherit" /> : <PlayArrowIcon />}
                  disabled={!canRun}
                  onClick={handleGenerate}
                >
                  Generate
                </Button>
                {running && job && <>
                  <Typography role="status">{job.progress_message || 'Binning weighted photons'}</Typography>
                  <Button onClick={() => void cancelWeighted()}>Cancel weighted light curve</Button>
                  {cancelError && <Alert severity="warning">{cancelError}</Alert>}
                </>}
              </Stack>

              {result?.name && (
                <>
                  <Divider sx={{ my: 2 }} />
                  <Stack spacing={2}>
                    <Typography variant="subtitle2">Rebin '{result.name}'</Typography>
                    <TextField
                      label="Rebin factor (× dt)"
                      size="small"
                      value={rebinFactor}
                      onChange={(e) => setRebinFactor(e.target.value)}
                      error={rebinFactor !== '' && rebinNum === null}
                      helperText={
                        rebinFactor !== '' && rebinNum === null ? 'Must be a positive number' : ' '
                      }
                    />
                    <Button variant="outlined" disabled={!rebinNum || running || !storedResultAvailable} onClick={handleRebin}>
                      Rebin
                    </Button>
                  </Stack>
                </>
              )}

              <Divider sx={{ my: 2 }} />
              <Stack spacing={2}>
                <Typography variant="subtitle2">Stored light curves</Typography>
                <FormControl size="small" fullWidth>
                  <InputLabel id="existing-lc-label">Light curve</InputLabel>
                  <Select
                    labelId="existing-lc-label"
                    label="Light curve"
                    value={selectedAvailable ? existingSelection : ''}
                    onChange={(e) => {
                      setExistingSelection(e.target.value);
                      setSelectedId(existingQuery.data?.find(curve => curve.name === e.target.value)?.result_id ?? '');
                    }}
                  >
                    {(existingQuery.data ?? []).map((lc) => (
                      <MenuItem key={lc.name} value={lc.name}>
                        {lc.name} ({lc.n_bins.toLocaleString()} bins)
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
                <Box sx={{ display: 'flex', gap: 1 }}>
                  <Button
                    size="small"
                    variant="outlined"
                    startIcon={<VisibilityIcon />}
                    disabled={!selectedAvailable || running || !backendAvailable}
                    onClick={handleView}
                  >
                    View
                  </Button>
                  <Tooltip title="Delete selected">
                    <span>
                      <IconButton
                        size="small"
                        color="error"
                        aria-label="Delete selected light curve"
                        disabled={!selectedAvailable || !backendAvailable}
                        onClick={() => {
                          void handleDelete(existingSelection);
                          setExistingSelection('');
                          setSelectedId('');
                        }}
                      >
                        <DeleteIcon fontSize="small" />
                      </IconButton>
                    </span>
                  </Tooltip>
                </Box>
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
                  {result?.name ? `Light curve: ${result.name}` : 'Result'}
                </Typography>
                {weightColumn && <Chip label={`Weights from ${weightColumn}`} size="small" />}
                {result && <Chip size="small" label={`${result.n_bins.toLocaleString()} bins`} />}
                {result?.n_accepted !== undefined && (
                  <Chip size="small" label={`${result.n_accepted.toLocaleString()} accepted`} />
                )}
                {result && <Chip size="small" label={`dt = ${result.dt} s`} variant="outlined" />}
                {result?.count_rate_mean !== undefined && (
                  <Chip
                    size="small"
                    label={`${result.n_accepted === undefined ? 'mean' : 'accepted mean'} ${result.count_rate_mean.toFixed(2)} ${weightColumn ? 'weighted cts/s' : 'cts/s'}`}
                    variant="outlined"
                  />
                )}
                {result?.name && storedResultAvailable && (
                  <SendToMenu actions={lightcurveToSpectra(result.name, result.result_id)} />
                )}
              </Box>
              {result?.plot_stride !== undefined && result.plot_stride > 1 && (
                <Alert severity="info" sx={{ mb: 1 }}>
                  Showing 1 of every {result.plot_stride} bins for display performance (full
                  resolution is stored in the backend).
                </Alert>
              )}
              {error && (
                <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'} sx={{ mb: 1 }}>
                  {error}
                </Alert>
              )}
              <AnalysisResultIdentity
                exportType={storedResultAvailable ? 'lightcurve' : undefined}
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
                  The stored light curve was deleted or replaced. This plot is a read-only snapshot.
                </Alert>
              ) : null}
              {result ? (
                <PlotlyChart workspaceKey={form.chart1}                   data={plotData}
                  layout={{
                    xaxis: { title: { text: 'Time (s)' } },
                    yaxis: { title: { text: `${weightColumn ? 'Sum of weights' : 'Counts'} / ${result.dt} s bin` } },
                  }}
                />
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Generate a light curve or view a stored one.
                  </Typography>
                </Box>
              )}
              {result?.name && result.result_id && (
                <Segments name={result.name} id={result.result_id} dt={result.dt}
                  disabled={running || !storedResultAvailable} />
              )}
              {result?.name && result.result_id && (
                <BayesianBlocks name={result.name} id={result.result_id}
                  disabled={running || !storedResultAvailable} />
              )}
              {result?.name && result.result_id && (
                <BayesianVariance name={result.name} id={result.result_id}
                  disabled={running || !storedResultAvailable} />
              )}
              {result?.name && result.result_id && (
                <HarmonicWaveform name={result.name} id={result.result_id} dt={result.dt}
                  bins={result.n_bins} disabled={running || !storedResultAvailable} />
              )}
              {result?.name && result.result_id && (
                <EnergyTransfer name={result.name} id={result.result_id} dt={result.dt}
                  bins={result.n_bins} disabled={running || !storedResultAvailable} />
              )}
              {result?.name && result.result_id && (
                <Transforms name={result.name} id={result.result_id} curves={existingQuery.data}
                  dt={result.dt} bins={result.n_bins}
                  disabled={running || !storedResultAvailable} onView={(name, id) => {
                    setExistingSelection(name);
                    setSelectedId(id);
                    void run(() => lightcurveApi.getLightcurveData(name, undefined, id),
                      { operation: 'view_lightcurve', name, expected_result_id: id });
                  }} />
              )}
            </CardContent>
          </Card>
        </Grid>
      </Grid>
    </PageTemplate>
  );
};

export default LightCurvePage;
