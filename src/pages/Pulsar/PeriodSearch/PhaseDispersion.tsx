import { useState } from 'react';
import { Alert, Box, Button, Card, CardContent, Collapse, LinearProgress, Stack, TextField, Typography } from '@mui/material';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import LightcurveSelector from '@/components/analysis/LightcurveSelector';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { parsePositiveNumber } from '@/utils/numbers';
import { parsePositiveInteger } from '@/utils/utilityInputs';

const key = 'Pulsar/Dispersion:';
interface Dispersion {
  freq: number[];
  theta: number[];
  occupied_bins: number[];
  singleton_bins: number[];
  best_index: number;
  best_frequency: number;
  n_observed: number;
  nbin: number;
  warnings: string[];
}

export function dispersionGrid(minimum: string, maximum: string, samples: string, bins: string) {
  const low = parsePositiveNumber(minimum);
  const high = parsePositiveNumber(maximum);
  const count = parsePositiveInteger(samples);
  const nbin = parsePositiveInteger(bins);
  if (!low || !high || high <= low || !count || count < 2 || count > 8192 || !nbin || nbin < 2 || nbin > 256) return null;
  return { frequency_min: low, frequency_max: high, frequency_count: count, nbin };
}

function Measurement() {
  const [curve, setCurve] = useWorkspaceState(key + 'source', '');
  const [id, setId] = useWorkspaceState(key + 'identity', '');
  const [minimum, setMinimum] = useWorkspaceState(key + 'minimum', '0.9');
  const [maximum, setMaximum] = useWorkspaceState(key + 'maximum', '1.1');
  const [samples, setSamples] = useWorkspaceState(key + 'samples', '101');
  const [bins, setBins] = useWorkspaceState(key + 'bins', '16');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const runner = useAnalysisRunner<Dispersion>('Phase dispersion minimization');
  const { job, result, resultIdentity, resultStatus, resultInputs, error, running, backendAvailable } = runner;
  const grid = dispersionGrid(minimum, maximum, samples, bins);
  const settings = { name: curve, expected_result_id: id, ...grid, ...storeAsParam(output) };
  const inputs = { operation: 'phase_dispersion', ...settings };
  const ready = Boolean(grid && curve && id && !storeAsError(output) && backendAvailable && !running);
  function compute() {
    if (!ready) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Dispersion>(
      () => apiClient.post<{ job_id: string }>('/api/pulsar/phase-dispersion', { ...settings, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  return <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '300px minmax(0, 1fr)' }, gap: 2, mt: 2 }}>
    <Stack spacing={2}>
      <LightcurveSelector label="Light curve" value={curve} expectedResultId={id}
        onChange={(value, resultId) => { setCurve(value); setId(resultId ?? ''); }} />
      <TextField size="small" label="Lower frequency (Hz)" value={minimum} onChange={event => setMinimum(event.target.value)} />
      <TextField size="small" label="Upper frequency (Hz)" value={maximum} onChange={event => setMaximum(event.target.value)} helperText="At most 1/(2 dt)." />
      <TextField size="small" label="Dispersion trials" value={samples} onChange={event => setSamples(event.target.value)} helperText="Up to 20 million sample-frequency pairs." />
      <TextField size="small" label="Dispersion bins" value={bins} onChange={event => setBins(event.target.value)} />
      {!grid && <Alert severity="warning">Enter increasing positive frequencies, 2–8,192 trials and 2–256 phase bins.</Alert>}
      <StoreAsField value={output} onChange={setOutput} />
      <Button variant="contained" disabled={!ready} onClick={compute}>Search dispersion</Button>
      {running && <>
        <LinearProgress aria-label="Dispersion progress" />
        <Typography role="status">{job?.progress_message || 'Preparing light curve'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel dispersion</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
    </Stack>
    <Stack spacing={1}>
      <Typography>Compare scatter within phase bins to the overall sample variance. Lower values indicate a more repeatable profile. Gaps remain unfilled.</Typography>
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="phase_dispersion" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
      {result && <>
        <Typography>Minimum θ = {result.theta[result.best_index].toPrecision(6)} at {result.best_frequency} Hz, using {result.n_observed} samples and {result.occupied_bins[result.best_index]} of {result.nbin} phase bins.</Typography>
        <PlotlyChart workspaceKey={key + (resultIdentity?.resultId ?? 'preview')} data={[{
          type: 'scattergl', mode: 'lines+markers', name: 'Dispersion', x: result.freq,
          y: result.theta.map((value, i) => result.occupied_bins[i] > 1 ? value : null), connectgaps: false,
          text: result.occupied_bins.map((n, i) => n + ' occupied bins, ' + result.singleton_bins[i] + ' singletons'),
        }]} layout={{ xaxis: { title: { text: 'Trial frequency (Hz)' } }, yaxis: { title: { text: 'Dispersion θ' } } }} />
      </>}
    </Stack>
  </Box>;
}

export default function PhaseDispersion() {
  const [open, setOpen] = useWorkspaceState(key + 'expanded', false, { presentation: true });
  return <Card variant="outlined" component="section" aria-label="Phase dispersion minimization" sx={{ mb: 2 }}>
    <CardContent>
      <Button aria-expanded={open} onClick={() => setOpen(!open)}>Phase dispersion minimization · Stored light curve</Button>
      <Collapse in={open} mountOnEnter><Measurement /></Collapse>
    </CardContent>
  </Card>;
}
