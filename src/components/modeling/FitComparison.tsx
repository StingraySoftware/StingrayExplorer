import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Alert, Button, Card, CardContent, Collapse, FormControl, InputLabel, LinearProgress,
  MenuItem, Select, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Typography,
} from '@mui/material';
import { apiClient } from '@/api/client';
import type { PSDFitResult } from '@/api/modelingApi';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { componentDefinition, continua, counts } from './psdComponents';

type Fit = Pick<PSDFitResult, 'name' | 'result_id' | 'backend_session_id' | 'parent' | 'model'>;
interface Comparison {
  spectrum: Fit['parent'];
  fits: Record<string, Pick<Fit, 'name' | 'model' | 'result_id'>>;
  n_free: number[];
  log_likelihood: number[];
  aic: number[];
  bic: number[];
  delta_log_likelihood: number[];
  delta_aic: number[];
  delta_bic: number[];
  n_bins: number;
  min_freq: number;
  max_freq: number;
  norm: string;
  m: number;
  nested: boolean;
  grouping?: { bin_counts: number[] };
  warnings: string[];
}

const key = 'Modeling/FitComparison:';
const fitKey = (fit: Fit) => JSON.stringify([fit.name, fit.result_id, fit.backend_session_id, fit.parent.result_id]);
const labels = new Map(continua.flatMap(({ code }) => counts.map((count) => {
  const shape = componentDefinition(code, count)!;
  return [shape.value, shape.label] as const;
})));

export function comparisonIssue(first?: Fit, second?: Fit) {
  if (!first || !second) return '';
  if (first.result_id === second.result_id) return 'Choose two different fits.';
  if (first.parent.name !== second.parent.name || first.parent.result_id !== second.parent.result_id ||
      first.parent.backend_session_id !== second.parent.backend_session_id) return 'Both fits must use the same original spectrum.';
  return '';
}

function ComparisonPanel() {
  const [reference, setReference] = useWorkspaceState(key + 'first', '');
  const [candidate, setCandidate] = useWorkspaceState(key + 'second', '');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const runner = useAnalysisRunner<Comparison>('PSD fit comparison');
  const { backendAvailable, result, job, running, error, resultIdentity } = runner;
  const catalog = useQuery({
    queryKey: ['psd-comparison-fits', captureBackendEpoch().version],
    queryFn: () => apiClient.get<Fit[]>('/api/modeling/fits'),
    enabled: backendAvailable, retry: false, refetchOnWindowFocus: false,
  });
  const fits = catalog.data?.success ? catalog.data.data ?? [] : [];
  const first = fits.find((fit) => fitKey(fit) === reference);
  const second = fits.find((fit) => fitKey(fit) === candidate);
  const issue = comparisonIssue(first, second);
  const controls = [
    { label: 'Reference fit', value: reference, update: setReference, selected: first },
    { label: 'Comparison fit', value: candidate, update: setCandidate, selected: second },
  ];
  const settings = {
    fit_names: controls.map(({ selected }) => selected?.name ?? ''),
    expected_fit_ids: controls.map(({ selected }) => selected?.result_id ?? ''),
    ...storeAsParam(output),
  };
  const inputs = { operation: 'psd_comparison', ...settings };
  const ready = Boolean(first && second && !issue && backendAvailable && !running && !storeAsError(output));
  function compare() {
    if (!ready) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Comparison>(
      () => apiClient.post<{ job_id: string }>('/api/modeling/compare', { ...settings, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  return <Stack spacing={2} sx={{ mt: 2 }}>
    <Typography variant="body2">Use the same original spectrum and exactly the same frequency bins. No posterior is needed.</Typography>
    <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
      {controls.map(({ label, value, update, selected }, i) => <FormControl key={label} size="small" fullWidth>
        <InputLabel id={'compare-fit-' + i}>{label}</InputLabel>
        <Select labelId={'compare-fit-' + i} label={label} value={value} onChange={(event) => update(event.target.value)} disabled={!backendAvailable || catalog.isPending || running}>
          {value && !selected && <MenuItem value={value} disabled>Saved fit unavailable</MenuItem>}
          {fits.map((fit) => <MenuItem key={fitKey(fit)} value={fitKey(fit)}>{fit.name} · {labels.get(fit.model) ?? fit.model} · {fit.parent.name}</MenuItem>)}
        </Select>
      </FormControl>)}
    </Stack>
    {catalog.error || catalog.data?.success === false ? <Alert severity="error">{catalog.error?.message ?? catalog.data?.message}</Alert> : null}
    {catalog.data?.success && fits.length < 2 && <Alert severity="info">Store two fits in Model Builder before comparing them.</Alert>}
    {issue && <Alert severity="warning">{issue}</Alert>}
    <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ alignItems: 'flex-start' }}>
      <StoreAsField value={output} onChange={setOutput} />
      <Button variant="contained" disabled={!ready} onClick={compare}>Compare fits</Button>
      <Button disabled={!backendAvailable || catalog.isFetching || running} onClick={() => void catalog.refetch()}>Refresh fit list</Button>
    </Stack>
    {running && <LinearProgress aria-label="Comparing fits" />}
    {running && job && <Button onClick={() => void cancel()}>Cancel comparison</Button>}
    {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    <StoredResultNotice kind="psd_comparison" name={runner.resultInputs?.output_name}
      resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
    <AnalysisResultIdentity inputs={runner.resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={runner.resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result && <>
      <Typography>{result.spectrum.name} · {result.n_bins} common bins · {result.min_freq}–{result.max_freq} Hz · {result.norm} · {result.m} temporal averages{result.grouping ? " · grouped Gamma likelihood" : ""}</Typography>
      <TableContainer><Table size="small" aria-label="Fit comparison statistics">
        <TableHead><TableRow>{['Fit', 'Free', 'Log likelihood', 'AIC', 'BIC', 'Δ log likelihood', 'Δ AIC', 'Δ BIC'].map((label) => <TableCell key={label}>{label}</TableCell>)}</TableRow></TableHead>
        <TableBody>{[0, 1].map((i) => {
          const fit = result.fits[String(i + 1)];
          return <TableRow key={fit.result_id}><TableCell>{fit.name}<br />{labels.get(fit.model) ?? fit.model}</TableCell>
            <TableCell>{result.n_free[i]}</TableCell>
            {(['log_likelihood', 'aic', 'bic', 'delta_log_likelihood', 'delta_aic', 'delta_bic'] as const).map((field) =>
              <TableCell key={field}>{result[field][i].toPrecision(8)}</TableCell>)}
          </TableRow>;
        })}</TableBody>
      </Table></TableContainer>
      <Typography variant="body2">Differences subtract the first row. Lower AIC and BIC favor a model under their assumptions. {result.nested ? 'The second model contains the reference under the declared bounds.' : 'Nesting in this order has not been established.'}</Typography>
      {result.warnings.map((message, index) => <Alert key={index} severity="warning">{message}</Alert>)}
    </>}
  </Stack>;
}

export default function FitComparison() {
  const [expanded, setExpanded] = useWorkspaceState(key + 'expanded', false);
  return <Card variant="outlined" component="section" aria-label="Descriptive comparison" sx={{ mb: 2 }}>
    <CardContent>
      <Button aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>Compare fits on identical bins</Button>
      <Collapse in={expanded} mountOnEnter><ComparisonPanel /></Collapse>
    </CardContent>
  </Card>;
}
