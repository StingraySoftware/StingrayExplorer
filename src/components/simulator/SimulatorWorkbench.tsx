import { useSyncExternalStore } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Button, Card, CardContent,
  Checkbox, CircularProgress, FormControl, FormControlLabel, Grid, InputLabel,
  LinearProgress, MenuItem, Select, Stack, Tab, Tabs, TextField, Typography,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import PageTemplate from '@/components/common/PageTemplate';
import { useWorkspaceState } from '@/api/workspaceSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { simulatorApi } from '@/api/simulatorApi';
import { simulatorDraftRecord, useObservationDraft, useRecoveryDraft, RECOVERY_PARAMETER_DEFAULTS } from '@/api/simulatorDraft';
import {
  observationSession, recoverySession, OBSERVATION_ANALYSIS_LABEL,
  RECOVERY_ANALYSIS_LABEL,
} from '@/api/simulatorSession';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import type { Job } from '@/types/job';
import type { GenerateObservationRequest, InjectionRecoveryRequest, InjectionRecoveryView, ObservationInput, SimulatedObservationView } from '@/types/simulator';
import ObservationResults from './ObservationResults';
import PsdSimulation from './PsdSimulation';
import PulseRecovery from './PulseRecovery';
import RecoveryResults from './RecoveryResults';
import { observationInputs, recoveryInputs, RECOVERY_PARAMETERS, simulatorInteger } from './validation';
import { sameSimulatorRequest, useSimulatorAuthority } from './useSimulatorAuthority';

const observationValue = (source: ObservationInput) => JSON.stringify([source.name, source.result_id, source.backend_session_id]);
const inputError = (message: string) => ({ success: false, data: null, message, error: message });

function WorkerProgress({ running, job, cancel, label }: { running: boolean; job: Job | null; cancel: () => void; label: string }) {
  if (!running) return null;
  return job && ['pending', 'running'].includes(job.status)
    ? <Card variant="outlined"><CardContent><Stack spacing={1}>
      <Typography>{job.progress_message || 'Preparing the scientific worker'}</Typography>
      <LinearProgress variant="determinate" value={Math.max(0, Math.min(100, job.progress * 100))} />
      <Button color="warning" onClick={cancel}>{label}</Button>
    </Stack></CardContent></Card>
    : <Alert severity="info">Submitting the declared calculation to a scientific worker…</Alert>;
}

function ObservationWorkbench() {
  const draft = useObservationDraft();
  const runner = useAnalysisRunner<SimulatedObservationView>(OBSERVATION_ANALYSIS_LABEL);
  const job = useSyncExternalStore(observationSession.subscribe, observationSession.job, () => null);
  const epoch = captureBackendEpoch();
  const authority = useSimulatorAuthority(observationSession, JSON.stringify([epoch.version, 'observation']), false, draft.isCurrent);
  const queryClient = useQueryClient();
  const parsed = observationInputs(draft);
  const canGenerate = runner.backendAvailable && !runner.running && !parsed.error && parsed.recipe !== null && simulatorInteger(parsed.seed, 0, 4294967295);
  const currentInputs = { operation: 'simulate_observation', output_name: parsed.outputName, recipe: parsed.recipe, seed: parsed.seed };
  const generate = () => {
    const source = authority.capture();
    if (!source || !canGenerate || !parsed.recipe || parsed.seed === null) return;
    const submitted: Omit<GenerateObservationRequest, 'background'> = { output_name: parsed.outputName, recipe: parsed.recipe, seed: parsed.seed };
    const run = observationSession.begin();
    void runner.run(async () => {
      const response = await runBackgroundAnalysis<SimulatedObservationView>(() => simulatorApi.startGeneration(submitted), { onJob: (next) => observationSession.updateJob(run, next) });
      if (!isBackendEpochCurrent(run.epoch) || !observationSession.isSourceCurrent(source)) return inputError('The workspace changed during generation. Its response was not attached to this workspace.');
      if (response.success && response.data) {
        if (response.data.schema !== 'stingray-explorer.simulated-observation-view.v1' || response.data.name !== submitted.output_name || !sameSimulatorRequest(response.data.settings.requested, submitted)) return inputError('The returned observation does not match the submitted recipe and seed. The previous result was kept.');
        void queryClient.invalidateQueries({ queryKey: ['simulator-observations'] });
      }
      return response;
    }, { operation: 'simulate_observation', ...submitted });
  };
  const cancel = () => { if (authority.canCancel() && job) void jobApi.cancelJob(job.id); };
  const numberField = (field: Parameters<typeof draft.text>[0], label: string, helper?: string) => <TextField label={label} size="small" value={draft.text(field)} onChange={(event) => draft.update(field, event.target.value)} helperText={helper} />;
  return <Grid container spacing={3}>
    <Grid size={{ xs: 12, lg: 4 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
      <Typography variant="h6">Observation recipe</Typography>
      {numberField('outputName', 'Store observation as', 'Native datasets append _lc, _psd and optionally _events; choose a short unique name.')}
      <Stack direction="row" spacing={1}>{numberField('duration', 'Duration (s)')}{numberField('dt', 'Time bin (s)')}</Stack>
      {numberField('meanRate', 'Mean rate (counts/s)', 'Ensemble rate of the positive, piecewise-constant within-bin intensity.')}
      <Stack direction="row" spacing={1}>{numberField('redRms', 'Red-noise fractional rms')}{numberField('redTimescale', 'Red-noise timescale (s)')}</Stack>
      {numberField('qpoRms', 'Oscillator fractional rms', 'Zero gives the null oscillator control; each rms describes its isolated exponentiated component.')}
      <Stack direction="row" spacing={1}>{numberField('qpoFrequency', 'Oscillator centroid (Hz)')}{numberField('qpoFwhm', 'Latent oscillator FWHM (Hz)')}</Stack>
      {numberField('segmentSize', 'PSD segment length (s)')}
      <TextField label="Good-time intervals (s)" size="small" multiline minRows={2} value={draft.text('gtiText')} onChange={(event) => draft.update('gtiText', event.target.value)} helperText="Blank means full exposure. Enter JSON [[start,end],…] or one start,end pair per line; edges must align with complete bins." />
      <FormControlLabel control={<Checkbox checked={draft.flag('generateEvents')} onChange={(event) => draft.update('generateEvents', event.target.checked)} />} label="Generate event list" />
      {numberField('seed', 'Observation seed', 'Integer from 0 to 4,294,967,295; all generator streams are recorded.')}
      <Alert severity="info">The oscillator and red component define a log-Gaussian Cox process. Their combined intensity rms is not the quadrature sum of these controls. A realization need not have the requested ensemble mean or rms, and the latent width is not exact fitted-Lorentzian truth.</Alert>
      {draft.malformed ? <Alert severity="warning">The saved observation draft contains invalid values. They remain preserved until you repair them.</Alert> : null}
      {parsed.error ? <Alert severity="warning">{parsed.error}</Alert> : null}
      {!runner.backendAvailable ? <Alert severity="info">Wait for the backend before generation. Recorded observations remain visible.</Alert> : null}
      <Button variant="contained" disabled={!canGenerate} onClick={generate} startIcon={runner.running ? <CircularProgress size={16} /> : undefined}>Generate observation</Button>
      <Typography variant="caption">GTI-excluded counts remain hypothetical rather than measured zero flux. PSD construction preserves complete observing segments and can be unavailable even when the light curve is valid.</Typography>
    </Stack></CardContent></Card></Grid>
    <Grid size={{ xs: 12, lg: 8 }}><Stack spacing={2}>
      {runner.error ? <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert> : null}
      <WorkerProgress running={runner.running} job={job} cancel={cancel} label="Cancel generation" />
      {runner.result ? <ObservationResults result={runner.result} inputs={runner.resultInputs} currentInputs={currentInputs} identity={runner.resultIdentity} status={runner.resultStatus} warnings={runner.warnings} latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} /> : <Alert severity="info">Generate a declared observation to inspect its positive rate, realized counts and available power spectrum.</Alert>}
    </Stack></Grid>
  </Grid>;
}

function RecoveryWorkbench() {
  const draft = useRecoveryDraft();
  const runner = useAnalysisRunner<InjectionRecoveryView>(RECOVERY_ANALYSIS_LABEL);
  const job = useSyncExternalStore(recoverySession.subscribe, recoverySession.job, () => null);
  const epoch = captureBackendEpoch();
  const catalog = useQuery({ queryKey: ['simulator-observations', epoch.version], queryFn: simulatorApi.listObservations, enabled: runner.backendAvailable, retry: false, refetchOnWindowFocus: false });
  const sources = catalog.data?.success ? catalog.data.data ?? [] : [];
  const selected = draft.text('selectedObservation');
  const source = sources.find((item) => observationValue(item) === selected);
  const available = Boolean(source?.eligible && source.result_id);
  const missing = catalog.isSuccess && catalog.data?.success === true && selected !== '' && !available;
  const authority = useSimulatorAuthority(recoverySession, JSON.stringify([epoch.version, selected]), missing, draft.isCurrent);
  const parsed = recoveryInputs(draft, source?.recipe?.effective);
  const canRecover = runner.backendAvailable && available && !runner.running && !parsed.error;
  const currentInputs = {
    operation: 'qpo_recovery', observation_name: source?.name ?? '', expected_observation_id: source?.result_id ?? '',
    output_name: parsed.outputName, calibration_trials: parsed.calibrationTrials, null_trials: parsed.nullTrials,
    injection_trials: parsed.injectionTrials, injection_rms: parsed.injectionRms, alpha: parsed.alpha,
    localization_tolerance_hz: parsed.tolerance, min_freq: parsed.minimum, max_freq: parsed.maximum,
    parameters: parsed.parameters, seed: parsed.seed, max_iterations: parsed.maxIterations, starts: parsed.starts,
  };
  const chooseSource = (value: string) => {
    if (!authority.capture() || value === selected) return;
    recoverySession.selectSource(JSON.stringify([epoch.version, value]));
    draft.update('selectedObservation', value);
  };
  const recover = () => {
    const selectedSource = authority.capture();
    if (!selectedSource || !canRecover || !source || parsed.calibrationTrials === null || parsed.nullTrials === null || parsed.injectionTrials === null || parsed.alpha === null || parsed.minimum === null || parsed.maximum === null || parsed.seed === null || parsed.maxIterations === null || parsed.starts === null) return;
    const submitted: Omit<InjectionRecoveryRequest, 'background'> = {
      observation_name: source.name, expected_observation_id: source.result_id, output_name: parsed.outputName,
      calibration_trials: parsed.calibrationTrials, null_trials: parsed.nullTrials, injection_trials: parsed.injectionTrials,
      injection_rms: parsed.injectionRms, alpha: parsed.alpha, localization_tolerance_hz: parsed.tolerance,
      min_freq: parsed.minimum, max_freq: parsed.maximum, parameters: parsed.parameters, seed: parsed.seed,
      max_iterations: parsed.maxIterations, starts: parsed.starts,
    };
    const run = recoverySession.begin();
    void runner.run(async () => {
      const response = await runBackgroundAnalysis<InjectionRecoveryView>(() => simulatorApi.startRecovery(submitted), { onJob: (next) => recoverySession.updateJob(run, next) });
      if (!isBackendEpochCurrent(run.epoch) || !recoverySession.isSourceCurrent(selectedSource)) return inputError('The selected observation or workspace changed during recovery. Its response was not attached to the current selection.');
      if (response.success && response.data && (
        response.data.schema !== 'stingray-explorer.qpo-recovery-view.v1' || response.data.name !== submitted.output_name ||
        response.data.parent_observation.name !== source.name || response.data.parent_observation.result_id !== source.result_id || response.data.parent_observation.backend_session_id !== source.backend_session_id ||
        !sameSimulatorRequest(response.data.settings.requested, submitted)
      )) return inputError('The returned recovery belongs to different observing inputs or search settings. The previous result was kept.');
      return response;
    }, { operation: 'qpo_recovery', ...submitted });
  };
  const cancel = () => { if (authority.canCancel() && job) void jobApi.cancelJob(job.id); };
  const numberField = (field: Parameters<typeof draft.text>[0], label: string, helper?: string) => <TextField label={label} size="small" value={draft.text(field)} onChange={(event) => draft.update(field, event.target.value)} helperText={helper} />;
  const rawParameters = draft.value('parameters');
  const updateParameter = (name: string, field: string, value: string | boolean) => {
    const previous = simulatorDraftRecord(draft.value('parameters')) ? draft.value('parameters') as Record<string, unknown> : {};
    const row = simulatorDraftRecord(previous[name]) ? previous[name] as Record<string, unknown> : {};
    draft.update('parameters', { ...previous, [name]: { ...row, [field]: value } });
  };
  return <Grid container spacing={3}>
    <Grid size={{ xs: 12, lg: 4 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
      <Typography variant="h6">Disjoint recovery experiment</Typography>
      <FormControl size="small" fullWidth><InputLabel id="recovery-observation-label">Stored observation</InputLabel>
        <Select labelId="recovery-observation-label" label="Stored observation" value={selected} disabled={!runner.backendAvailable || catalog.isPending} onChange={(event) => chooseSource(event.target.value)}>
          <MenuItem value="">Choose an observing design</MenuItem>
          {selected && !source ? <MenuItem value={selected} disabled>Saved observation unavailable in the current backend</MenuItem> : null}
          {sources.map((item) => <MenuItem key={observationValue(item)} value={observationValue(item)} disabled={!item.eligible || !item.result_id}>{item.name}{!item.eligible ? ` — ${item.reason ?? 'unavailable recipe'}` : ''}</MenuItem>)}
        </Select>
      </FormControl>
      <Button size="small" disabled={!runner.backendAvailable || catalog.isFetching} onClick={() => void catalog.refetch()}>Refresh observations</Button>
      {catalog.error || (catalog.data && !catalog.data.success) ? <Alert severity="error">{catalog.error instanceof Error ? catalog.error.message : catalog.data?.message || 'Observation recipes could not be loaded.'}</Alert> : null}
      {source && !source.eligible ? <Alert severity="warning">{source.reason}</Alert> : null}
      {source?.warnings.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
      <Alert severity="info">Only the selected example's immutable observing recipe is reused. Calibration-null, held-out null and every injection level use disjoint random streams. No MCMC is nested in the experiment.</Alert>
      {numberField('outputName', 'Store recovery as')}
      {numberField('calibrationTrials', 'Calibration trials', '32–2,048 independent null realizations for one frozen threshold')}
      <Stack direction="row" spacing={1}>{numberField('nullTrials', 'Held-out null trials')}{numberField('injectionTrials', 'Trials per injection level')}</Stack>
      {numberField('injectionRms', 'Injection rms levels', '1–8 distinct component rms levels in (0,1], separated by commas')}
      {numberField('alpha', 'Tail probability alpha', '0.01–0.5; calibration count must resolve the declared upper rank')}
      {numberField('localizationTolerance', 'Localization tolerance (Hz)', 'Blank uses the parent generator FWHM; localization also requires a threshold exceedance.')}
      {numberField('seed', 'Recovery seed')}
      <Accordion disableGutters elevation={0} sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
        <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography variant="body2">Fit and search controls</Typography></AccordionSummary>
        <AccordionDetails><Stack spacing={2}>
          <Typography variant="body2">The default working continuum is constant noise. You can free its power-law parameters here. The experiment measures this declared search's behavior for the chosen red-noise/oscillator generator.</Typography>
          {numberField('minFreq', 'Minimum fit frequency (Hz)')}{numberField('maxFreq', 'Maximum fit frequency (Hz)')}
          <Stack direction="row" spacing={1}>{numberField('maxIterations', 'Maximum iterations')}{numberField('starts', 'Deterministic starts')}</Stack>
          {RECOVERY_PARAMETERS.map(({ name, label }) => {
            const row = simulatorDraftRecord(rawParameters) && simulatorDraftRecord(rawParameters[name]) ? rawParameters[name] as Record<string, unknown> : {};
            return <Stack key={name} spacing={1} sx={{ p: 1.5, border: 1, borderColor: 'divider', borderRadius: 1 }}>
              <Typography variant="subtitle2">{label}</Typography>
              <TextField label="Starting value" size="small" value={typeof row.value === 'string' ? row.value : ''} slotProps={{ htmlInput: { 'aria-label': `${label} starting value` } }} onChange={(event) => updateParameter(name, 'value', event.target.value)} />
              <Stack direction="row" spacing={1}>
                <TextField label="Lower bound" size="small" value={typeof row.lower === 'string' ? row.lower : ''} slotProps={{ htmlInput: { 'aria-label': `${label} lower bound` } }} onChange={(event) => updateParameter(name, 'lower', event.target.value)} />
                <TextField label="Upper bound" size="small" value={typeof row.upper === 'string' ? row.upper : ''} slotProps={{ htmlInput: { 'aria-label': `${label} upper bound` } }} onChange={(event) => updateParameter(name, 'upper', event.target.value)} />
              </Stack>
              <FormControlLabel control={<Checkbox checked={row.fixed === true} onChange={(event) => updateParameter(name, 'fixed', event.target.checked)} />} label={`Fix ${label}`} />
            </Stack>;
          })}
          <Button size="small" onClick={() => draft.update('parameters', RECOVERY_PARAMETER_DEFAULTS)}>Reset fit parameters</Button>
        </Stack></AccordionDetails>
      </Accordion>
      {parsed.rows !== null ? <Typography variant="body2">Requested rows: {parsed.rows.toLocaleString()}, including every failed trial. Decisions use the strict rule statistic &gt; frozen threshold.</Typography> : null}
      {draft.malformed ? <Alert severity="warning">The saved recovery draft contains invalid values. Repair them explicitly before running an experiment.</Alert> : null}
      {parsed.error ? <Alert severity="warning">{parsed.error}</Alert> : null}
      {!runner.backendAvailable ? <Alert severity="info">Wait for the backend before recovery. Recorded experiments remain visible.</Alert> : null}
      <Button variant="contained" disabled={!canRecover} onClick={recover} startIcon={runner.running ? <CircularProgress size={16} /> : undefined}>Run injection recovery</Button>
      <Typography variant="caption">Failed generation, PSD and fit outcomes remain in their requested groups. Calibration failure can leave the threshold unavailable; inputs are never changed automatically to obtain a passing experiment.</Typography>
    </Stack></CardContent></Card></Grid>
    <Grid size={{ xs: 12, lg: 8 }}><Stack spacing={2}>
      {runner.error ? <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert> : null}
      <WorkerProgress running={runner.running} job={job} cancel={cancel} label="Cancel recovery" />
      {runner.result ? <RecoveryResults result={runner.result} inputs={runner.resultInputs} currentInputs={currentInputs} identity={runner.resultIdentity} status={runner.resultStatus} warnings={runner.warnings} latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} /> : <Alert severity="info">Select a stored observing design and declare calibration, held-out and injection groups. Its source realization is never reused as a trial.</Alert>}
    </Stack></Grid>
  </Grid>;
}

export default function SimulatorWorkbench() {
  const [selectedTab, setSelectedTab] = useWorkspaceState('Simulator:activeTab', 0);
  const tab = selectedTab === 1 || selectedTab === 2 || selectedTab === 3 ? selectedTab : 0;
  return <PageTemplate title="Simulator" description="Generate observations from models or spectra and measure QPO or pulse recovery" category="Simulation" status="ready">
    <Stack spacing={3}>
      <Tabs variant="scrollable" value={tab} onChange={(_, next: number) => setSelectedTab(next)} aria-label="Simulator workflows">
        <Tab label="Generate observation" id="observation-tab" aria-controls="observation-panel" />
        <Tab label="Injection recovery" id="recovery-tab" aria-controls="recovery-panel" />
        <Tab label="Simulate from PSD" id="psd-tab" aria-controls="psd-panel" />
        <Tab label="Pulse recovery" id="pulse-tab" aria-controls="pulse-panel" />
      </Tabs>
      {tab === 0 ? <section role="tabpanel" id="observation-panel" aria-labelledby="observation-tab"><ObservationWorkbench /></section>
        : tab === 1 ? <section role="tabpanel" id="recovery-panel" aria-labelledby="recovery-tab"><RecoveryWorkbench /></section>
          : tab === 2 ? <section role="tabpanel" id="psd-panel" aria-labelledby="psd-tab"><PsdSimulation /></section>
            : <section role="tabpanel" id="pulse-panel" aria-labelledby="pulse-tab"><PulseRecovery /></section>}
    </Stack>
  </PageTemplate>;
}
