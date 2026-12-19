import { useState } from 'react';
import { Accordion, AccordionDetails, AccordionSummary, Alert, Button, LinearProgress,
  Stack, TextField, Typography } from '@mui/material';
import ExpandMore from '@mui/icons-material/ExpandMore';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { useWorkspaceState } from '@/api/workspaceSession';
import { jobApi } from '@/api/jobApi';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { parsePositiveNumber } from '@/utils/numbers';

interface BlockTable {
  start: number[];
  stop: number[];
  rate: number[];
  rate_low: number[];
  rate_high: number[];
  n_runs: number;
  n_blocks: number;
  n_observed: number;
  origin: string;
  warnings: string[];
  lightcurve_name: string;
  lightcurve_id: string;
}

const prefix = 'QuickLook/LightCurve/bayesianBlocks:';

function BlockPlot({ data, id }: { data: BlockTable; id: string }) {
  // Break the trace at every boundary, including the ends of observing runs.
  const x = data.start.flatMap((start, i) => [start, data.stop[i], null]);
  const y = data.rate.flatMap(value => [value, value, null]);
  const centres = data.start.map((start, i) => start + (data.stop[i] - start) / 2);
  return <>
    <Typography variant="body2">
      {data.n_blocks} {data.n_blocks === 1 ? 'block' : 'blocks'} · {data.n_observed} measured bins
      {' · '}{data.n_runs} continuous {data.n_runs === 1 ? 'interval' : 'intervals'}
      <br />First retained bin centre at {data.origin} s
    </Typography>
    <PlotlyChart workspaceKey={prefix + id} data={[
      { type: 'scattergl', mode: 'lines', name: 'Fitted rate', x, y, connectgaps: false },
      { type: 'scattergl', mode: 'markers', name: '68.27% rate interval', x: centres, y: data.rate.slice(),
        error_y: { type: 'data', symmetric: false, visible: true,
          array: data.rate.map((value, i) => data.rate_high[i] - value),
          arrayminus: data.rate.map((value, i) => value - data.rate_low[i]) } },
    ]} layout={{
      xaxis: { title: { text: 'Time from first retained bin centre (s)' } },
      yaxis: { title: { text: 'Count rate (counts/s)' } },
    }} />
  </>;
}

export default function BayesianBlocks({ name, id, disabled }: { name: string; id: string; disabled: boolean }) {
  const [penaltyText, setPenalty] = useWorkspaceState(prefix + 'penalty', '4');
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [cancelError, setCancelError] = useState('');
  const { job, result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    runWithProgress, backendAvailable } = useAnalysisRunner<BlockTable>('Bayesian blocks');
  const penalty = parsePositiveNumber(penaltyText);
  const problem = storeAsError(output);
  const settings = { name, expected_result_id: id, penalty, ...storeAsParam(output) };
  const enabled = !disabled && backendAvailable && !running && penalty !== null && !problem;
  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<BlockTable>(
      () => apiClient.post<{ job_id: string }>('/api/lightcurve/bayesian-blocks', { ...settings, background: true }),
      { onJob }
    ), settings);
  }
  async function cancel() {
    if (!job) return;
    const generation = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(generation)) setCancelError(response.message);
  }

  return <Accordion disableGutters variant="outlined" defaultExpanded={running || !!result} sx={{ mt: 2 }}>
    <AccordionSummary expandIcon={<ExpandMore />} id="blocks-title" aria-controls="blocks-content">
      <Typography variant="subtitle1">Bayesian blocks{running ? ' · Running' : ''}</Typography>
    </AccordionSummary>
    <AccordionDetails><Stack spacing={2}>
      <Typography variant="body2">
        Find rate changes in {name} using the observed photon counts and exposure in each bin.
        Each continuous interval is fitted separately. A single interval can contain up to 6,324 bins.
      </Typography>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <TextField fullWidth size="small" label="Penalty per block" value={penaltyText}
          onChange={event => setPenalty(event.target.value)} error={penalty === null}
          helperText="Use a positive value. A larger penalty favors fewer blocks." />
        <TextField fullWidth size="small" label="Store blocks as (optional)" value={output}
          onChange={event => setOutput(event.target.value)} error={Boolean(problem)}
          helperText={problem ?? 'Save boundaries, exposure, counts and rate intervals.'} />
      </Stack>
      <Button variant="outlined" disabled={!enabled} onClick={compute}>Compute Bayesian blocks</Button>
      {running && <>
        <LinearProgress aria-label="Bayesian blocks progress" />
        <Typography role="status">{job?.progress_message || 'Preparing light curve'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel Bayesian blocks</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="bayesian_blocks" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result && <>
        {result.lightcurve_id !== id && <Alert severity="warning">Showing blocks from {result.lightcurve_name}.</Alert>}
        {result.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
        <BlockPlot data={result} id={resultIdentity?.resultId ?? 'plot'} />
      </>}
    </Stack></AccordionDetails>
  </Accordion>;
}
