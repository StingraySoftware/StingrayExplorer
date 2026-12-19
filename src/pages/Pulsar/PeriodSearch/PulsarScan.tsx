import { useState } from 'react';
import { useNavigate } from 'react-router';
import { Alert, Box, Button, Card, CardContent, Collapse, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { apiClient } from '@/api/client';
import type { EventListSummary } from '@/api/dataApi';
import { jobApi } from '@/api/jobApi';
import { prefillPulsarDraft, type usePulsarDraft } from '@/api/pulsarDraft';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';
import { parsePositiveInteger } from '@/utils/utilityInputs';

const key = 'Pulsar/Scan:';
type Props = {
  source?: EventListSummary;
  draft: ReturnType<typeof usePulsarDraft>;
  isCurrent: () => boolean;
};
interface Grid {
  freq: number[];
  row: number[];
  acceleration?: number[];
  statistic: (number | null)[];
  windows: [string, string][];
}
interface Scan extends Grid {
  dataset_id: string;
  mode: string;
  fdot?: number[];
  reference_time: string | null;
  photons: number[];
  best_index: number;
  nharm: number;
  warnings: string[];
}

export function scanMap(data: Grid) {
  const size = data.freq.length / (data.row[data.row.length - 1] + 1);
  if (!Number.isSafeInteger(size) || size < 2 || data.freq.length > 65536 ||
    data.freq.length !== data.statistic.length || data.freq.length !== data.row.length) {
    return { x: [], y: [], z: [] };
  }
  const x = data.freq.slice(0, size);
  const y: number[] = [];
  const z: (number | null)[][] = [];
  for (let i = 0; i < data.freq.length; i += size) {
    y.push(data.acceleration?.[i] ?? data.row[i] + 1);
    z.push(data.statistic.slice(i, i + size));
  }
  return { x, y, z };
}

export function scanInputs(mode: string, low: string, high: string, count: string, seconds: string, reference: string) {
  if (mode === 'transient') {
    const window_s = parsePositiveNumber(seconds);
    return window_s === null ? null : { window_s };
  }
  const acceleration_min = parseNumber(low);
  const acceleration_max = parseNumber(high);
  const acceleration_count = parsePositiveInteger(count);
  if (mode !== 'acceleration' || acceleration_min === null || acceleration_max === null ||
    acceleration_min >= acceleration_max || !acceleration_count || acceleration_count < 2 || acceleration_count > 256 ||
    (reference.trim() && (parseNumber(reference) === null || reference.trim().length > 128))) return null;
  return { acceleration_min, acceleration_max, acceleration_count, reference_time: reference.trim() || null };
}

function GridSearch({ draft, source, isCurrent }: Props) {
  const navigate = useNavigate();
  const [mode, setMode] = useWorkspaceState(key + 'mode', 'acceleration');
  const [low, setLow] = useWorkspaceState(key + 'low', '-100');
  const [high, setHigh] = useWorkspaceState(key + 'high', '100');
  const [count, setCount] = useWorkspaceState(key + 'count', '11');
  const [duration, setDuration] = useWorkspaceState(key + 'duration', '16');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const runner = useAnalysisRunner<Scan>('Pulsation grid search');
  const { job, result, resultIdentity, resultStatus, resultInputs, error, running, backendAvailable } = runner;
  const frequency_min = parsePositiveNumber(draft.text('frequencyMin'));
  const frequency_max = parsePositiveNumber(draft.text('frequencyMax'));
  const frequency_count = parsePositiveInteger(draft.text('frequencyCount'));
  const nharm = parsePositiveInteger(draft.text('nharm'));
  const settings = scanInputs(mode, low, high, count, duration, draft.text('referenceTime'));
  const trials = settings?.acceleration_count ?? 1;
  const valid = Boolean(frequency_min && frequency_max && frequency_min >= 1e-12 && frequency_max <= 1e6 &&
    frequency_min < frequency_max && frequency_count && frequency_count >= 2 && frequency_count <= 8192 &&
    nharm && nharm <= 16 && settings && frequency_count * trials <= 65536 &&
    frequency_count * nharm * trials * (source?.n_events ?? 0) <= 100_000_000);
  const ready = source?.dataset_id && source.n_events >= 2 && source.n_events <= 1_000_000 && valid &&
    !draft.malformed && backendAvailable && !running && !storeAsError(output);
  const request = { mode, event_list_name: source?.name, expected_event_list_id: source?.dataset_id,
    frequency_min, frequency_max, frequency_count, nharm, ...settings, ...storeAsParam(output) };
  const inputs = { operation: 'pulsar_scan', ...request };
  const best = result?.best_index ?? 0;
  const window = result?.windows[result.row[best]];
  const canFold = result && result.fdot && result.reference_time && result.reference_time.length <= 128 &&
    result.dataset_id === source?.dataset_id && resultInputs?.event_list_name === source?.name &&
    backendAvailable && !runner.resultStale && !running;

  function run() {
    if (!ready || !isCurrent()) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Scan>(
      () => apiClient.post<{ job_id: string }>('/api/pulsar/scan', { ...request, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  function fold() {
    if (!canFold || !result?.fdot || !result.reference_time || !source || !isCurrent()) return;
    prefillPulsarDraft('fold', {
      selectedSource: JSON.stringify([source.name, result.dataset_id]),
      frequency: String(result.freq[best]), referenceTime: result.reference_time,
      fdot: String(result.fdot[best]), fddot: '0', spinEphemeris: '',
    });
    navigate('/pulsar/folding');
  }

  return <Stack spacing={2} sx={{ mt: 2 }}>
    <Typography variant="body2">Use the event list, frequency grid and harmonics in the search form. These separate Z²ₙ searches ignore the other method, calibration, refinement and spin derivative controls.</Typography>
    <TextField select size="small" label="Grid type" value={mode} onChange={event => setMode(event.target.value)}>
      <MenuItem value="acceleration">Constant acceleration</MenuItem>
      <MenuItem value="transient">Transient pulsations</MenuItem>
    </TextField>
    {mode === 'acceleration' ? <>
      <Typography variant="body2">Positive acceleration is away from the observer. Each trial uses the reference epoch in the form, or the first GTI start if blank.</Typography>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
        <TextField size="small" label="Minimum acceleration (m/s²)" value={low} onChange={e => setLow(e.target.value)} />
        <TextField size="small" label="Maximum acceleration (m/s²)" value={high} onChange={e => setHigh(e.target.value)} />
        <TextField size="small" label="Acceleration trials" value={count} onChange={e => setCount(e.target.value)} />
      </Stack>
    </> : <TextField size="small" label="Transient window (s)" value={duration} onChange={e => setDuration(e.target.value)}
      helperText="Up to 256 complete windows, starting afresh in each continuous GTI. The epoch is local to each window." />}
    {!valid && <Alert severity="warning">Check the grid, epoch, harmonics and duration. Use 2–256 acceleration trials, at most 65,536 cells and 100 million photon–trial–harmonic evaluations.</Alert>}
    <StoreAsField value={output} onChange={setOutput} />
    <Button variant="contained" disabled={!ready} onClick={run}>Search pulsation grid</Button>
    {running && <>
      <LinearProgress aria-label="Grid search progress" />
      <Typography role="status">{job?.progress_message || 'Preparing pulsation grid'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel grid search</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    <StoredResultNotice kind="pulsar_scan" name={resultInputs?.output_name}
      resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
    {result && <>
      <Typography>Highest Z²ₙ {result.statistic[best]?.toPrecision(6)} at {result.freq[best]} Hz with {result.photons[best]} photons and {result.nharm} harmonics.</Typography>
      {window && <Typography>Window {result.row[best]+1} · [{window[0]}, {window[1]}) s from MJDREF</Typography>}
      {result.acceleration && result.fdot && <>
        <Typography>Acceleration {result.acceleration[best]} m/s² · Frequency derivative {result.fdot[best]} Hz/s</Typography>
        <Button onClick={fold} disabled={!canFold}>Fold acceleration candidate</Button>
      </>}
      <Box role="img" aria-label="Harmonic power grid">
        <PlotlyChart workspaceKey={key + (resultIdentity?.resultId ?? result.mode)} data={[{
          type: 'heatmap', ...scanMap(result), hoverongaps: false, connectgaps: false, colorscale: 'Viridis',
          colorbar: { title: { text: 'Z²ₙ' } },
        }]} layout={{ xaxis: { title: { text: 'Trial frequency (Hz)' } },
          yaxis: { title: { text: result.acceleration ? 'Acceleration (m/s²)' : 'Window number' } } }} />
      </Box>
      {result.windows.length > 0 && <details>
        <summary>Window times from MJDREF (s)</summary>
        {result.windows.map(([a,b], i) => <Typography key={i} variant="body2">
          {i+1} · [{a}, {b}) · {result.photons[i*result.freq.length/result.windows.length]} photons
        </Typography>)}
      </details>}
    </>}
  </Stack>;
}

export default function PulsarScan(props: Props) {
  const [open, setOpen] = useWorkspaceState(key + 'expanded', false, { presentation: true });
  return <Card variant="outlined" component="section" aria-label="Acceleration and transient searches">
    <CardContent>
      <Button aria-expanded={open} onClick={() => setOpen(!open)}>Acceleration and transient searches</Button>
      <Collapse in={open} mountOnEnter><GridSearch {...props} /></Collapse>
    </CardContent>
  </Card>;
}
