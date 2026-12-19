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
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import PlotlyChart from '@/components/plots/PlotlyChart';

interface ScatterPosterior {
  lightcurve_name: string;
  lightcurve_id: string;
  scatter_dex: number[];
  cdf: number[];
  p10_dex: number;
  median_dex: number;
  p90_dex: number;
  n_input: number;
  n_observed: number;
  cdf_change: number;
  warnings: string[];
}

const prefix = 'QuickLook/LightCurve/bayesianVariance:';

export default function BayesianVariance({ name, id, disabled }: { name: string; id: string; disabled: boolean }) {
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [cancelError, setCancelError] = useState('');
  const { job, result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    warnings, runWithProgress, backendAvailable } = useAnalysisRunner<ScatterPosterior>('Bayesian excess variance');
  const problem = storeAsError(output);
  const settings = { name, expected_result_id: id, ...storeAsParam(output) };
  const enabled = !disabled && backendAvailable && !running && !problem;

  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<ScatterPosterior>(
      () => apiClient.post<{ job_id: string }>('/api/lightcurve/bayesian-excess-variance',
        { ...settings, background: true }), { onJob }
    ), settings);
  }

  async function cancel() {
    if (!job) return;
    const generation = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(generation)) setCancelError(response.message);
  }

  return <Accordion disableGutters variant="outlined" defaultExpanded={running || !!result} sx={{ mt: 2 }}>
    <AccordionSummary expandIcon={<ExpandMore />} id="bexvar-heading" aria-controls="bexvar-panel">
      <Typography variant="subtitle1">Bayesian excess variance{running ? ' · Running' : ''}</Typography>
    </AccordionSummary>
    <AccordionDetails><Stack spacing={2}>
      <Typography variant="body2">
        Estimate the intrinsic scatter of the log₁₀ count rate in {name} with the Stingray Bexvar model.
        Use integer Poisson counts and bins above 10% exposure. The calculation integrates over
        mean rate and scatter on a fixed grid. It allows up to 100,000 bins and 96 distinct
        combinations of counts, background and exposure.
      </Typography>
      <TextField size="small" label="Store posterior as (optional)" value={output}
        onChange={event => setOutput(event.target.value)} error={Boolean(problem)}
        helperText={problem ?? 'Save the cumulative distribution and its 10th, 50th and 90th percentiles.'} />
      <Button variant="outlined" disabled={!enabled} onClick={compute}>Compute Bayesian excess variance</Button>
      {running && <>
        <LinearProgress aria-label="Bayesian excess variance progress" />
        <Typography role="status">{job?.progress_message || 'Preparing observed counts'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel Bayesian excess variance</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="bayesian_excess_variance" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result && result.lightcurve_id !== id &&
        <Alert severity="warning">Showing the posterior from {result.lightcurve_name}.</Alert>}
      <UtilityWarnings warnings={warnings} result={result} />
      {result && <>
        <Typography variant="body2">
          Median scatter {result.median_dex.toPrecision(5)} dex · Central 80% credible interval
          {' '}{result.p10_dex.toPrecision(5)} to {result.p90_dex.toPrecision(5)} dex
          <br />{result.n_observed} of {result.n_input} bins used · Maximum CDF change on a coarser grid
          {' '}{result.cdf_change.toPrecision(3)}
        </Typography>
        <PlotlyChart workspaceKey={prefix + (resultIdentity?.resultId ?? 'plot')} height={300}
          data={[{ type: 'scatter', mode: 'lines', name: 'Posterior CDF',
            x: result.scatter_dex.slice(), y: result.cdf.slice() }]}
          layout={{ xaxis: { type: 'log', title: { text: 'Intrinsic scatter (dex)' } },
            yaxis: { range: [0, 1], title: { text: 'Cumulative probability' } } }} />
      </>}
    </Stack></AccordionDetails>
  </Accordion>;
}
