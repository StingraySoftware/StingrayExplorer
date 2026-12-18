import FitComparison from './FitComparison';
import { useEffect, useInsertionEffect, useRef, useSyncExternalStore } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Alert, Button, Card, CardContent, CircularProgress, FormControl, Grid, InputLabel,
  LinearProgress, MenuItem, Select, Stack, TextField, Typography,
} from '@mui/material';
import PageTemplate from '@/components/common/PageTemplate';
import { useAssessmentDraft } from '@/api/assessmentDraft';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import {
  assessmentApi, type AssessmentFitInput, type AssessmentPosteriorInput,
  type PSDAssessmentRequest, type PSDAssessmentView,
} from '@/api/assessmentApi';
import {
  assessmentJob, beginAssessmentJob, captureAssessmentSource, invalidateAssessmentSource,
  isAssessmentSourceCurrent, PSD_ASSESSMENT_ANALYSIS_LABEL,
  selectAssessmentSource, subscribeAssessmentJob, updateAssessmentJob,
} from '@/api/assessmentSession';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import type { ScientificParent } from '@/api/posteriorApi';
import PSDAssessmentResults from './PSDAssessmentResults';

const fitValue = (fit: AssessmentFitInput) => JSON.stringify([
  fit.name, fit.result_id, fit.backend_session_id,
  fit.parent?.name, fit.parent?.result_id, fit.parent?.backend_session_id,
]);
const posteriorValue = (posterior: AssessmentPosteriorInput) => JSON.stringify([
  posterior.name, posterior.result_id, posterior.backend_session_id,
  posterior.parent_fit?.name, posterior.parent_fit?.result_id, posterior.parent_fit?.backend_session_id,
  posterior.source_spectrum?.name, posterior.source_spectrum?.result_id, posterior.source_spectrum?.backend_session_id,
]);
const sameIdentity = (left: ScientificParent | null | undefined, right: ScientificParent | null | undefined) =>
  Boolean(left && right && left.name === right.name && left.result_id === right.result_id && left.backend_session_id === right.backend_session_id);
const finiteNumber = (value: string) => value.trim() !== '' && Number.isFinite(Number(value)) ? Number(value) : null;
const integerWithin = (value: number | null, lower: number, upper: number): value is number =>
  value !== null && Number.isInteger(value) && value >= lower && value <= upper;

/** Keep the selected fits, null posterior and unsent controls separate from a completed assessment. */
export default function PSDAssessmentWorkbench() {
  const draft = useAssessmentDraft();
  const selectedNull = draft.text('nullFit');
  const selectedAlternative = draft.text('alternativeFit');
  const selectedPosterior = draft.text('posterior');
  const outputName = draft.text('outputName');
  const simulationsText = draft.text('simulations');
  const seedText = draft.text('seed');
  const iterationsText = draft.text('maxIterations');
  const startsText = draft.text('starts');
  const runner = useAnalysisRunner<PSDAssessmentView>(PSD_ASSESSMENT_ANALYSIS_LABEL);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const job = useSyncExternalStore(subscribeAssessmentJob, assessmentJob, () => null);
  const epoch = captureBackendEpoch();
  const catalog = useQuery({
    queryKey: ['assessment-inputs', epoch.version], queryFn: assessmentApi.listInputs,
    enabled: runner.backendAvailable, retry: false, refetchOnWindowFocus: false,
  });
  const fits = catalog.data?.success ? catalog.data.data?.fits ?? [] : [];
  const posteriors = catalog.data?.success ? catalog.data.data?.posteriors ?? [] : [];
  const nullFits = fits.filter((fit) => fit.model === 'power_law_constant');
  const alternatives = fits.filter((fit) => fit.model === 'power_law_lorentzian_constant');
  const nullFit = nullFits.find((fit) => fitValue(fit) === selectedNull);
  const alternative = alternatives.find((fit) => fitValue(fit) === selectedAlternative);
  const posterior = posteriors.find((item) => posteriorValue(item) === selectedPosterior);
  const nullAvailable = Boolean(nullFit?.eligible && nullFit.result_id && nullFit.parent);
  const alternativeAvailable = Boolean(alternative?.eligible && alternative.result_id && alternative.parent);
  const posteriorAvailable = Boolean(posterior?.eligible && posterior.result_id);
  let pairError = '';
  if (nullFit && alternative && (!sameIdentity(nullFit.parent, alternative.parent) ||
    nullFit.norm !== alternative.norm || nullFit.m !== alternative.m || nullFit.n_bins !== alternative.n_bins ||
    JSON.stringify(nullFit.frequency_range) !== JSON.stringify(alternative.frequency_range))) {
    pairError = 'Both fits must use the same original spectrum, fitted frequency bins, normalization and averaging.';
  }
  if (nullFit && alternative && nullFit.parameters.some((parameter) => {
    const other = alternative.parameters.find((row) => row.name === parameter.name);
    return !other || parameter.fixed !== other.fixed || parameter.lower !== other.lower || parameter.upper !== other.upper ||
      (parameter.fixed && parameter.value !== other.value);
  })) {
    pairError = 'Continuum parameters must have matching bounds and fixed/free choices in both fits; fixed values must match.';
  }
  if (nullFit && posterior && (!sameIdentity(nullFit, posterior.parent_fit) || !sameIdentity(nullFit.parent, posterior.source_spectrum))) {
    pairError = 'Choose the verified posterior of the selected null continuum fit and its original spectrum.';
  }
  if ((nullFit && nullFit.n_bins > 8192) || (alternative && alternative.n_bins > 8192)) {
    pairError = 'This assessment is limited to 8,192 fitted bins. Create matching fits over a smaller band; existing fit and posterior products keep their original data.';
  }
  const authorityKey = JSON.stringify([epoch.version, selectedNull, selectedAlternative, selectedPosterior]);
  const renderToken = {};
  const committedAuthority = useRef<{
    token: object;
    source: ReturnType<typeof captureAssessmentSource>;
  } | null>(null);
  const definitiveMissingSource = catalog.isSuccess && catalog.data?.success === true && (
    (selectedNull !== '' && !nullAvailable) || (selectedAlternative !== '' && !alternativeAvailable) ||
    (selectedPosterior !== '' && !posteriorAvailable) || pairError !== ''
  );
  useInsertionEffect(() => {
    selectAssessmentSource(authorityKey);
    if (definitiveMissingSource) invalidateAssessmentSource();
  }, [authorityKey, definitiveMissingSource]);
  useInsertionEffect(() => {
    // A restored project can invalidate request authority before React commits
    // its replacement controls. An old DOM callback must keep the authority
    // of its own committed render, rather than acquiring the latest revision.
    committedAuthority.current = { token: renderToken, source: captureAssessmentSource(authorityKey) };
  });
  const renderedAuthority = () => {
    const committed = committedAuthority.current;
    return committed?.token === renderToken && isAssessmentSourceCurrent(committed.source) ? committed.source : null;
  };
  const simulations = finiteNumber(simulationsText);
  const seed = finiteNumber(seedText);
  const maxIterations = finiteNumber(iterationsText);
  const starts = finiteNumber(startsText);
  const searchesCentroid = alternative?.parameters.some((parameter) => parameter.name === 'lorentzian_frequency' && !parameter.fixed) ?? false;
  const minimumStarts = searchesCentroid ? 2 : 1;
  const controlsValid = integerWithin(simulations, 32, 2048) && integerWithin(seed, 0, 4294967295) &&
    integerWithin(maxIterations, 20, 3000) && integerWithin(starts, minimumStarts, 5);
  const estimatedWork = controlsValid && nullFit ? (simulations + 1) * nullFit.n_bins * starts * maxIterations * 2 : null;
  const budgetValid = estimatedWork !== null && estimatedWork <= 500000000;
  const outputValid = /^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$/.test(outputName.trim());
  const canAssess = runner.backendAvailable && nullAvailable && alternativeAvailable && posteriorAvailable &&
    !pairError && controlsValid && budgetValid && outputValid && !runner.running;
  const currentInputs = {
    operation: 'psd_assessment', null_fit_name: nullFit?.name ?? '', expected_null_fit_id: nullFit?.result_id ?? '',
    alternative_fit_name: alternative?.name ?? '', expected_alternative_fit_id: alternative?.result_id ?? '',
    posterior_name: posterior?.name ?? '', expected_posterior_id: posterior?.result_id ?? '',
    output_name: outputName.trim(), simulations, seed, max_iterations: maxIterations, starts,
  };
  const chooseNull = (value: string) => {
    if (!mounted.current || !isBackendEpochCurrent(epoch) || !draft.isCurrent() || !renderedAuthority() || value === selectedNull) return;
    selectAssessmentSource(JSON.stringify([epoch.version, value, selectedAlternative, '']));
    draft.update('nullFit', value);
    draft.update('posterior', '');
  };
  const chooseAlternative = (value: string) => {
    if (!mounted.current || !isBackendEpochCurrent(epoch) || !draft.isCurrent() || !renderedAuthority() || value === selectedAlternative) return;
    selectAssessmentSource(JSON.stringify([epoch.version, selectedNull, value, selectedPosterior]));
    draft.update('alternativeFit', value);
  };
  const choosePosterior = (value: string) => {
    if (!mounted.current || !isBackendEpochCurrent(epoch) || !draft.isCurrent() || !renderedAuthority() || value === selectedPosterior) return;
    selectAssessmentSource(JSON.stringify([epoch.version, selectedNull, selectedAlternative, value]));
    draft.update('posterior', value);
  };
  const assess = () => {
    if (!mounted.current || !isBackendEpochCurrent(epoch) || !draft.isCurrent() || !canAssess || !nullFit?.parent || !alternative || !posterior ||
      simulations === null || seed === null || maxIterations === null || starts === null) return;
    const sourceParent = nullFit.parent;
    const submitted: Omit<PSDAssessmentRequest, 'background'> = {
      null_fit_name: nullFit.name, expected_null_fit_id: nullFit.result_id,
      alternative_fit_name: alternative.name, expected_alternative_fit_id: alternative.result_id,
      posterior_name: posterior.name, expected_posterior_id: posterior.result_id, output_name: outputName.trim(),
      simulations, seed, max_iterations: maxIterations, starts,
    };
    const sourceAuthority = renderedAuthority();
    if (!sourceAuthority) return;
    const run = beginAssessmentJob();
    void runner.run(async () => {
      const response = await runBackgroundAnalysis<PSDAssessmentView>(
        () => assessmentApi.startAssessment(submitted), { onJob: (next) => updateAssessmentJob(run, next) },
      );
      if (!isBackendEpochCurrent(run.epoch) || !isAssessmentSourceCurrent(sourceAuthority)) {
        const message = 'The selected fits or posterior changed during assessment. The response was not attached to the current selection.';
        return { success: false, data: null, message, error: message };
      }
      if (response.success && response.data && (
        !sameIdentity(response.data.null_fit, nullFit) || !sameIdentity(response.data.alternative_fit, alternative) ||
        !sameIdentity(response.data.null_posterior, posterior) || !sameIdentity(response.data.source_spectrum, sourceParent)
      )) {
        const message = 'The returned assessment belongs to different scientific inputs. The previous result was kept.';
        return { success: false, data: null, message, error: message };
      }
      return response;
    }, { operation: 'psd_assessment', ...submitted });
  };
  const cancel = () => { if (mounted.current && isBackendEpochCurrent(epoch) && job) void jobApi.cancelJob(job.id); };
  const jobActive = runner.running && job && ['pending', 'running'].includes(job.status);

  return <PageTemplate title="Model Comparison" description="Compare PSD models and assess QPO candidates with declared posterior-predictive simulations" category="Modeling" status="ready">
    <FitComparison />
    <Grid container spacing={3}>
      <Grid size={{ xs: 12, lg: 4 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
        <Typography variant="h6">Assessment inputs</Typography>
        <FormControl size="small" fullWidth><InputLabel id="assessment-null-fit-label">Null continuum fit</InputLabel>
          <Select labelId="assessment-null-fit-label" label="Null continuum fit" value={selectedNull} disabled={!runner.backendAvailable || catalog.isPending} onChange={(event) => chooseNull(event.target.value)}>
            <MenuItem value="">Select a null fit</MenuItem>
            {selectedNull && !nullFit ? <MenuItem value={selectedNull} disabled>Saved null fit unavailable in the current backend</MenuItem> : null}
            {nullFits.map((fit) => <MenuItem key={fitValue(fit)} value={fitValue(fit)} disabled={!fit.eligible || !fit.result_id}>{fit.name}{!fit.eligible ? ` — ${fit.reason ?? 'unsupported fit'}` : ''}</MenuItem>)}
          </Select>
        </FormControl>
        <FormControl size="small" fullWidth><InputLabel id="assessment-alternative-label">Continuum plus Lorentzian fit</InputLabel>
          <Select labelId="assessment-alternative-label" label="Continuum plus Lorentzian fit" value={selectedAlternative} disabled={!runner.backendAvailable || catalog.isPending} onChange={(event) => chooseAlternative(event.target.value)}>
            <MenuItem value="">Select an alternative fit</MenuItem>
            {selectedAlternative && !alternative ? <MenuItem value={selectedAlternative} disabled>Saved alternative fit unavailable in the current backend</MenuItem> : null}
            {alternatives.map((fit) => <MenuItem key={fitValue(fit)} value={fitValue(fit)} disabled={!fit.eligible || !fit.result_id}>{fit.name}{!fit.eligible ? ` — ${fit.reason ?? 'unsupported fit'}` : ''}</MenuItem>)}
          </Select>
        </FormControl>
        <FormControl size="small" fullWidth><InputLabel id="assessment-posterior-label">Null posterior</InputLabel>
          <Select labelId="assessment-posterior-label" label="Null posterior" value={selectedPosterior} disabled={!runner.backendAvailable || catalog.isPending || !nullAvailable} onChange={(event) => choosePosterior(event.target.value)}>
            <MenuItem value="">Select the null posterior</MenuItem>
            {selectedPosterior && !posterior ? <MenuItem value={selectedPosterior} disabled>Saved posterior unavailable in the current backend</MenuItem> : null}
            {posteriors.map((item) => {
              const matching = sameIdentity(item.parent_fit, nullFit);
              return <MenuItem key={posteriorValue(item)} value={posteriorValue(item)} disabled={!item.eligible || !matching || !item.result_id}>
                {item.name}{!item.eligible ? ` — ${item.reason ?? 'unverified posterior'}` : !matching ? ' — belongs to another null fit' : ''}
              </MenuItem>;
            })}
          </Select>
        </FormControl>
        <Button size="small" disabled={!runner.backendAvailable || catalog.isFetching} onClick={() => void catalog.refetch()}>Refresh inputs</Button>
        {catalog.error || (catalog.data && !catalog.data.success) ? <Alert severity="error">{catalog.error instanceof Error ? catalog.error.message : catalog.data?.message || 'Assessment inputs could not be loaded.'}</Alert> : null}
        {!runner.backendAvailable ? <Alert severity="info">Wait for the backend before starting an assessment. Recorded results remain visible.</Alert> : null}
        {!catalog.isPending && runner.backendAvailable && (!nullFits.length || !alternatives.length || !posteriors.length) ? <Alert severity="info">Store a continuum fit, a continuum-plus-Lorentzian fit over the same spectrum and bins, and a verified adequate posterior of the continuum fit.</Alert> : null}
        {pairError ? <Alert severity="warning">{pairError}</Alert> : null}
        {draft.malformed ? <Alert severity="warning">The saved assessment draft contains missing or invalid field values. Repair the blank inputs before starting a new assessment; the saved values remain preserved until you edit them.</Alert> : null}
        {[nullFit, alternative, posterior].filter((item) => item && !item.eligible && item.reason).map((item) => <Alert key={item!.result_id} severity="warning">{item!.name}: {item!.reason}</Alert>)}
        {nullFit ? <Typography variant="body2">{nullFit.n_bins.toLocaleString()} fitted bins · {nullFit.norm} normalization · averaging {nullFit.m ?? 'unavailable'}</Typography> : null}
        {[...new Set([...(nullFit?.warnings ?? []), ...(alternative?.warnings ?? []), ...(posterior?.warnings ?? [])])].map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
        <Alert severity="info">The null posterior represents continuum uncertainty. Every simulated spectrum repeats the declared fitting and candidate search; results remain conditional on these models and priors.</Alert>
        <TextField label="Store assessment as" size="small" value={outputName} error={!outputValid} onChange={(event) => draft.update('outputName', event.target.value)} helperText="Choose a new name; stored products are never overwritten." />
        <TextField label="Simulations" size="small" value={simulationsText} onChange={(event) => draft.update('simulations', event.target.value)} helperText="32–2,048; both models are refitted in every trial" />
        <Stack direction="row" spacing={1}>
          <TextField label="Maximum iterations" size="small" value={iterationsText} onChange={(event) => draft.update('maxIterations', event.target.value)} helperText="20–3,000 per fit" />
          <TextField label="Deterministic starts" size="small" value={startsText} onChange={(event) => draft.update('starts', event.target.value)} helperText={searchesCentroid ? '2–5 when centroid is searched' : '1–5 with a fixed centroid'} />
        </Stack>
        <TextField label="Random seed" size="small" value={seedText} onChange={(event) => draft.update('seed', event.target.value)} helperText="Integer from 0 to 4,294,967,295" />
        {!controlsValid ? <Alert severity="warning">Enter valid integer simulation settings within the shown limits.</Alert> : null}
        {controlsValid && nullFit && !budgetValid ? <Alert severity="warning">This run exceeds the assessment work limit of 500,000,000 fit-bin iteration units. Reduce simulations, starts or maximum iterations, or create matching fits over fewer bins. The assessment never changes your fitted bins automatically.</Alert> : null}
        <Typography variant="body2">Tail precision is limited by the simulation count. Zero exceedances still require an upper bound; a small trial set cannot establish extreme significance.</Typography>
        <Button variant="contained" disabled={!canAssess} onClick={assess} startIcon={runner.running ? <CircularProgress size={16} /> : undefined}>Assess QPO candidate</Button>
      </Stack></CardContent></Card></Grid>
      <Grid size={{ xs: 12, lg: 8 }}><Stack spacing={2}>
        {runner.error ? <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert> : null}
        {jobActive ? <Card variant="outlined"><CardContent><Stack spacing={1}>
          <Typography>{job.progress_message || 'Simulating and refitting the declared models'}</Typography>
          <LinearProgress variant="determinate" value={Math.max(0, Math.min(100, job.progress * 100))} />
          <Button color="warning" onClick={cancel}>Cancel assessment</Button>
        </Stack></CardContent></Card> : runner.running ? <Alert severity="info">Submitting the assessment to a scientific worker…</Alert> : null}
        {runner.result ? <PSDAssessmentResults result={runner.result} inputs={runner.resultInputs} currentInputs={currentInputs}
          identity={runner.resultIdentity} status={runner.resultStatus} warnings={runner.warnings}
          latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} /> : <Alert severity="info">Choose matching fits and a verified null posterior, then assess the candidate. Recorded results will appear here.</Alert>}
      </Stack></Grid>
    </Grid>
  </PageTemplate>;
}
