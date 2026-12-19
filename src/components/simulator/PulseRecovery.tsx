import { useState } from 'react';
import { Alert, Button, Card, CardContent, Grid, LinearProgress, Stack, TextField, Typography } from '@mui/material';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { apiClient } from '@/api/client';
import { jobApi } from '@/api/jobApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import EventListSelector from '@/components/analysis/EventListSelector';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { useEventLists } from '@/hooks/useEventLists';
import { defaults, pulseSettings, restorePulseDraft } from './pulseSettings';

interface Recovery {
  frequency: number[];
  observed: number[];
  injected_mean: number[];
  control_mean: number[];
  injected_sd: number[];
  control_sd: number[];
  injected_peaks: number[];
  control_peaks: number[];
  injected_low: number;
  injected_high: number;
  control_low: number;
  control_high: number;
  injected_ties: number;
  control_ties: number;
  center: number;
  amplitude: number;
  peak_phase: number;
  trials: number;
  usable: number;
  selected_photons: number;
  reference_time: string;
  retained: number[];
  seed: number;
  warnings: string[];
}

const key = 'Simulator:pulse:';


function percent(value: number) {
  return (value * 100).toFixed(2) + '%';
}

function Results({ result: r, plot }: { result: Recovery; plot: string }) {
  const axis = { title: { text: 'Trial frequency (Hz)' } };
  return <>
    <Typography variant="h6">Recovery at {r.frequency[r.center]} Hz</Typography>
    <Typography variant="body2">
      {r.selected_photons.toLocaleString()} good-time photons · {r.usable} usable trials ·
      {' '}{Math.min(...r.retained)}–{Math.max(...r.retained)} photons retained · seed {r.seed}
    </Typography>
    <Typography variant="body2">
      Amplitude {r.amplitude} · peak phase {r.peak_phase} cycles · epoch {r.reference_time} s
    </Typography>
    <Typography>
      Injected {r.injected_peaks[r.center]}/{r.trials} ({percent(r.injected_peaks[r.center] / r.trials)}),
      95% interval {percent(r.injected_low)}–{percent(r.injected_high)} · {r.injected_ties} ties
    </Typography>
    <Typography>
      Matched control {r.control_peaks[r.center]}/{r.trials} ({percent(r.control_peaks[r.center] / r.trials)}),
      95% interval {percent(r.control_low)}–{percent(r.control_high)} · {r.control_ties} ties
    </Typography>
    <Typography variant="caption">
      Wilson intervals describe repeat thinning of this observation. Error bars show one sample
      standard deviation across usable trials.
    </Typography>
    <PlotlyChart workspaceKey={plot + ':power'} height={345} data={[
      { type: 'scatter', mode: 'lines', name: 'Observed', x: r.frequency, y: r.observed, line: { dash: 'dot' } },
      { type: 'scatter', mode: 'lines', name: 'Injected mean', x: r.frequency, y: r.injected_mean,
        error_y: { type: 'data', array: r.injected_sd, visible: true } },
      { type: 'scatter', mode: 'lines', name: 'Control mean', x: r.frequency, y: r.control_mean,
        error_y: { type: 'data', array: r.control_sd, visible: true } },
    ]} layout={{ xaxis: axis, yaxis: { title: { text: 'Rayleigh power (Z²₁)' } } }} />
    <PlotlyChart workspaceKey={plot + ':peaks'} height={295} data={[
      { type: 'bar', name: 'Injected', x: r.frequency, y: r.injected_peaks },
      { type: 'bar', name: 'Control', x: r.frequency, y: r.control_peaks },
    ]} layout={{ barmode: 'group', xaxis: axis, yaxis: { title: { text: 'Unique peaks (trials)' } } }} />
  </>;
}

export default function PulseRecovery() {
  const [name, setName] = useWorkspaceState(key + 'eventList', '');
  const [id, setId] = useWorkspaceState(key + 'datasetId', '');
  const [raw, setDraft] = useWorkspaceState(key + 'settings', defaults);
  const draft = restorePulseDraft(raw);
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const { data } = useEventLists();
  const source = data?.find(item => item.name === name && item.dataset_id === id);
  const { job, result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    warnings, runWithProgress, backendAvailable } = useAnalysisRunner<Recovery>('Pulse injection and recovery');
  const check = pulseSettings(draft, source?.n_events ?? 0);
  const issue = source?.gti_count === 0 ? 'Choose an event list with explicit GTIs.' : check.error;
  const enabled = backendAvailable && !running && !!id && !!source && !issue && !storeAsError(output);
  const inputs = {
    event_list_name: name, expected_event_list_id: id, ...(check.settings ?? draft), ...storeAsParam(output),
  };
  function run() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<Recovery>(
      () => apiClient.post<{ job_id: string }>('/api/simulator/pulse-recovery', inputs), { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const before = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(before)) setCancelError(response.message);
  }
  const field = (item: keyof typeof defaults, label: string, help?: string) =>
    <TextField size="small" label={label} helperText={help} value={draft[item]}
      onChange={event => setDraft({ ...draft, [item]: event.target.value })} />;
  return <Grid container spacing={3}>
    <Grid size={{ xs: 12, lg: 4 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
      <Typography variant="h6">Inject a sinusoidal pulse</Typography>
      <Typography variant="body2">
        Keep a phase-dependent subset of the recorded photons. Compare with uniform subsets
        of the same size. Each trial searches for the strongest Rayleigh peak.
      </Typography>
      <EventListSelector label="Recorded event list" value={name} expectedDatasetId={id}
        onDatasetIdChange={setId} onChange={value => { setName(value); if (!value) setId(''); }} />
      {field('frequency', 'Injected frequency (Hz)')}
      {field('step_hz', 'Frequency step (Hz)')}
      {field('half_steps', 'Steps on each side', check.range)}
      {field('amplitude', 'Modulation amplitude', '0–1. At zero every photon is kept.')}
      {field('peak_phase', 'Peak phase (cycles)', 'Measured from the first GTI start.')}
      {field('trials', 'Paired trials')}
      {field('seed', 'Random seed')}
      <StoreAsField value={output} onChange={setOutput} />
      {source && issue && <Alert severity="warning">{issue}</Alert>}
      <Button variant="contained" disabled={!enabled} onClick={run}>Run pulse recovery</Button>
      {running && <>
        <LinearProgress aria-label="Pulse recovery progress" />
        <Typography role="status">{job?.progress_message || 'Preparing observed photons'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel pulse recovery</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
    </Stack></CardContent></Card></Grid>
    <Grid size={{ xs: 12, lg: 8 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="pulse_recovery" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result ? <Results result={result} plot={key + (resultIdentity?.resultId ?? 'plot')} /> :
        <Alert severity="info">
          A trial recovers the injection only if the central frequency is the unique strongest
          peak. This measures frequency recovery on the selected grid. It gives no detection probability.
        </Alert>}
      <UtilityWarnings warnings={warnings} result={result} />
    </Stack></CardContent></Card></Grid>
  </Grid>;
}
