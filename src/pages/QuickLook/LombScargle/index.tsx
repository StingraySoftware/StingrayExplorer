import { useState } from 'react';
import { Alert, Box, Button, Checkbox, FormControlLabel, LinearProgress, Paper, Stack,
  TextField, Typography } from '@mui/material';
import { apiClient } from '@/api/client';
import { jobApi } from '@/api/jobApi';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { lombScargleFields as form } from '@/api/quickLookFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import LightcurveSelector from '@/components/analysis/LightcurveSelector';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import PageTemplate from '@/components/common/PageTemplate';
import { parsePositiveNumber } from '@/utils/numbers';
import { parsePositiveInteger } from '@/utils/utilityInputs';

interface Periodogram {
  freq: number[];
  power: number[];
  warnings: string[];
  peak_frequency: number;
  peak_power: number;
  n_samples: number;
  excluded_bins: number;
  lightcurve_name: string;
  dt: number;
  weighted: boolean;
}

export default function LombScargle() {
  const [curve, setCurve] = useWorkspaceState(form.source, '');
  const [id, setId] = useWorkspaceState(form.identity, '');
  const [minimum, setMinimum] = useWorkspaceState(form.freqMin, '0.01');
  const [maximum, setMaximum] = useWorkspaceState(form.freqMax, '1');
  const [samples, setSamples] = useWorkspaceState(form.count, '512');
  const [weighted, setWeighted] = useWorkspaceState(form.weighted, false);
  const [name, setName] = useWorkspaceState(form.outputName, '');
  const [cancelError, setCancelError] = useState('');
  const { result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    runWithProgress, job, backendAvailable } = useAnalysisRunner<Periodogram>('Lomb–Scargle');
  const low = parsePositiveNumber(minimum);
  const high = parsePositiveNumber(maximum);
  const count = parsePositiveInteger(samples);
  const invalidCount = count === null || count < 2 || count > 8192;
  const invalidRange = !low || !high || high <= low;
  const enabled = curve && id && !invalidCount && !invalidRange && !storeAsError(name) && !running && backendAvailable;
  const settings = { lightcurve_name: curve, expected_lightcurve_id: id, freq_min: low,
    freq_max: high, n_freq: count, weighted, ...storeAsParam(name) };
  const inputs = { operation: 'lomb_scargle', ...settings };

  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<Periodogram>(
      () => apiClient.post<{ job_id: string }>('/api/spectrum/lomb-scargle', { ...settings, background: true }),
      { onJob }
    ), inputs);
  }

  async function cancel() {
    if (!job) return;
    const response = await jobApi.cancelJob(job.id);
    if (!response.success) setCancelError(response.message);
  }

  return <PageTemplate title="Lomb–Scargle" category="QuickLook Analysis" status="ready"
    description="Fit a sinusoid and a floating mean to the observed light-curve bins, preserving irregular times and gaps.">
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '300px minmax(0, 1fr)' }, gap: 2 }}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack spacing={2}>
          <LightcurveSelector label="Light curve" value={curve} expectedResultId={id}
            onChange={(value, resultId) => { setCurve(value); setId(resultId ?? ''); }} />
          {curve && !id && <Alert severity="warning">Reselect the stored curve to verify its identity.</Alert>}
          <TextField size="small" label="Minimum frequency (Hz)" value={minimum}
            onChange={event => setMinimum(event.target.value)} error={!low} />
          <TextField size="small" label="Maximum frequency (Hz)" value={maximum}
            onChange={event => setMaximum(event.target.value)} error={invalidRange}
            helperText={invalidRange ? 'Use a strictly increasing positive range' : 'Keep below 1/(2 dt) for binned data'} />
          <TextField size="small" label="Frequency samples" value={samples}
            onChange={event => setSamples(event.target.value)} error={invalidCount}
            helperText="2–8,192 frequencies including both endpoints. Up to 20 million sample-frequency pairs." />
          <FormControlLabel label="Weight by supplied Gaussian errors"
            control={<Checkbox checked={weighted} onChange={(_, value) => setWeighted(value)} />} />
          <StoreAsField value={name} onChange={setName} />
          <Button variant="contained" disabled={!enabled} onClick={compute}>Compute</Button>
          {running && <>
            <LinearProgress aria-label="Periodogram progress" />
            <Typography role="status">{job?.progress_message || 'Preparing light curve'}</Typography>
            {job && <Button onClick={() => void cancel()}>Cancel analysis</Button>}
            {cancelError && <Alert severity="warning">{cancelError}</Alert>}
          </>}
        </Stack>
      </Paper>
      <Paper variant="outlined" sx={{ p: 2, minWidth: 0 }}>
        <Stack spacing={1}>
          {error && <Alert severity="error">{error}</Alert>}
          <StoredResultNotice name={resultInputs?.output_name} resultId={resultIdentity?.resultId}
            kind="lomb_scargle" stale={resultStale} backendAvailable={backendAvailable} />
          <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
            status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
          <Typography variant="body2">
            Standard power measures the fractional reduction in squared residuals compared with a constant fit.
            Only complete bins within good-time intervals are used.
          </Typography>
          {result && <>
            <Typography variant="h6">Peak at {result.peak_frequency.toPrecision(7)} Hz</Typography>
            <Typography variant="body2">{result.lightcurve_name} · {result.n_samples} bins of {result.dt} s
              · {result.weighted ? 'Inverse variance' : 'Equal weights'} · Peak power {result.peak_power.toPrecision(6)}</Typography>
            {result.warnings.map((warning, index) => <Alert severity="warning" key={index}>{warning}</Alert>)}
            <PlotlyChart workspaceKey={`QuickLook/LombScargle:${resultIdentity?.resultId}`}
              data={[{ type: 'scatter', mode: 'lines', x: result.freq.slice(), y: result.power.slice() }]}
              layout={{ xaxis: { title: { text: 'Frequency (Hz)' } }, yaxis: { title: { text: 'Standard power' } } }} />
          </>}
        </Stack>
      </Paper>
    </Box>
  </PageTemplate>;
}
