import Diagnostics from './Diagnostics';
import { quickLookFields } from '@/api/quickLookFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import React, { useMemo } from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  FormControl,
  FormControlLabel,
  Grid,
  InputLabel,
  LinearProgress,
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
import EventListSelector from '@/components/analysis/EventListSelector';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import { useEventSelection } from '@/hooks/useEventSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { spectrumApi, DynamicalPowerSpectrumData } from '@/api/spectrumApi';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import type { Job } from '@/types/job';
import { parsePositiveNumber } from '@/utils/numbers';
import { nameError } from '@/utils/derivedName';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { dynamicalDisplay } from '@/utils/dynamicalDisplay';

const form = quickLookFields.DynamicalPowerSpectrum;

const NORM_OPTIONS = ['leahy', 'frac', 'abs', 'none'];

/** Early preview a background job publishes: the first segments only. */
interface DynamicalPreview {
  preview: true;
  n_segments: number;
  freq?: number[];
  time?: number[];
  dyn_ps?: Array<Array<number | null>>;
}

const DynamicalPowerSpectrumPage: React.FC = () => {
  const [eventList, setEventList] = useWorkspaceState(form.eventList, '');
  const [datasetId, setDatasetId] = useWorkspaceState('QuickLook/DynamicalPowerSpectrum:datasetId', '');
  const eventIdentity = datasetId ? { expected_dataset_id: datasetId } : {};
  const selectEvents = React.useCallback((name: string) => {
    if (!name) setDatasetId('');
    setEventList(name);
  }, [setDatasetId, setEventList]);
  const { draft: selectionDraft, setDraft: setSelectionDraft, selection, error: selectionError } =
    useEventSelection(form.selection);
  const [dt, setDt] = useWorkspaceState(form.dt, '0.0625');
  const [segmentSize, setSegmentSize] = useWorkspaceState(form.segmentSize, '8');
  const [norm, setNorm] = useWorkspaceState(form.norm, 'leahy');
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');
  const [logZ, setLogZ] = useWorkspaceState(form.logZ, true);
  const [background, setBackground] = useWorkspaceState(form.background, false);
  const [backgroundJob, setBackgroundJob] = React.useState<Job | null>(null);
  const [preview, setPreview] = React.useState<DynamicalPreview | null>(null);
  const { result, running, error, warnings, run, resultInputs, resultIdentity, resultStatus, resultStale, backendAvailable } = useAnalysisRunner<DynamicalPowerSpectrumData>(
    'Dynamical Power Spectrum'
  );

  const dtNum = parsePositiveNumber(dt);
  const segNum = parsePositiveNumber(segmentSize);
  const outputError = outputName === '' ? null : nameError(outputName);
  const scientificWarnings = [...new Set([...warnings, ...(result?.warnings ?? [])])];
  const canRun = outputError === null && selectionError === null && eventList !== '' && dtNum !== null && segNum !== null && !running && backendAvailable;

  const currentInputs = {
    operation: 'dynamical_power_spectrum',
    event_list_name: eventList, ...eventIdentity,
    ...(selection ? { selection } : {}),
    dt: dtNum,
    segment_size: segNum,
    norm,
    output_name: outputName || undefined,
  };
  const handleRun = (): void => {
    if (!canRun || !dtNum || !segNum) return;
    const params = {
      event_list_name: eventList, ...eventIdentity,
      ...(selection ? { selection } : {}),
      dt: dtNum,
      segment_size: segNum,
      norm,
      output_name: outputName || undefined,
    };
    const inputs = { operation: 'dynamical_power_spectrum', ...params };
    if (!background) {
      void run(() => spectrumApi.createDynamicalPowerSpectrum(params), inputs);
      return;
    }
    setBackgroundJob(null);
    setPreview(null);
    void run(
      () =>
        runBackgroundAnalysis<DynamicalPowerSpectrumData, DynamicalPreview>(
          () => spectrumApi.startDynamicalPowerSpectrumJob(params),
          { onJob: setBackgroundJob, onPartial: setPreview }
        ),
      inputs
    );
  };
  const jobRunning = running && backgroundJob !== null && ['pending', 'running'].includes(backgroundJob.status);
  const displayResult = useMemo(() => result ? dynamicalDisplay(result) : null, [result]);

  // dyn_ps rows correspond to frequencies (n_freq x n_times) — matches
  // Plotly's convention that z[i] pairs with y[i].
  const zValues: Array<Array<number | null>> | undefined = useMemo(
    () =>
      displayResult
        ? logZ
          ? displayResult.dyn_ps.map((row) => row.map((v) => (v !== null && v > 0 ? Math.log10(v) : null)))
          : displayResult.dyn_ps
        : undefined,
    [displayResult, logZ]
  );

  const heatmap: Data[] = useMemo<Data[]>(
    () =>
      displayResult && zValues
        ? [
            {
              z: zValues,
              x: displayResult.time,
              y: displayResult.freq,
              type: 'heatmap',
              colorscale: 'Viridis',
              colorbar: { title: { text: logZ ? 'log10 P' : 'Power' } },
            } as Data,
          ]
        : [],
    [displayResult, zValues, logZ]
  );

  return (
    <PageTemplate
      title="Dynamical Power Spectrum"
      description="Time-resolved power spectrum: power as a function of time and frequency"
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
                <TextField
                  label="Segment size (s)"
                  size="small"
                  value={segmentSize}
                  onChange={(e) => setSegmentSize(e.target.value)}
                  error={segmentSize !== '' && segNum === null}
                  helperText={segmentSize !== '' && segNum === null ? 'Must be a positive number' : ' '}
                />
                <FormControl size="small">
                  <InputLabel id="dps-norm-label">Normalization</InputLabel>
                  <Select
                    labelId="dps-norm-label"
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
                  helperText={outputError ?? "Leave blank to generate a name and retain the full matrix."}
                />
                <FormControlLabel
                  control={
                    <Switch
                      checked={background}
                      onChange={(e) => setBackground(e.target.checked)}
                      disabled={running}
                    />
                  }
                  label="Run in background (cancellable)"
                />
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
                {result && (
                  <Chip
                    size="small"
                    label={`${result.shape[0]} freqs × ${result.shape[1]} segments`}
                    variant="outlined"
                  />
                )}
                <FormControlLabel
                  control={<Switch size="small" checked={logZ} onChange={(e) => setLogZ(e.target.checked)} />}
                  label="log color"
                />
              </Box>
              {error && (
                <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'} sx={{ mb: 1 }}>
                  {error}
                </Alert>
              )}
              <UtilityWarnings warnings={scientificWarnings} />
              {jobRunning && backgroundJob && (
                <Box sx={{ mb: 2 }} data-testid="background-job">
                  <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 0.5 }}>
                    <Typography variant="body2" sx={{ flexGrow: 1 }}>
                      {backgroundJob.progress_message}
                    </Typography>
                    <Button
                      size="small"
                      color="warning"
                      onClick={() => void jobApi.cancelJob(backgroundJob.id)}
                    >
                      Cancel
                    </Button>
                  </Stack>
                  <LinearProgress variant="determinate" value={backgroundJob.progress * 100} />
                </Box>
              )}
              {jobRunning && preview && preview.n_segments > 0 && preview.dyn_ps && (
                <Box sx={{ mb: 2 }}>
                  <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                    Preview: first {preview.n_segments} segments. The full result replaces it when
                    the job finishes.
                  </Typography>
                  <PlotlyChart
                    workspaceKey={form.previewChart}
                    data={[
                      {
                        z: preview.dyn_ps,
                        x: preview.time,
                        y: preview.freq,
                        type: 'heatmap',
                        colorscale: 'Viridis',
                      } as Data,
                    ]}
                    layout={{
                      xaxis: { title: { text: 'Time (s)' } },
                      yaxis: { title: { text: 'Frequency (Hz)' } },
                    }}
                    height={260}
                  />
                </Box>
              )}
              <AnalysisResultIdentity
                exportType="spectrum"
                inputs={resultInputs}
                identity={resultIdentity}
                status={resultStatus}
                currentInputs={currentInputs}
                result={result}
                latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE}
              />
              {displayResult?.display_projection?.method === 'finite_mean' && (
                <Alert severity="info" sx={{ mb: 1 }}>
                  Displaying {displayResult.display_projection.display_shape[0]} × {displayResult.display_projection.display_shape[1]} averaged cells
                  from the full {displayResult.display_projection.full_shape[0]} × {displayResult.display_projection.full_shape[1]} matrix.
                  Each display cell is the mean of its finite source powers. The full scientific matrix is unchanged;
                  these display averages are not a rebinned spectrum or a basis for statistical calculations.
                </Alert>
              )}
              {displayResult?.display_projection && displayResult.display_projection.omitted_nonfinite > 0 && (
                <Alert severity="warning" sx={{ mb: 1 }}>
                  {displayResult.display_projection.omitted_nonfinite} nonfinite source powers were omitted from display means.
                  Cells with no finite powers are blank; the stored scientific values are unchanged.
                </Alert>
              )}
              {displayResult?.display_projection && displayResult.display_projection.time_gap_count > 0 && (
                <Alert severity="warning" sx={{ mb: 1 }}>
                  This map has gaps between retained Fourier segments, including gaps in selected GTIs or omitted empty windows. Axis ranges describe bin centers, not continuous exposure.
                  {displayResult.display_projection.time_groups_crossing_gaps.length > 0
                    ? ' Some display averages combine retained segments on both sides of a gap; absent segments do not contribute zero powers.'
                    : ''}
                </Alert>
              )}
              {result ? (
                <PlotlyChart workspaceKey={form.chart1}                   data={heatmap}
                  layout={{
                    xaxis: { title: { text: 'Time (s)' } },
                    yaxis: { title: { text: 'Frequency (Hz)' } },
                  }}
                  height={500}
                />
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Compute a dynamical power spectrum to see the time-frequency map.
                  </Typography>
                </Box>
              )}
              {result?.name && result.result_id && (
                <Diagnostics name={result.name} id={result.result_id} disabled={resultStale || running} />
              )}
            </CardContent>
          </Card>
        </Grid>
      </Grid>
    </PageTemplate>
  );
};

export default DynamicalPowerSpectrumPage;
