import CurveLikelihood from './CurveLikelihood';
import { useCallback, useEffect, useInsertionEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Alert, Box, Button, Card, CardContent, Checkbox, Chip, CircularProgress,
  FormControl, FormControlLabel, Grid, InputLabel, LinearProgress, MenuItem,
  Select, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography,
} from '@mui/material';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { useWorkspaceState } from '@/api/workspaceSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import {
  modelingApi, type FitParameterInput, type PSDFitRequest, type PSDFitResult,
  type PSDModelPreset, type PSDSource,
} from '@/api/modelingApi';
import {
  beginModelingJob, captureModelingSource, invalidateModelingSource, isModelingSourceCurrent, modelingJob,
  PSD_FIT_ANALYSIS_LABEL, PSD_FIT_WORKSPACE_KEY, selectModelingSource,
  subscribeModelingJob, updateModelingJob,
} from '@/api/modelingSession';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useAnalysisRunner, type AnalysisResultIdentity as ResultIdentity, type AnalysisResultStatus } from '@/hooks/useAnalysisRunner';

import {
  builderParameters, componentDefinition, continua, counts, peakPrefix, requiresPositive,
  type Continuum, type Count, type ParameterDefinition,
} from './psdComponents';

interface ParameterDraft { value: string; lower: string; upper: string; fixed: boolean }
type ParameterDrafts = Record<string, ParameterDraft>;
const PARAMETERS: ParameterDefinition[] = [
  { name: 'noise', label: 'Noise level', value: '2', lower: '1e-12', upper: '1e12' },
  { name: 'continuum_amplitude', label: 'Continuum amplitude', value: '1', lower: '0', upper: '1e12' },
  { name: 'continuum_index', label: 'Continuum index', value: '1', lower: '-5', upper: '10' },
  { name: 'lorentzian_amplitude', label: 'Lorentzian peak height', value: '10', lower: '0', upper: '1e12' },
  { name: 'lorentzian_frequency', label: 'Lorentzian centroid (Hz)', value: '1', lower: '0', upper: '1e6' },
  { name: 'lorentzian_fwhm', label: 'Lorentzian FWHM (Hz)', value: '0.1', lower: '1e-9', upper: '1e6' },
];
const MODELS: Array<{ value: PSDModelPreset; label: string; names: string[] }> = [
  { value: 'constant', label: 'Constant noise', names: ['noise'] },
  { value: 'power_law_constant', label: 'Power law + constant', names: ['noise', 'continuum_amplitude', 'continuum_index'] },
  { value: 'power_law_lorentzian_constant', label: 'Power law + Lorentzian + constant', names: PARAMETERS.map((parameter) => parameter.name) },
];
const BUILDER = builderParameters(PARAMETERS);
const COMBINATIONS = continua.flatMap(({ code }) => counts.map((count) => componentDefinition(code, count)!));
const defaultParameters = (definitions = PARAMETERS): ParameterDrafts => Object.fromEntries(definitions.map(({ name, value, lower, upper }) =>
  [name, { value, lower, upper, fixed: false }]));
const key = (field: string) => `${PSD_FIT_WORKSPACE_KEY}:${field}`;
const sourceValue = (source: PSDSource) => JSON.stringify([source.name, source.result_id, source.backend_session_id]);
const number = (value: string): number | null => value.trim() !== '' && Number.isFinite(Number(value)) ? Number(value) : null;
const format = (value: number | null | undefined) => typeof value === 'number' && Number.isFinite(value) ? value.toPrecision(6) : 'Unavailable';
function parameterDraft(value: unknown): ParameterDraft {
  const record = value !== null && typeof value === 'object' ? value as Record<string, unknown> : {};
  return {
    value: typeof record.value === 'string' ? record.value : '',
    lower: typeof record.lower === 'string' ? record.lower : '',
    upper: typeof record.upper === 'string' ? record.upper : '',
    fixed: record.fixed === true,
  };
}

export interface PSDModelingWorkbenchProps { title?: string; description?: string }

interface FitResultsProps {
  result: PSDFitResult;
  inputs: Readonly<Record<string, unknown>> | null;
  currentInputs: Record<string, unknown>;
  identity: ResultIdentity | null;
  status: AnalysisResultStatus;
  warnings: string[];
  latestRequestCancelled: boolean;
}

/** Share the complete fit presentation with history without mounting the fitting controls. */
export function PSDFitResults({
  result, inputs, currentInputs, identity, status, warnings: recordedWarnings, latestRequestCancelled,
}: FitResultsProps) {
  const modelTraces = useMemo<Data[]>(() => result ? [
    { x: result.freq, y: result.power, type: 'scattergl', mode: 'lines', name: 'Observed powers', line: { width: 1, color: '#94a3b8' } },
    { x: result.freq, y: result.model_power, type: 'scattergl', mode: 'lines', name: 'Fitted total', line: { width: 2.5 } },
    ...Object.entries(result.components).map(([name, values]) => ({ x: result.freq, y: values, type: 'scattergl', mode: 'lines', name: `${name} component`, line: { dash: 'dash', width: 1.5 } } as Data)),
  ] : [], [result]);
  const ratioTraces = useMemo<Data[]>(() => result ? [
    { x: result.freq, y: result.ratio, type: 'scattergl', mode: 'markers', name: 'Observed / model', marker: { size: 3 } },
    { x: [result.freq[0], result.freq[result.freq.length - 1]], y: [1, 1], type: 'scatter', mode: 'lines', name: 'Unity', line: { dash: 'dash' } },
  ] : [], [result]);
  const warnings = [...new Set([...(result?.warnings ?? []), ...recordedWarnings])];
  return <Card variant="outlined" component="section" role="region" aria-label="PSD fit result"><CardContent><Stack spacing={2}>
    <Typography variant="h6">Recorded fit: {result.name}</Typography>
    <AnalysisResultIdentity exportType="analysis_result" inputs={inputs} identity={identity} status={status}
      currentInputs={currentInputs} result={result} latestRequestCancelled={latestRequestCancelled} />
    {status === 'stale' ? <Alert severity="info">Read-only fit snapshot. Recorded values are preserved; a new fit creates a new result.</Alert> : null}
    <Typography>Parent spectrum: {result.parent.name}</Typography>
    {result.grouping && <Typography>Grouped Gamma likelihood · {result.grouping.bin_counts.reduce((sum, n) => sum + n, 0)} original frequency bins · {result.grouping.fourier_resolution} Hz original spacing · {result.m} temporal averages</Typography>}
    <Typography sx={{ overflowWrap: 'anywhere' }}>Parent spectrum ID: {result.parent.result_id}</Typography>
    <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}>
      <Chip label={[...MODELS, ...COMBINATIONS].find((item) => item.value === result.model)?.label ?? result.model} />
      <Chip color={result.convergence.success ? 'success' : 'warning'} label={result.convergence.success ? 'Optimizer converged' : 'Optimizer did not converge'} />
      <Chip label={`${result.statistics.n_bins} fitted bins`} />
    </Stack>
    <Typography variant="body2">{result.convergence.message} · {result.convergence.starts_converged}/{result.convergence.starts_attempted} starts converged · {result.convergence.iterations} iterations</Typography>
    {warnings.map((warning) => <Alert key={warning} severity="warning">{warning}</Alert>)}
    <Box role="img" aria-label="PSD fit model and components"><PlotlyChart workspaceKey={`${PSD_FIT_WORKSPACE_KEY}:modelPlot`} data={modelTraces} height={400}
      layout={{ showlegend: true, xaxis: { title: { text: 'Frequency (Hz)' }, type: 'log' }, yaxis: { title: { text: `Power (${result.norm ?? 'source normalization'})` }, type: 'log' } }} /></Box>
    <Box role="img" aria-label="Observed to fitted model ratio"><PlotlyChart workspaceKey={`${PSD_FIT_WORKSPACE_KEY}:ratioPlot`} data={ratioTraces} height={230}
      layout={{ showlegend: false, xaxis: { title: { text: 'Frequency (Hz)' }, type: 'log' }, yaxis: { title: { text: 'Observed / model' } } }} /></Box>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Fitted parameters"><TableHead><TableRow>
      <TableCell>Parameter</TableCell><TableCell>Value</TableCell><TableCell>Local standard error</TableCell><TableCell>State</TableCell><TableCell>Bounds</TableCell>
    </TableRow></TableHead><TableBody>{result.parameters.map((parameter) => <TableRow key={parameter.name}>
      <TableCell>{[...PARAMETERS, ...BUILDER].find((item) => item.name === parameter.name)?.label ?? parameter.name}</TableCell>
      <TableCell>{format(parameter.value)}</TableCell><TableCell>{parameter.fixed ? 'Fixed' : format(parameter.standard_error)}</TableCell>
      <TableCell>{parameter.fixed ? 'Fixed' : parameter.at_bound ? 'At bound' : 'Free'}</TableCell>
      <TableCell>{format(parameter.lower)} … {format(parameter.upper)}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
    <Alert severity={result.uncertainty.status === 'unavailable' ? 'warning' : 'info'}>
      {result.uncertainty.status === 'available' ? 'Local Hessian errors describe curvature near an interior optimum; they are not simulation-calibrated confidence intervals.'
        : result.uncertainty.status === 'fixed' ? 'All parameters were fixed; no parameter uncertainty was estimated.' : 'Local parameter uncertainties are unavailable.'}
      {result.uncertainty.limitations.map((limitation) => <Typography key={limitation} variant="body2">{limitation}</Typography>)}
    </Alert>
    <Typography variant="body2">Normalized log likelihood: {format(result.statistics.log_likelihood)} · −2 log likelihood: {format(result.statistics.deviance)} · Saturated Gamma deviance: {format(result.statistics.saturated_deviance)}</Typography>
    <Typography variant="body2">AIC: {format(result.statistics.aic)} · BIC: {format(result.statistics.bic)}. Compare these only for the same parent, fitted frequency bins and normalization. A continuous-density −2 log likelihood can be negative. No detection probability is inferred from these statistics.</Typography>
    <Typography variant="body2">Export this stored fit through Utilities → I/O Functionality → Export / conversion. Project snapshots preserve its curves, settings, warnings and parent identity.</Typography>
  </Stack></CardContent></Card>;
}

/** One fitting workspace shared by the builder and maximum-likelihood routes. */
export default function PSDModelingWorkbench({
  title = 'Maximum Likelihood Fitting',
  description = 'Fit a stored power spectrum with an explicit exponential/Gamma likelihood',
}: PSDModelingWorkbenchProps) {
  const [selected, setSelected] = useWorkspaceState(key('selected'), '');
  const [acceptedGroup, setAcceptedGroup] = useWorkspaceState(key('groupedLikelihood'), '');
  const [model, setModel] = useWorkspaceState<PSDModelPreset | 'builder'>(key('model'), 'constant');
  const building = model === 'builder';
  const [continuum, setContinuum] = useWorkspaceState<Continuum>(key('continuum'), 'power');
  const [peakCount, setPeakCount] = useWorkspaceState<Count>(key('peakCount'), 2);
  const shape = continua.find((item) => item.code === continuum);
  const definitions = building ? BUILDER : PARAMETERS;
  const [minimum, setMinimum] = useWorkspaceState(key('minFreq'), '');
  const [maximum, setMaximum] = useWorkspaceState(key('maxFreq'), '');
  const [outputName, setOutputName] = useWorkspaceState(key('outputName'), 'psd_fit');
  const [drafts, setDrafts] = useWorkspaceState<ParameterDrafts>(key(building ? 'builderParameters' : 'parameters'), () => defaultParameters(definitions));
  const [iterations, setIterations] = useWorkspaceState(key('maxIterations'), '1000');
  const [starts, setStarts] = useWorkspaceState(key('starts'), '3');
  const runner = useAnalysisRunner<PSDFitResult>(PSD_FIT_ANALYSIS_LABEL);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const job = useSyncExternalStore(subscribeModelingJob, modelingJob, () => null);
  const epoch = captureBackendEpoch();
  const catalog = useQuery({
    queryKey: ['modeling-spectra', epoch.version],
    queryFn: modelingApi.listSpectra,
    enabled: runner.backendAvailable,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const sources = catalog.data?.success ? catalog.data.data ?? [] : [];
  const source = sources.find((candidate) => sourceValue(candidate) === selected);
  const sourceAvailable = runner.backendAvailable && Boolean((source?.eligible || source?.grouped_parent_id) && source.result_id);
  const groupKey = source?.grouped_parent_id ? JSON.stringify([selected, source.grouped_parent_id]) : '';
  const grouped = groupKey !== '' && groupKey === acceptedGroup;
  const grouping = grouped ? { grouped_parent_id: source?.grouped_parent_id } : {};
  const authorityKey = JSON.stringify([epoch.version, selected]);
  const definitiveMissingSource = catalog.isSuccess && catalog.data?.success === true && selected !== '' && !sourceAvailable;
  // This runs at commit, before a promise callback can observe a replacement
  // source. Selection handlers also advance it synchronously for ABA changes.
  useInsertionEffect(() => {
    selectModelingSource(authorityKey);
    // Refetching an evicted catalog is not evidence that a saved selection
    // changed. Only a completed catalog can invalidate that parent's lease.
    if (definitiveMissingSource) invalidateModelingSource();
  }, [authorityKey, definitiveMissingSource]);
  const storedPreset = building ? componentDefinition(continuum, peakCount) : MODELS.find((candidate) => candidate.value === model);
  const preset = storedPreset ?? MODELS[0];
  const activeParameters = definitions.filter((parameter) => preset.names.includes(parameter.name));
  const parameterInputs: Record<string, FitParameterInput> = {};
  let parameterError = '';
  for (const parameter of activeParameters) {
    const stored = drafts[parameter.name];
    const draft = parameterDraft(stored);
    const value = number(draft.value);
    const lower = number(draft.lower);
    const upper = number(draft.upper);
    const fixed = draft.fixed === true;
    if (!stored || typeof stored !== 'object' || typeof stored.fixed !== 'boolean' ||
      value === null || lower === null || upper === null || value < lower || value > upper ||
      lower > upper || (!fixed && lower === upper) ||
      (requiresPositive(parameter.name) && lower <= 0) ||
      (parameter.name !== 'continuum_index' && lower < 0)) {
      parameterError ||= `${parameter.label}: enter finite starting values and bounds, with the start inside the bounds.`;
    } else parameterInputs[parameter.name] = { value, lower, upper, fixed };
  }
  const minFrequency = number(minimum);
  const maxFrequency = number(maximum);
  const maxIterations = number(iterations);
  const numberOfStarts = number(starts);
  const bandValid = minFrequency !== null && maxFrequency !== null && minFrequency > 0 && minFrequency < maxFrequency;
  const optimizerValid = maxIterations !== null && Number.isInteger(maxIterations) && maxIterations >= 20 && maxIterations <= 3000 &&
    numberOfStarts !== null && Number.isInteger(numberOfStarts) && numberOfStarts >= 1 && numberOfStarts <= 5;
  const canFit = sourceAvailable && (!groupKey || grouped) && Boolean(storedPreset) && bandValid && optimizerValid && !parameterError && outputName.trim() !== '' && !runner.running;
  const currentInputs = {
    operation: 'psd_fit', ...grouping, name: source?.name ?? '', expected_result_id: source?.result_id ?? '',
    output_name: outputName.trim(), model: preset.value, parameters: parameterInputs,
    min_freq: minFrequency, max_freq: maxFrequency, max_iterations: maxIterations, starts: numberOfStarts,
  };

  const chooseSource = (value: string) => {
    const next = sources.find((candidate) => sourceValue(candidate) === value);
    selectModelingSource(JSON.stringify([epoch.version, value]));
    if (value !== selected) setAcceptedGroup('');
    setSelected(value);
    if (next?.frequency_range) {
      setMinimum(String(next.frequency_range[0]));
      setMaximum(String(next.frequency_range[1]));
    }
  };
  const useSourceDefaults = () => {
    const next = defaultParameters(definitions);
    if (source?.norm && source.norm !== 'leahy') next.noise.value = '1';
    if (source?.frequency_range) {
      const [low, high] = source.frequency_range;
      next.lorentzian_frequency = { value: String((low + high) / 2), lower: String(low), upper: String(high), fixed: false };
      next.lorentzian_fwhm.value = String((high - low) / 10);
      if (building && storedPreset) {
        next.bend_frequency.value = String(Math.sqrt(low * high));
        next.cutoff_frequency.value = String(high);
        for (let i = 1; i <= peakCount; i++) {
          const prefix = peakPrefix(i);
          next[prefix + '_frequency'] = { ...next.lorentzian_frequency, value: String(low + (high - low) * i / (peakCount + 1)) };
          next[prefix + '_fwhm'].value = String((high - low) / (5 * (peakCount + 1)));
        }
      }
      setMinimum(String(low)); setMaximum(String(high));
    }
    setDrafts(next);
  };
  const changeParameter = (name: string, field: keyof ParameterDraft, value: string | boolean) => {
    setDrafts((previous) => ({ ...previous, [name]: { ...defaultParameters(definitions)[name], ...previous[name], [field]: value } }));
  };
  const fit = () => {
    if (!mounted.current || !canFit || !source?.result_id || minFrequency === null || maxFrequency === null || maxIterations === null || numberOfStarts === null) return;
    const submitted: Omit<PSDFitRequest, 'background'> = {
      ...grouping, name: source.name, expected_result_id: source.result_id, output_name: outputName.trim(), model: preset.value,
      parameters: parameterInputs, min_freq: minFrequency, max_freq: maxFrequency,
      max_iterations: maxIterations, starts: numberOfStarts,
    };
    const sourceAuthority = captureModelingSource(authorityKey);
    if (!isModelingSourceCurrent(sourceAuthority)) return;
    const run = beginModelingJob();
    void runner.run(async () => {
      const response = await runBackgroundAnalysis<PSDFitResult>(
        () => modelingApi.startFit(submitted),
        { onJob: (next) => updateModelingJob(run, next) },
      );
      if (!isBackendEpochCurrent(run.epoch) || !isModelingSourceCurrent(sourceAuthority)) {
        return { success: false, data: null, message: 'The source spectrum changed while fitting. The response was not attached to the current selection.', error: 'The source spectrum changed while fitting. The response was not attached to the current selection.' };
      }
      if (response.success && response.data && (response.data.parent.name !== submitted.name || response.data.parent.result_id !== submitted.expected_result_id ||
        (source.backend_session_id !== null && response.data.parent.backend_session_id !== source.backend_session_id) ||
        (submitted.grouped_parent_id && response.data.settings.requested.grouped_parent_id !== submitted.grouped_parent_id))) {
        return { success: false, data: null, message: 'The returned fit belongs to a different spectrum. The displayed fit was kept.', error: 'The returned fit belongs to a different spectrum. The displayed fit was kept.' };
      }
      if (response.success && response.data && !response.data.convergence.success) {
        const message = `The optimizer did not converge: ${response.data.convergence.message}`;
        return { success: false, data: null, message, error: message, warnings: [...new Set([...(response.warnings ?? []), ...(response.data.warnings ?? [])])] };
      }
      return response;
    }, { operation: 'psd_fit', ...submitted });
  };
  const result = runner.result;
  const cancel = useCallback(() => { if (job) void jobApi.cancelJob(job.id); }, [job]);
  const jobActive = runner.running && job && ['pending', 'running'].includes(job.status);

  return <PageTemplate title={title} description={description} category="Modeling" status="ready">
    <CurveLikelihood />
    <Grid container spacing={3}>
      <Grid size={{ xs: 12, lg: 4 }}>
        <Card variant="outlined"><CardContent><Stack spacing={2}>
          <Typography variant="h6">PSD fitting inputs</Typography>
          <FormControl size="small" fullWidth>
            <InputLabel id="psd-fit-source-label">Stored power spectrum</InputLabel>
            <Select labelId="psd-fit-source-label" label="Stored power spectrum" value={selected} onChange={(event) => chooseSource(event.target.value)} disabled={!runner.backendAvailable || catalog.isPending}>
              <MenuItem value="">Select a spectrum</MenuItem>
              {selected && !source ? <MenuItem value={selected} disabled>Saved source unavailable in the current backend</MenuItem> : null}
              {sources.map((item) => <MenuItem key={sourceValue(item)} value={sourceValue(item)} disabled={(!item.eligible && !item.grouped_parent_id) || !item.result_id}>
                {item.name} ({item.kind}, {item.norm ?? 'unknown normalization'}){!item.eligible ? ` — ${item.reason ?? 'unsupported input'}` : ''}
              </MenuItem>)}
            </Select>
          </FormControl>
          <Button size="small" disabled={!runner.backendAvailable || catalog.isFetching} onClick={() => void catalog.refetch()}>Refresh spectra</Button>
          {catalog.error || (catalog.data && !catalog.data.success) ? <Alert severity="error">{catalog.error instanceof Error ? catalog.error.message : catalog.data?.message || 'The spectrum catalog could not be loaded.'}</Alert> : null}
          {!runner.backendAvailable ? <Alert severity="info">Wait for the backend before selecting an input or fitting. Recorded fits remain visible.</Alert> : null}
          {sources.length === 0 && !catalog.isPending && runner.backendAvailable ? <Alert severity="info">Store an original single or averaged power spectrum in QuickLook before fitting.</Alert> : null}
          {source?.grouped_parent_id ? <>
            <Alert severity="warning">Each group contains {source.group_range?.join('–')} original Fourier bins. The Gamma model assumes a common mean within each group. Narrow features and curved continua can violate this assumption. Posterior sampling supports the same grouped likelihood; calibrated QPO assessment requires original bins.</Alert>
            <FormControlLabel control={<Checkbox checked={grouped} onChange={(event) => setAcceptedGroup(event.target.checked ? groupKey : '')} />} label="Use grouped Gamma likelihood" />
            <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>{source.averages} temporal averages · Original spectrum ID {source.grouped_parent_id}</Typography>
          </> : null}
          {source && !source.grouped_parent_id ? <Typography variant="body2">{source.n_bins.toLocaleString()} bins; {source.averages ?? 'unknown'} averaged powers per bin. Parent ID: {source.result_id ?? 'unavailable'}</Typography> : null}
          {source?.warnings.map((warning) => <Alert key={warning} severity="warning">Source spectrum: {warning}</Alert>)}
          {sources.filter((item) => !item.eligible && !item.grouped_parent_id).map((item) => <Alert key={sourceValue(item)} severity="info">{item.name}: {item.reason ?? 'This input is not supported for PSD fitting.'}</Alert>)}
          <FormControl size="small" fullWidth><InputLabel id="psd-model-label">Model preset</InputLabel>
            <Select labelId="psd-model-label" label="Model preset" value={building ? 'builder' : storedPreset?.value ?? ''} onChange={(event) => setModel(event.target.value as PSDModelPreset | 'builder')}>
              {!storedPreset ? <MenuItem value="" disabled>Choose a supported model</MenuItem> : null}
              <MenuItem value="builder">Component builder</MenuItem>
              {MODELS.map((item) => <MenuItem key={item.value} value={item.value}>{item.label}</MenuItem>)}
            </Select>
          </FormControl>
          {building ? <>
            <FormControl size="small" fullWidth>
              <InputLabel id="psd-shape-label">Continuum</InputLabel>
              <Select labelId="psd-shape-label" label="Continuum" value={shape?.code ?? ''} onChange={(event) => setContinuum(event.target.value as Continuum)}>
                {continua.map(({ code, label }) => <MenuItem key={code} value={code}>{label}</MenuItem>)}
              </Select>
            </FormControl>
            <FormControl size="small" fullWidth>
              <InputLabel id="psd-peaks-label">Lorentzian peaks</InputLabel>
              <Select labelId="psd-peaks-label" label="Lorentzian peaks" value={counts.includes(peakCount) ? peakCount : ''} onChange={(event) => setPeakCount(Number(event.target.value) as Count)}>
                {counts.map((count) => <MenuItem key={count} value={count}>{count}</MenuItem>)}
              </Select>
            </FormControl>
            <Typography variant="body2">{shape?.formula} All models include constant noise. Frequencies are in Hz.</Typography>
            {peakCount > 1 ? <Alert severity="info">Peaks can exchange labels. Set distinct centroid bounds when tracking specific features.</Alert> : null}
          </> : null}
          {!storedPreset ? <Alert severity="warning">The saved model preset is unsupported. Choose a supported model before fitting.</Alert> : null}
          <Stack direction="row" spacing={1}>
            <TextField label="Minimum frequency (Hz)" value={minimum} onChange={(event) => setMinimum(event.target.value)} size="small" error={minimum !== '' && !bandValid} />
            <TextField label="Maximum frequency (Hz)" value={maximum} onChange={(event) => setMaximum(event.target.value)} size="small" error={maximum !== '' && !bandValid} />
          </Stack>
          <TextField label="Store fit as" value={outputName} onChange={(event) => setOutputName(event.target.value)} size="small" helperText="Choose a new name. Existing fits are never overwritten." />
          <Button size="small" onClick={useSourceDefaults} disabled={!sourceAvailable}>Use source defaults</Button>
          <Typography variant="body2" color="text.secondary">{building && continuum === 'cutoff' ? 'The continuum amplitude precedes the cutoff.' : 'Power-law amplitude is defined at a fixed 1 Hz reference.'} Lorentzian amplitude is peak height; width is FWHM. A fitted component does not establish QPO significance.</Typography>
          {activeParameters.map((parameter) => {
            const draft = parameterDraft(drafts[parameter.name]);
            return <Box key={parameter.name} sx={{ p: 1.5, border: 1, borderColor: 'divider', borderRadius: 1 }}>
              <Typography variant="subtitle2" sx={{ mb: 1 }}>{parameter.label}</Typography>
              <Stack direction="row" spacing={1}>
                {(['value', 'lower', 'upper'] as const).map((field) => <TextField key={field}
                  size="small" label={field === 'value' ? 'Start' : field === 'lower' ? 'Lower' : 'Upper'}
                  value={typeof draft[field] === 'string' ? draft[field] : ''}
                  slotProps={{ htmlInput: { 'aria-label': `${parameter.label} ${field === 'value' ? 'starting value' : `${field} bound`}` } }}
                  onChange={(event) => changeParameter(parameter.name, field, event.target.value)} />)}
              </Stack>
              <FormControlLabel control={<Checkbox checked={draft.fixed === true} onChange={(event) => changeParameter(parameter.name, 'fixed', event.target.checked)} />} label={`Fix ${parameter.label}`} />
            </Box>;
          })}
          <Stack direction="row" spacing={1}>
            <TextField label="Optimizer starts" size="small" value={starts} onChange={(event) => setStarts(event.target.value)} helperText="1–5 deterministic starts" />
            <TextField label="Maximum iterations" size="small" value={iterations} onChange={(event) => setIterations(event.target.value)} helperText="20–3000 per start" />
          </Stack>
          {parameterError ? <Alert severity="warning">{parameterError}</Alert> : null}
          {!optimizerValid ? <Alert severity="warning">Enter an integer number of starts (1–5) and iterations (20–3000).</Alert> : null}
          <Button variant="contained" disabled={!canFit} onClick={fit} startIcon={runner.running ? <CircularProgress size={16} /> : undefined}>Fit PSD</Button>
          <Typography variant="caption">Fits run in a cancellable scientific worker and are limited to 100,000 selected frequency bins.</Typography>
        </Stack></CardContent></Card>
      </Grid>
      <Grid size={{ xs: 12, lg: 8 }}><Stack spacing={2}>
        {runner.error ? <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert> : null}
        {jobActive ? <Card variant="outlined"><CardContent><Stack spacing={1}>
          <Typography>{job.progress_message || 'Fitting the submitted spectrum'}</Typography>
          <LinearProgress variant="determinate" value={Math.max(0, Math.min(100, job.progress * 100))} />
          <Button color="warning" onClick={cancel}>Cancel fit</Button>
        </Stack></CardContent></Card> : runner.running ? <Alert severity="info">Submitting the fit to a scientific worker…</Alert> : null}
        {result ? <PSDFitResults result={result} inputs={runner.resultInputs}
          currentInputs={currentInputs} identity={runner.resultIdentity} status={runner.resultStatus}
          warnings={runner.warnings} latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} /> : <Alert severity="info">Choose a stored original PSD, review its model parameters, and run a fit. Recorded results will appear here.</Alert>}
      </Stack></Grid>
    </Grid>
  </PageTemplate>;
}
