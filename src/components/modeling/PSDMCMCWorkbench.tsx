import { requiresPositive } from './psdComponents';
import { useEffect, useInsertionEffect, useRef, useSyncExternalStore } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Alert, Button, Card, CardContent, CircularProgress, FormControl, Grid, InputLabel,
  LinearProgress, MenuItem, Select, Stack, TextField, Typography,
} from '@mui/material';
import PageTemplate from '@/components/common/PageTemplate';
import { useWorkspaceState } from '@/api/workspaceSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import {
  posteriorApi, type PosteriorFitSource, type PosteriorPrior, type PriorKind,
  type PSDPosteriorView, type PSDSamplingRequest,
} from '@/api/posteriorApi';
import {
  beginPosteriorJob, capturePosteriorSource, invalidatePosteriorSource,
  isPosteriorSourceCurrent, posteriorJob, PSD_POSTERIOR_ANALYSIS_LABEL,
  PSD_POSTERIOR_WORKSPACE_KEY, selectPosteriorSource, subscribePosteriorJob,
  updatePosteriorJob,
} from '@/api/posteriorSession';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import PSDPosteriorResults, { posteriorNumber, posteriorParameterLabel } from './PSDPosteriorResults';

interface PriorDraft { kind: string; lower: string; upper: string; location?: string; scale?: string }
const hasShape = (kind: string): kind is 'truncated_normal' | 'truncated_cauchy' =>
  kind === 'truncated_normal' || kind === 'truncated_cauchy';
type PriorDrafts = Record<string, PriorDraft>;
const key = (field: string) => `${PSD_POSTERIOR_WORKSPACE_KEY}:${field}`;
const sourceValue = (fit: PosteriorFitSource) => JSON.stringify([
  fit.name, fit.result_id, fit.backend_session_id,
  fit.parent?.result_id, fit.parent?.backend_session_id,
]);
const finiteNumber = (value: string) => value.trim() !== '' && Number.isFinite(Number(value)) ? Number(value) : null;
const integerWithin = (value: number | null, lower: number, upper: number): value is number =>
  value !== null && Number.isInteger(value) && value >= lower && value <= upper;
const priorDraft = (value: unknown): PriorDraft => {
  const row = value !== null && typeof value === 'object' ? value as Record<string, unknown> : {};
  return {
    kind: typeof row.kind === 'string' ? row.kind : '',
    lower: typeof row.lower === 'string' ? row.lower : '',
    upper: typeof row.upper === 'string' ? row.upper : '',
    ...(typeof row.location === 'string' ? { location: row.location } : {}),
    ...(typeof row.scale === 'string' ? { scale: row.scale } : {}),
  };
};

/** Posterior input drafts and request authority survive route changes. */
export default function PSDMCMCWorkbench() {
  const [selected, setSelected] = useWorkspaceState(key('selected'), '');
  const [outputName, setOutputName] = useWorkspaceState(key('outputName'), 'psd_posterior');
  const [priors, setPriors] = useWorkspaceState<PriorDrafts>(key('priors'), {});
  const [walkersText, setWalkersText] = useWorkspaceState(key('walkers'), '32');
  const [warmupText, setWarmupText] = useWorkspaceState(key('warmupSteps'), '500');
  const [stepsText, setStepsText] = useWorkspaceState(key('sampleSteps'), '2000');
  const [seedText, setSeedText] = useWorkspaceState(key('seed'), '20261112');
  const [predictiveText, setPredictiveText] = useWorkspaceState(key('predictiveDraws'), '256');
  const runner = useAnalysisRunner<PSDPosteriorView>(PSD_POSTERIOR_ANALYSIS_LABEL);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const job = useSyncExternalStore(subscribePosteriorJob, posteriorJob, () => null);
  const epoch = captureBackendEpoch();
  const catalog = useQuery({
    queryKey: ['posterior-fits', epoch.version], queryFn: posteriorApi.listFits,
    enabled: runner.backendAvailable, retry: false, refetchOnWindowFocus: false,
  });
  const sources = catalog.data?.success ? catalog.data.data ?? [] : [];
  const source = sources.find((fit) => sourceValue(fit) === selected);
  const sourceAvailable = runner.backendAvailable && Boolean(source?.eligible && source.result_id && source.parent);
  const authorityKey = JSON.stringify([epoch.version, selected]);
  const definitiveMissingSource = catalog.isSuccess && catalog.data?.success === true && selected !== '' && !sourceAvailable;
  useInsertionEffect(() => {
    selectPosteriorSource(authorityKey);
    if (definitiveMissingSource) invalidatePosteriorSource();
  }, [authorityKey, definitiveMissingSource]);
  const parameters = source?.parameters ?? [];
  const free = parameters.filter((parameter) => !parameter.fixed);
  const priorInputs: Record<string, PosteriorPrior> = {};
  let priorError = '';
  if (Object.keys(priors).some((name) => !free.some((parameter) => parameter.name === name))) {
    priorError = 'The saved prior draft includes parameters outside this fit. Review or initialize its priors again.';
  }
  for (const parameter of free) {
    const draft = priorDraft(priors[parameter.name]);
    const lower = finiteNumber(draft.lower);
    const upper = finiteNumber(draft.upper);
    const needsPositive = requiresPositive(parameter.name);
    const needsNonnegative = parameter.name !== 'continuum_index';
    if ((draft.kind !== 'uniform' && draft.kind !== 'log_uniform' && !hasShape(draft.kind)) || lower === null || upper === null || lower >= upper ||
      (needsPositive && lower <= 0) || (needsNonnegative && lower < 0) ||
      (draft.kind === 'log_uniform' && lower <= 0) || parameter.value < lower || parameter.value > upper) {
      priorError ||= `${posteriorParameterLabel(parameter.name)}: choose an explicit proper prior with finite bounds containing the fitted starting value. Log-uniform bounds must be positive.`;
    } else if (hasShape(draft.kind)) {
      const location = finiteNumber(draft.location ?? '');
      const scale = finiteNumber(draft.scale ?? '');
      if (location === null || location < lower || location > upper || scale === null || scale <= 0) {
        priorError ||= posteriorParameterLabel(parameter.name) + ' needs a location inside its bounds and a positive scale.';
      } else priorInputs[parameter.name] = { kind: draft.kind, lower, upper, location, scale };
    } else priorInputs[parameter.name] = { kind: draft.kind, lower, upper };
  }
  const walkers = finiteNumber(walkersText);
  const warmup = finiteNumber(warmupText);
  const steps = finiteNumber(stepsText);
  const seed = finiteNumber(seedText);
  const predictiveDraws = finiteNumber(predictiveText);
  const samplerValid = integerWithin(walkers, Math.max(4, 2 * free.length), 128) && walkers % 2 === 0 &&
    integerWithin(warmup, 20, 10000) && integerWithin(steps, 20, 20000) &&
    integerWithin(seed, 0, 4294967295) && integerWithin(predictiveDraws, 32, 512);
  const totalDraws = samplerValid ? walkers * (warmup + steps) : null;
  const retainedDraws = samplerValid ? walkers * steps : null;
  const cells = totalDraws !== null ? totalDraws * (free.length + 3) : null;
  const work = totalDraws !== null && source ? totalDraws * source.n_bins : null;
  const budgetValid = totalDraws !== null && totalDraws <= 250000 && retainedDraws !== null && retainedDraws <= 200000 &&
    cells !== null && cells <= 4000000 && work !== null && work <= 1000000000;
  const outputValid = /^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$/.test(outputName.trim());
  const canSample = sourceAvailable && free.length > 0 && !priorError && samplerValid && budgetValid && outputValid && !runner.running;
  const currentInputs = {
    operation: 'psd_posterior', fit_name: source?.name ?? '', expected_fit_id: source?.result_id ?? '',
    output_name: outputName.trim(), priors: priorInputs, walkers, warmup_steps: warmup,
    sample_steps: steps, seed, predictive_draws: predictiveDraws,
  };
  const chooseSource = (value: string) => {
    if (!mounted.current || !isBackendEpochCurrent(epoch) || value === selected) return;
    selectPosteriorSource(JSON.stringify([epoch.version, value]));
    setSelected(value);
    setPriors({});
  };
  const initializePriors = () => {
    if (!mounted.current || !isBackendEpochCurrent(epoch)) return;
    setPriors(Object.fromEntries(free.map((parameter) => [parameter.name, {
      kind: 'uniform', lower: String(parameter.lower), upper: String(parameter.upper),
    }])));
  };
  const changePrior = (name: string, field: keyof PriorDraft, value: string) => {
    if (!mounted.current || !isBackendEpochCurrent(epoch)) return;
    setPriors((previous) => ({ ...previous, [name]: { ...priorDraft(previous[name]), [field]: value } }));
  };
  const sample = () => {
    if (!mounted.current || !isBackendEpochCurrent(epoch) || !canSample || !source?.parent || walkers === null || warmup === null || steps === null || seed === null || predictiveDraws === null) return;
    const sourceParent = source.parent;
    const submitted: Omit<PSDSamplingRequest, 'background'> = {
      fit_name: source.name, expected_fit_id: source.result_id, output_name: outputName.trim(), priors: priorInputs,
      walkers, warmup_steps: warmup, sample_steps: steps, seed, predictive_draws: predictiveDraws,
    };
    const sourceAuthority = capturePosteriorSource(authorityKey);
    if (!isPosteriorSourceCurrent(sourceAuthority)) return;
    const run = beginPosteriorJob();
    void runner.run(async () => {
      const response = await runBackgroundAnalysis<PSDPosteriorView>(
        () => posteriorApi.startSampling(submitted), { onJob: (next) => updatePosteriorJob(run, next) },
      );
      if (!isBackendEpochCurrent(run.epoch) || !isPosteriorSourceCurrent(sourceAuthority)) {
        const message = 'The selected fit changed while sampling. The response was not attached to the current selection.';
        return { success: false, data: null, message, error: message };
      }
      if (response.success && response.data && (
        response.data.parent_fit.name !== source.name || response.data.parent_fit.result_id !== source.result_id ||
        response.data.parent_fit.backend_session_id !== source.backend_session_id ||
        response.data.source_spectrum.name !== sourceParent.name || response.data.source_spectrum.result_id !== sourceParent.result_id ||
        response.data.source_spectrum.backend_session_id !== sourceParent.backend_session_id
      )) {
        const message = 'The returned posterior belongs to a different fit or spectrum. The previous result was kept.';
        return { success: false, data: null, message, error: message };
      }
      return response;
    }, { operation: 'psd_posterior', ...submitted });
  };
  const cancel = () => { if (mounted.current && isBackendEpochCurrent(epoch) && job) void jobApi.cancelJob(job.id); };
  const jobActive = runner.running && job && ['pending', 'running'].includes(job.status);

  return <PageTemplate title="MCMC Fitting" description="Sample PSD parameter distributions with explicit priors and qualified diagnostics" category="Modeling" status="ready">
    <Grid container spacing={3}>
      <Grid size={{ xs: 12, lg: 4 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
        <Typography variant="h6">Posterior sampling inputs</Typography>
        <FormControl size="small" fullWidth><InputLabel id="posterior-fit-label">Stored fit</InputLabel>
          <Select labelId="posterior-fit-label" label="Stored fit" value={selected} disabled={!runner.backendAvailable || catalog.isPending} onChange={(event) => chooseSource(event.target.value)}>
            <MenuItem value="">Select a fit</MenuItem>
            {selected && !source ? <MenuItem value={selected} disabled>Saved fit unavailable in the current backend</MenuItem> : null}
            {sources.map((fit) => <MenuItem key={sourceValue(fit)} value={sourceValue(fit)} disabled={!fit.eligible || !fit.result_id}>
              {fit.name} ({fit.model}){!fit.eligible ? ` — ${fit.reason ?? 'unsupported fit'}` : ''}
            </MenuItem>)}
          </Select>
        </FormControl>
        <Button size="small" disabled={!runner.backendAvailable || catalog.isFetching} onClick={() => void catalog.refetch()}>Refresh fits</Button>
        {catalog.error || (catalog.data && !catalog.data.success) ? <Alert severity="error">{catalog.error instanceof Error ? catalog.error.message : catalog.data?.message || 'The fit catalog could not be loaded.'}</Alert> : null}
        {!runner.backendAvailable ? <Alert severity="info">Wait for the backend before starting sampling. Recorded posteriors remain visible.</Alert> : null}
        {!catalog.isPending && sources.length === 0 && runner.backendAvailable ? <Alert severity="info">Store a PSD fit in Model Builder or MLE Fitting before sampling its posterior.</Alert> : null}
        {sources.filter((fit) => !fit.eligible).map((fit) => <Alert key={sourceValue(fit)} severity="info">{fit.name}: {fit.reason ?? 'This fit cannot be sampled.'}</Alert>)}
        {source ? <><Typography variant="body2">{source.n_bins.toLocaleString()} fitted bins · {source.norm} normalization · {free.length} free parameters</Typography>
          <Typography variant="caption" sx={{ overflowWrap: 'anywhere' }}>Fit ID: {source.result_id}</Typography>
          {source.group_range ? <Alert severity="warning">Grouped Gamma sampling uses the temporal averaging count multiplied by the number of original Fourier bins in each group ({source.group_range.join('–')}). Review the common-mean approximation before sampling.</Alert> : null}
          {source.warnings.map((warning) => <Alert key={warning} severity="warning">Parent fit: {warning}</Alert>)}</> : null}
        <TextField label="Store posterior as" size="small" value={outputName} error={!outputValid} onChange={(event) => setOutputName(event.target.value)} helperText="Choose a new name; stored posterior products are not overwritten." />
        <Alert severity="info">Priors are explicit scientific choices. Fit bounds are optimization constraints until you deliberately use them as priors. Review every prior before sampling.</Alert>
        <Button size="small" onClick={initializePriors} disabled={!sourceAvailable || free.length === 0}>Use fit bounds as uniform priors</Button>
        {parameters.map((parameter) => {
          const label = posteriorParameterLabel(parameter.name);
          if (parameter.fixed) return <Alert key={parameter.name} severity="info">{label} is fixed at {posteriorNumber(parameter.value)}. No prior is sampled for this parameter.</Alert>;
          const draft = priorDraft(priors[parameter.name]);
          const kindValid = draft.kind === 'uniform' || draft.kind === 'log_uniform' || hasShape(draft.kind);
          return <Stack key={parameter.name} spacing={1} sx={{ p: 1.5, border: 1, borderColor: 'divider', borderRadius: 1 }}>
            <Typography variant="subtitle2">{label} · fitted start {posteriorNumber(parameter.value)}</Typography>
            <FormControl size="small"><InputLabel id={`prior-${parameter.name}-label`}>{label} prior</InputLabel>
              <Select labelId={`prior-${parameter.name}-label`} label={`${label} prior`} value={kindValid ? draft.kind : ''} onChange={(event) => changePrior(parameter.name, 'kind', event.target.value as PriorKind)}>
                <MenuItem value="" disabled>Choose a prior</MenuItem><MenuItem value="uniform">Uniform</MenuItem><MenuItem value="log_uniform">Log-uniform</MenuItem>
                <MenuItem value="truncated_normal">Truncated normal</MenuItem>
                <MenuItem value="truncated_cauchy">Truncated Cauchy</MenuItem>
              </Select>
            </FormControl>
            <Stack direction="row" spacing={1}>
              <TextField label="Lower" size="small" value={draft.lower} slotProps={{ htmlInput: { 'aria-label': `${label} lower prior bound` } }} onChange={(event) => changePrior(parameter.name, 'lower', event.target.value)} />
              <TextField label="Upper" size="small" value={draft.upper} slotProps={{ htmlInput: { 'aria-label': `${label} upper prior bound` } }} onChange={(event) => changePrior(parameter.name, 'upper', event.target.value)} />
            </Stack>
            {hasShape(draft.kind) && <>
              <Stack direction="row" spacing={1}>
                <TextField label="Location" size="small" value={draft.location ?? ''} slotProps={{ htmlInput: { 'aria-label': label + ' prior location' } }} onChange={(event) => changePrior(parameter.name, 'location', event.target.value)} />
                <TextField label="Scale" size="small" value={draft.scale ?? ''} slotProps={{ htmlInput: { 'aria-label': label + ' prior scale' } }} onChange={(event) => changePrior(parameter.name, 'scale', event.target.value)} />
              </Stack>
              <Typography variant="caption">Enter the {draft.kind === 'truncated_normal' ? 'mean and standard deviation' : 'median and half width at half maximum'} before truncation, in parameter units.</Typography>
            </>}
          </Stack>;
        })}
        {priorError && source ? <Alert severity="warning">{priorError}</Alert> : null}
        <Stack direction="row" spacing={1}>
          <TextField label="Walkers" size="small" value={walkersText} onChange={(event) => setWalkersText(event.target.value)} helperText={`Even; ${Math.max(4, 2 * free.length)}–128`} />
          <TextField label="Warmup steps" size="small" value={warmupText} onChange={(event) => setWarmupText(event.target.value)} helperText="Discarded; 20–10,000" />
        </Stack>
        <Stack direction="row" spacing={1}>
          <TextField label="Retained steps" size="small" value={stepsText} onChange={(event) => setStepsText(event.target.value)} helperText="Per walker; 20–20,000" />
          <TextField label="Predictive draws" size="small" value={predictiveText} onChange={(event) => setPredictiveText(event.target.value)} helperText="32–512" />
        </Stack>
        <TextField label="Random seed" size="small" value={seedText} onChange={(event) => setSeedText(event.target.value)} helperText="Integer from 0 to 4,294,967,295" />
        {!samplerValid ? <Alert severity="warning">Enter valid integer sampler settings. Walkers must be even and at least twice the number of free parameters.</Alert> : null}
        {retainedDraws !== null ? <Typography variant="body2">Planned retained draws: {retainedDraws.toLocaleString()}. Warmup and retained draws together: {totalDraws?.toLocaleString()}.</Typography> : null}
        {samplerValid && source && !budgetValid ? <Alert severity="warning">This run exceeds the sampling budget. Use at most 200,000 retained draws, 250,000 total draws, 4,000,000 stored cells and 1,000,000,000 likelihood-bin evaluations. Reduce steps/walkers or select a fit with fewer bins.</Alert> : null}
        <Button variant="contained" disabled={!canSample} onClick={sample} startIcon={runner.running ? <CircularProgress size={16} /> : undefined}>Sample posterior</Button>
        <Typography variant="caption">Sampling uses the original fit bins and fixed parameters. A completed run may still be statistically insufficient; inspect its diagnostics.</Typography>
      </Stack></CardContent></Card></Grid>
      <Grid size={{ xs: 12, lg: 8 }}><Stack spacing={2}>
        {runner.error ? <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert> : null}
        {jobActive ? <Card variant="outlined"><CardContent><Stack spacing={1}>
          <Typography>{job.progress_message || 'Sampling the submitted posterior'}</Typography>
          <LinearProgress variant="determinate" value={Math.max(0, Math.min(100, job.progress * 100))} />
          <Button color="warning" onClick={cancel}>Cancel sampling</Button>
        </Stack></CardContent></Card> : runner.running ? <Alert severity="info">Submitting the posterior to a scientific worker…</Alert> : null}
        {runner.result ? <PSDPosteriorResults result={runner.result} inputs={runner.resultInputs} currentInputs={currentInputs}
          identity={runner.resultIdentity} status={runner.resultStatus} warnings={runner.warnings}
          latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} /> : <Alert severity="info">Choose a stored fit and explicit priors, then sample its posterior. Recorded results will appear here.</Alert>}
      </Stack></Grid>
    </Grid>
  </PageTemplate>;
}
