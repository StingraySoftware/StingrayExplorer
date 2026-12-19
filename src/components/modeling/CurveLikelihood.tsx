import { useState } from 'react';
import { Alert, Box, Button, Card, CardContent, Collapse, FormControl, InputLabel, LinearProgress, MenuItem, Select, Stack, TextField, Typography } from '@mui/material';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import LightcurveSelector, { useSelectedLightcurve } from '@/components/analysis/LightcurveSelector';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { parsePositiveNumber } from '@/utils/numbers';

const key = 'Modeling/LightCurve:';
interface Fit {
  method: 'poisson' | 'ou';
  mean_rate: number;
  mean_error: number | null;
  log_likelihood: number;
  n_input: number;
  origin: string;
  offset: number[];
  rate: number[];
  predicted_rate: number[];
  residual: number[];
  warnings: string[];
}

export function kernelParameters(method: string, rms: string, scale: string) {
  if (method === 'poisson') return { method };
  const stationary_rms = parsePositiveNumber(rms);
  const correlation_time = parsePositiveNumber(scale);
  if (method !== 'ou' || !stationary_rms || !correlation_time) return null;
  return { method, stationary_rms, correlation_time };
}

function CurvePanel() {
  const [name, setName] = useWorkspaceState(key + 'source', '');
  const [id, setId] = useWorkspaceState(key + 'id', '');
  const [method, setMethod] = useWorkspaceState(key + 'method', 'poisson');
  const [rms, setRms] = useWorkspaceState(key + 'rms', '');
  const [scale, setScale] = useWorkspaceState(key + 'scale', '');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const runner = useAnalysisRunner<Fit>('Light curve likelihood');
  const { job, result, resultIdentity, resultStatus, resultInputs, error, running, backendAvailable } = runner;
  const source = useSelectedLightcurve(name, id, true);
  const kernel = kernelParameters(method, rms, scale);
  const request = { name, expected_result_id: id, ...kernel, ...storeAsParam(output) };
  const inputs = { operation: 'curve_likelihood', ...request };
  const enabled = Boolean(name && id && source.available && kernel && !storeAsError(output) && !running && backendAvailable);
  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Fit>(
      () => apiClient.post<{ job_id: string }>('/api/modeling/lightcurve', { ...request, background: true }), { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  const timeAxis = { title: { text: 'Offset from first observed center (s)' } };
  return <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '300px minmax(0, 1fr)' }, gap: 2, mt: 2 }}>
    <Stack spacing={2}>
      <LightcurveSelector label="Curve to fit" value={name} expectedResultId={id}
        onChange={(value, resultId) => { setName(value); setId(resultId ?? ''); }} />
      <FormControl size="small">
        <InputLabel id="rate-likelihood-label">Rate model</InputLabel>
        <Select labelId="rate-likelihood-label" label="Rate model" value={['poisson', 'ou'].includes(method) ? method : ''} onChange={(event) => setMethod(event.target.value)}>
          <MenuItem value="poisson">Constant Poisson rate</MenuItem>
          <MenuItem value="ou">Gaussian process (OU)</MenuItem>
        </Select>
      </FormControl>
      {method === 'ou' && <>
        <TextField size="small" label="Stationary rms (counts/s)" value={rms} onChange={event => setRms(event.target.value)} />
        <TextField size="small" label="Correlation time (s)" value={scale} onChange={event => setScale(event.target.value)} />
        {!kernel && <Alert severity="warning">Enter a positive rms and correlation time.</Alert>}
      </>}
      <StoreAsField value={output} onChange={setOutput} />
      <Button variant="contained" disabled={!enabled} onClick={compute}>Fit light curve</Button>
      {running && <LinearProgress aria-label="Fitting light curve" />}
      {job && running && <Button onClick={() => void cancel()}>Cancel rate fit</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </Stack>
    <Stack spacing={1}>
      <Typography>{method === 'ou'
        ? 'Fit a mean count rate with stationary Ornstein–Uhlenbeck fluctuations. Supply a Gaussian curve with independent measurement errors. The exponential kernel uses actual elapsed time and fixed parameters.'
        : 'Fit one incident rate to independent integer photon counts. The model accounts for live time in each accepted bin.'} Use 2–100,000 bins. Gaps remain unfilled.</Typography>
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="curve_likelihood" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result && <>
        <Typography>{result.method === 'ou' ? 'Gaussian process' : 'Poisson'} mean rate {result.mean_rate.toPrecision(7)} {result.mean_error === null ? '(error unavailable)' : '± ' + result.mean_error.toPrecision(5)} counts/s</Typography>
        <Typography>Log likelihood {result.log_likelihood.toPrecision(8)} · {result.offset.length} of {result.n_input} bins · first center {result.origin} s</Typography>
        {result.warnings.map((message, index) => <Alert key={index} severity="warning">{message}</Alert>)}
        <PlotlyChart workspaceKey={key + 'fit'} height={300} data={[
          { x: result.offset, y: result.rate, name: 'Observed', type: 'scattergl', mode: 'markers', marker: { size: 4 } },
          { x: result.offset, y: result.predicted_rate, name: result.method === 'ou' ? 'Conditional prediction' : 'Fitted rate', type: 'scattergl', mode: 'markers', marker: { size: 4 } },
        ]} layout={{ xaxis: timeAxis, yaxis: { title: { text: 'Rate (counts/s)' } } }} />
        <PlotlyChart workspaceKey={key + 'residual'} height={220} data={[
          { x: result.offset, y: result.residual, name: 'Residual', type: 'scattergl', mode: 'markers', marker: { size: 4 } },
        ]} layout={{ xaxis: timeAxis, yaxis: { title: { text: result.method === 'ou' ? 'Standardized innovation' : 'Deviance residual' } } }} />
      </>}
    </Stack>
  </Box>;
}

export default function CurveLikelihood() {
  const [open, setOpen] = useWorkspaceState(key + 'expanded', false);
  return <Card variant="outlined" component="section" aria-label="Light curve likelihood" sx={{ mb: 2 }}>
    <CardContent>
      <Button aria-expanded={open} onClick={() => setOpen(!open)}>Fit a light curve in the time domain</Button>
      <Collapse in={open} mountOnEnter><CurvePanel /></Collapse>
    </CardContent>
  </Card>;
}
