import { useState } from 'react';
import { Alert, Button, Divider, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { jobApi } from '@/api/jobApi';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { useWorkspaceState } from '@/api/workspaceSession';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { parsePositiveNumber } from '@/utils/numbers';

const quantities = {
  mean_rate: 'Mean rate (cts/s)',
  sample_rms: 'Sample rms (cts/s)',
  excess_variance: 'Excess variance (cts²/s²)',
  intrinsic_rms: 'Intrinsic rms (cts/s)',
  fractional_variability: 'Fractional variability',
};
type Quantity = keyof typeof quantities;

interface SegmentTable {
  time: number[];
  mean_rate: number[];
  mean_rate_error: number[];
  sample_rms: number[];
  excess_variance: number[];
  intrinsic_rms: (number | null)[];
  fractional_variability: (number | null)[];
  warnings: string[];
  lightcurve_name: string;
  lightcurve_id: string;
  n_segments: number;
  segment_size: number;
  samples_per_segment: number;
  excluded_bins: number;
  discarded_tail_bins: number;
  error_model: string;
}

const prefix = 'QuickLook/LightCurve/segments:';

export default function Segments({ name, id, dt, disabled }: { name: string; id: string; dt: number; disabled: boolean }) {
  const [length, setLength] = useWorkspaceState(prefix + 'length', '16');
  const [output, setOutput] = useWorkspaceState(prefix + 'output', '');
  const [quantity, setQuantity] = useWorkspaceState<Quantity>(prefix + 'quantity', 'mean_rate');
  const [cancelError, setCancelError] = useState('');
  const { result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    runWithProgress, job, backendAvailable } = useAnalysisRunner<SegmentTable>('Light curve segment variability');
  const size = parsePositiveNumber(length);
  const bins = Math.round((size ?? 0) / dt);
  const valid = size && Number.isSafeInteger(bins) && bins >= 2 && Math.abs(size - bins * dt) <= size * 1e-12;
  const problem = storeAsError(output);
  const params = { name, expected_result_id: id, segment_size: size, ...storeAsParam(output) };
  const inputs = { operation: 'lightcurve_segments', ...params };
  const enabled = backendAvailable && !disabled && !running && valid && !problem;
  const values = result?.[quantity];
  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<SegmentTable>(
      () => apiClient.post<{ job_id: string }>('/api/lightcurve/segments', { ...params, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const generation = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(generation)) setCancelError(response.message);
  }

  return <Stack component="section" aria-label="Segment variability" spacing={2} sx={{ mt: 2 }}>
    <Divider />
    <Typography variant="h6">Segment variability</Typography>
    <Typography variant="body2">Measure complete segments of {name}. Groups restart at each gap.</Typography>
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
      <TextField size="small" label="Variability segment (s)" value={length} onChange={e => setLength(e.target.value)}
        error={!valid} helperText={valid ? `${bins} bins per segment` : 'Use a whole number of at least two bins'} />
      <TextField size="small" label="Store segment table as (optional)" value={output}
        onChange={e => setOutput(e.target.value)} error={Boolean(problem)}
        helperText={problem ?? 'Name the table to export all measurements.'} />
    </Stack>
    <Button variant="outlined" disabled={!enabled} onClick={compute}>Measure segments</Button>
    {running && <>
      <LinearProgress aria-label="Segment variability progress" />
      <Typography role="status">{job?.progress_message || 'Preparing light curve'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel measurement</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    <StoredResultNotice name={resultInputs?.output_name} resultId={resultIdentity?.resultId}
      kind="lightcurve_segments" stale={resultStale} backendAvailable={backendAvailable} />
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result && values && <>
      {result.lightcurve_id !== id && <Alert severity="warning">
        These measurements belong to a different curve, {result.lightcurve_name} ({result.lightcurve_id}).
      </Alert>}
      <Typography variant="body2">
        {result.n_segments} {result.n_segments === 1 ? 'segment' : 'segments'} of {result.segment_size} s
        · {result.samples_per_segment} bins each · {result.error_model === 'gauss' ? 'Gaussian' : 'Poisson'} errors
        · {result.excluded_bins} {result.excluded_bins === 1 ? 'bin' : 'bins'} excluded by GTI or exposure checks
        · {result.discarded_tail_bins} trailing {result.discarded_tail_bins === 1 ? 'bin' : 'bins'} omitted
      </Typography>
      <Typography variant="body2">
        Sample variance uses N − 1. Excess variance subtracts the mean squared measurement error.
      </Typography>
      {result.warnings.map((message, index) => <Alert key={index} severity="warning">{message}</Alert>)}
      <TextField select size="small" label="Segment quantity" value={quantity}
        onChange={e => setQuantity(e.target.value as Quantity)}>
        {Object.entries(quantities).map(([field, label]) => <MenuItem value={field} key={field}>{label}</MenuItem>)}
      </TextField>
      {values.some(value => value !== null) ? <PlotlyChart workspaceKey={prefix + resultIdentity?.resultId + ':' + quantity}
        data={[{ type: 'scattergl', mode: 'markers', x: result.time.slice(), y: values.slice(),
          ...(quantity === 'mean_rate' && { error_y: { type: 'data' as const, array: result.mean_rate_error.slice(), visible: true } }),
        }]}
        layout={{ xaxis: { title: { text: 'Segment centre (s)' } }, yaxis: { title: { text: quantities[quantity] } } }} />
        : <Alert severity="info">This measurement is undefined for every segment. Inspect the signed excess variance.</Alert>}
    </>}
  </Stack>;
}
