import { Alert, Button, Stack, TextField, Typography } from '@mui/material';
import type { Data } from 'plotly.js';
import { useWorkspaceState } from '@/api/workspaceSession';
import { apiClient } from '@/api/client';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { parseNumber } from '@/utils/numbers';
import AnalysisResultIdentity from './AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from './StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';

interface Covariance {
  freq: number[];
  covariance_real: (number | null)[];
  covariance_imag: (number | null)[];
  error_real: (number | null)[];
  error_imag: (number | null)[];
  reference_noise: number;
  parent_result_id: string;
  warnings: string[];
}

export function covarianceTraces(data: Covariance): Data[] {
  return (['real', 'imag'] as const).map(part => ({
    type: 'scattergl', mode: 'markers', name: part === 'real' ? 'Real' : 'Imaginary',
    x: data.freq.slice(), y: data[`covariance_${part}`].slice(),
    error_y: {
      type: 'data', visible: true,
      array: data[`error_${part}`].map(value => value ?? NaN),
    },
  }));
}

export default function ComplexCovariance({ page, name, id, disabled }: {
  page: string; name: string; id: string; disabled: boolean;
}) {
  const key = 'QuickLook/' + page + '/covariance:';
  const [noise, setNoise] = useWorkspaceState(key + 'noise', '');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const runner = useAnalysisRunner<Covariance>(page + ' complex covariance');
  const { result, resultIdentity, resultStatus, resultInputs, running, error } = runner;
  const level = parseNumber(noise);
  const invalid = noise.trim() !== '' && (level === null || level < 0);
  const problem = storeAsError(output);
  const params = { name, expected_result_id: id, reference_noise: level, ...storeAsParam(output) };
  const inputs = { operation: 'complex_covariance', ...params };
  const ready = !disabled && runner.backendAvailable && !running && !problem && !invalid;
  function compute() {
    if (!ready) return;
    void runner.run(() => apiClient.post<Covariance>('/api/spectrum/complex-covariance', params), inputs);
  }
  return <Stack component="section" aria-label="Complex covariance" spacing={2}>
    <Typography variant="h6">Complex covariance</Typography>
    <Typography variant="body2">
      Input 2 is the reference. Only bins with positive reference power above noise have a defined covariance.
      Error bars assume fixed reference power and noise.
    </Typography>
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
      <TextField size="small" label="Reference noise" value={noise} error={invalid}
        onChange={event => setNoise(event.target.value)} helperText="(counts/s)²/Hz. Leave blank for Poisson noise." />
      <TextField size="small" label="Store covariance as (optional)" value={output} error={Boolean(problem)}
        onChange={event => setOutput(event.target.value)} helperText={problem ?? 'Save all frequency bins for export'} />
      <Button disabled={!ready} variant="outlined" onClick={compute}>Compute complex covariance</Button>
    </Stack>
    {error && <Alert severity="error">{error}</Alert>}
    {result && result.parent_result_id !== id &&
      <Alert severity="warning">This covariance belongs to an earlier spectrum with ID {result.parent_result_id}.</Alert>}
    <StoredResultNotice kind="complex_covariance" name={resultInputs?.output_name}
      resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={runner.backendAvailable} />
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity} status={resultStatus} />
    {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
    {result && <>
      <Typography variant="body2">Reference noise used · {result.reference_noise.toPrecision(6)} (counts/s)²/Hz</Typography>
      <PlotlyChart workspaceKey={key + resultIdentity?.resultId} data={covarianceTraces(result)} layout={{
        xaxis: { title: { text: 'Frequency (Hz)' } },
        yaxis: { title: { text: 'Covariance (counts/s)' } },
      }} height={320} />
    </>}
  </Stack>;
}
