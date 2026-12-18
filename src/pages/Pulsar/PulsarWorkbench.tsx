import { useSyncExternalStore } from 'react';
import { useNavigate } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Card, CardContent, Checkbox, CircularProgress, FormControlLabel, FormControl, Grid, InputLabel, LinearProgress, MenuItem, Select, Stack, TextField, Typography } from '@mui/material';
import PageTemplate from '@/components/common/PageTemplate';
import { usePulsarDraft, prefillPulsarDraft, type PulsarDraft } from '@/api/pulsarDraft';
import { pulsarApi } from '@/api/pulsarApi';
import { PULSAR_LABELS, pulsarSessions, type PulsarOperation } from '@/api/pulsarSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { analysisRuntimeState } from '@/api/projectResults';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { EVENT_LISTS_QUERY_KEY, useEventLists } from '@/hooks/useEventLists';
import { useBackendContext } from '@/context/BackendContext';
import type { EventListSummary } from '@/api/dataApi';
import type { PulsarView } from '@/types/pulsar';
import { pulsarInputs } from './validation';
import { samePulsarRequest, usePulsarAuthority } from './usePulsarAuthority';
import PulsarResults from './PulsarResults';
import PulsedFraction from './PulsedFraction';
import SpinEphemeris from './SpinEphemeris';
import TimingCorrections from './PeriodSearch/TimingCorrections';
import PulsarScan from './PeriodSearch/PulsarScan';
import PhaseDispersion from './PeriodSearch/PhaseDispersion';

const TITLES = { search: 'Period Search', fold: 'Phase Folding', phaseogram: 'Phaseogram' };
const RUN_LABELS = { search: 'Search periods', fold: 'Fold events', phaseogram: 'Create phaseogram' };
const CANCEL_LABELS = { search: 'Cancel search', fold: 'Cancel folding', phaseogram: 'Cancel phaseogram' };
const KIND = { search: 'pulsar_search', fold: 'pulsar_fold', phaseogram: 'pulsar_phaseogram' } as const;
const sourceValue = (source: EventListSummary) => JSON.stringify([source.name, source.dataset_id]);
const refusal = (message: string) => ({ success: false, data: null, message, error: message });

export default function PulsarWorkbench({ operation }: { operation: PulsarOperation }) {
  const draft = usePulsarDraft(operation);
  const runner = useAnalysisRunner<PulsarView>(PULSAR_LABELS[operation]);
  const session = pulsarSessions[operation];
  const job = useSyncExternalStore(session.subscribe, session.job, () => null);
  const catalog = useEventLists();
  const sources = catalog.data ?? [];
  const selected = draft.text('selectedSource');
  const source = sources.find((item) => sourceValue(item) === selected);
  const epoch = captureBackendEpoch();
  const { generation } = useBackendContext();
  const queryClient = useQueryClient();
  const queryKey = generation === null ? EVENT_LISTS_QUERY_KEY : [...EVENT_LISTS_QUERY_KEY, generation, epoch.version];
  const authority = usePulsarAuthority(session, JSON.stringify([epoch.version, selected]), catalog.isSuccess && selected !== '' && !source, draft.isCurrent);
  const parsed = pulsarInputs(operation, draft, source);
  const canRun = runner.backendAvailable && !runner.running && Boolean(source?.dataset_id) && source!.n_events <= 1_000_000 && parsed.request !== null;
  const navigate = useNavigate();
  const currentInputs = parsed.request ? { operation: KIND[operation], ...parsed.request } : null;
  const liveSource = (name: string, id: string) => queryClient.getQueryData<EventListSummary[]>(queryKey)?.find((item) => item.name === name && item.dataset_id === id);

  const chooseSource = (value: string) => {
    if (!authority.capture() || value === selected) return;
    session.selectSource(JSON.stringify([epoch.version, value]));
    draft.update('selectedSource', value);
  };
  const run = () => {
    const capturedSource = authority.capture();
    if (!capturedSource || !canRun || !source?.dataset_id || !parsed.request || !liveSource(source.name, source.dataset_id)) return;
    const submitted = parsed.request;
    const sourceId = source.dataset_id;
    const ownedRun = session.begin();
    void runner.run(async () => {
      const response = await runBackgroundAnalysis<PulsarView>(() => pulsarApi.start(operation, submitted), { onJob: (next) => session.updateJob(ownedRun, next) });
      if (!isBackendEpochCurrent(ownedRun.epoch) || !session.isSourceCurrent(capturedSource)) return refusal('The source selection or workspace changed while the calculation was running. Its response was not attached to this workspace.');
      if (response.success && response.data) {
        const result = response.data;
        if (result.schema !== `stingray-explorer.${KIND[operation].replaceAll('_', '-')}-view.v1` || result.kind !== KIND[operation] ||
          result.name !== submitted.output_name || result.source_event_list?.name !== source.name || result.source_event_list?.result_id !== sourceId ||
          !samePulsarRequest(result.settings?.requested, submitted)) {
          return refusal('The returned Pulsar result does not match the submitted source, timing solution or search settings. The previous successful result was kept.');
        }
        const currentCatalog = queryClient.getQueryData<EventListSummary[]>(queryKey);
        if (currentCatalog && !currentCatalog.some((item) => item.name === source.name && item.dataset_id === sourceId)) {
          return refusal('The input event list was removed or replaced while this calculation was running. The previous successful result was kept.');
        }
      }
      return response;
    }, { operation: KIND[operation], ...submitted });
  };
  const cancel = () => {
    if (authority.canCancel() && job && session.job()?.id === job.id && ['pending', 'running'].includes(job.status)) void jobApi.cancelJob(job.id);
  };
  const result = runner.result;
  const resultSource = result ? sources.find((item) => item.name === result.source_event_list.name && item.dataset_id === result.source_event_list.result_id) : null;
  const canHandoff = Boolean(result && !runner.resultStale && runner.backendAvailable && resultSource && result.display.full_record_verified);
  const handoff = (destination: 'fold' | 'phaseogram', frequency: number) => {
    if (!authority.capture() || !canHandoff || !result || !Number.isFinite(frequency) || frequency <= 0 ||
      analysisRuntimeState(PULSAR_LABELS[operation]).resultIdentity?.resultId !== result.result_id ||
      !liveSource(result.source_event_list.name, result.source_event_list.result_id)) return;
    const requested = result.settings.requested;
    const spinEphemeris = 'spin_ephemeris' in requested ? requested.spin_ephemeris ?? '' : '';
    prefillPulsarDraft(destination, {
      spinEphemeris,
      selectedSource: JSON.stringify([result.source_event_list.name, result.source_event_list.result_id]),
      frequency: String(frequency), referenceTime: spinEphemeris && requested.reference_time
        ? requested.reference_time : result.settings.effective.reference_time,
      fdot: String(result.settings.effective.fdot ?? 0),
      fddot: String(result.settings.effective.fddot ?? 0),
      nbin: String(result.settings.effective.nbin),
    });
    navigate(destination === 'fold' ? '/pulsar/folding' : '/pulsar/phaseogram');
  };
  const field = (key: keyof PulsarDraft, label: string, helper?: string) => <TextField label={label} size="small" value={draft.text(key)} onChange={(event) => draft.update(key, event.target.value)} helperText={helper} />;

  return <PageTemplate title={TITLES[operation]} description={operation === 'search' ? 'Search a declared frequency grid and inspect coherent pulse candidates.' : operation === 'fold' ? 'Fold photon arrival times using a frequency and optional spin derivatives.' : 'Inspect pulse phase evolution with the recorded observing exposure.'} category="Pulsar Analysis" status="ready">
    {operation === 'search' && <PhaseDispersion />}
    <Grid container spacing={3}>
      <Grid size={{ xs: 12, lg: 4 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
        <Typography variant="h6">{operation === 'search' ? 'Frequency search' : 'Timing solution'}</Typography>
        <FormControl size="small" fullWidth><InputLabel id={`pulsar-${operation}-source`}>Event list</InputLabel>
          <Select labelId={`pulsar-${operation}-source`} label="Event list" value={selected} disabled={!runner.backendAvailable || catalog.isPending} onChange={(event) => chooseSource(event.target.value)}>
            <MenuItem value="">Choose a loaded event list</MenuItem>
            {selected && !source ? <MenuItem value={selected} disabled>Saved source unavailable in the current backend</MenuItem> : null}
            {sources.map((item) => <MenuItem key={sourceValue(item)} value={sourceValue(item)} disabled={!item.dataset_id || item.n_events > 1_000_000}>{item.name} ({item.n_events.toLocaleString()} events){!item.dataset_id ? ' — identity unavailable' : item.n_events > 1_000_000 ? ' — exceeds photon limit' : ''}</MenuItem>)}
          </Select>
        </FormControl>
        <Button size="small" disabled={!runner.backendAvailable || catalog.isFetching} onClick={() => void catalog.refetch()}>Refresh event lists</Button>
        {catalog.error ? <Alert severity="error">{catalog.error instanceof Error ? catalog.error.message : 'The event-list catalog could not be loaded.'}</Alert> : null}
        {!catalog.isPending && sources.length === 0 ? <Alert severity="info">Load an event list in Data Ingestion, or generate native events in the Simulator, before running Pulsar analysis.</Alert> : null}
        {selected && !source ? <Alert severity="warning">The selected source is unavailable or its immutable identity changed. Choose a current event list explicitly.</Alert> : null}
        {operation === 'search' && <TimingCorrections source={source} sources={sources} select={row => chooseSource(sourceValue(row))} />}
        {source?.pulsar_clock_warnings?.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
        {source?.gti_warnings?.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
        {source?.stingray_warnings?.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
        {field('outputName', 'Store result as', 'Choose a unique name for this complete scientific product.')}
        {operation !== 'search' && <SpinEphemeris operation={operation} source={source}
          active={draft.text('spinEphemeris')} available={runner.backendAvailable && !runner.running}
          canApply={() => Boolean(source?.dataset_id && liveSource(source.name, source.dataset_id) && authority.capture())} />}
        {field('referenceTime', 'Reference epoch (s)', 'Decimal seconds relative to the input MJD reference. Blank uses the first GTI start; the exact epoch is recorded.')}
        {operation === 'search' ? <>
          <Stack direction="row" spacing={1}>{field('frequencyMin', 'Minimum frequency (Hz)')}{field('frequencyMax', 'Maximum frequency (Hz)')}</Stack>
          {field('frequencyCount', 'Frequency samples', '2–8,192 evenly spaced samples, including both bounds. These are not independent-trial counts.')}
          <FormControl size="small"><InputLabel id="pulsar-search-method">Search method</InputLabel><Select labelId="pulsar-search-method" label="Search method" value={draft.text('method')} onChange={(event) => draft.update('method', event.target.value)}>
            {!['epoch_folding', 'z2_n', 'h_test'].includes(draft.text('method')) ? <MenuItem value={draft.text('method')} disabled>Unsupported saved method</MenuItem> : null}
            <MenuItem value="epoch_folding">Epoch folding</MenuItem><MenuItem value="z2_n">Z²ₙ (unbinned)</MenuItem><MenuItem value="h_test">H-test (adaptive)</MenuItem>
          </Select></FormControl>
          <FormControl size="small">
            <InputLabel id="pulsar-calibration">Search-wide calibration</InputLabel>
            <Select labelId="pulsar-calibration" label="Search-wide calibration" value={draft.text('calibration')} onChange={(event) => draft.update('calibration', event.target.value)}>
              {!['off', 'poisson'].includes(draft.text('calibration')) ? <MenuItem disabled value={draft.text('calibration')}>Unsupported saved calibration</MenuItem> : null}
              <MenuItem value="off">Off</MenuItem>
              <MenuItem value="poisson">Conditional Poisson</MenuItem>
            </Select>
          </FormControl>
          {draft.text('calibration') === 'poisson' ? <>
            <Alert severity="warning">Use only for a grid chosen in advance, with continuous photon times and a constant rate within fixed GTIs. A grid chosen from a peak in these same data introduces additional trials. Red noise and dead time are outside this model.</Alert>
            {field('simulations', 'Null simulations', '99–4,095 independent observations with the same photon count.')}
            {field('seed', 'Simulation seed', 'Integer from 0 to 4,294,967,295.')}
          </> : null}
          {draft.text('method') === 'z2_n' ? <FormControlLabel label="Refine strongest peak" control={<Checkbox checked={draft.text('refinePeak') === 'on'} onChange={(_, checked) => draft.update('refinePeak', checked ? 'on' : 'off')} />} /> : null}
          {field('nharm', 'Harmonics', '1–16. Sets the fixed Z²ₙ order or maximum H-test order.')}
        </> : field('frequency', 'Frequency (Hz)', 'Frequency at the reference epoch, from 1e-12 to 1e6 Hz.')}
        {field('fdot', 'Frequency derivative (Hz/s)', 'At the reference epoch. Use zero for no drift.')}
        {field('fddot', 'Second derivative (Hz/s²)', 'Both derivatives stay fixed across a frequency search.')}
        {field('nbin', 'Phase bins', '4–256 bins. Z²ₙ and H use individual event phases, phase bins describe the accompanying profiles.')}
        {operation === 'phaseogram' ? field('nt', 'Time bins', '1–512 bins across the elapsed observing window, including gaps.') : null}
        {operation === 'phaseogram' ? <FormControlLabel label="Measure pulse arrival times" control={<Checkbox checked={draft.text('measureArrivals') === 'on'} onChange={(_, checked) => draft.update('measureArrivals', checked ? 'on' : 'off')} />} /> : null}
        <Alert severity="info">This workflow uses the complete selected EventList and explicit GTIs. Use Data Ingestion to create a filtered event list first. Searching and folding use the selected clock without further correction.</Alert>
        {draft.malformed ? <Alert severity="warning">The saved Pulsar draft contains invalid fields. They remain preserved until you repair them.</Alert> : null}
        {parsed.error ? <Alert severity="warning">{parsed.error}</Alert> : null}
        {!runner.backendAvailable ? <Alert severity="info">Wait for the backend before running. Recorded Pulsar results remain visible.</Alert> : null}
        <Button variant="contained" disabled={!canRun} onClick={run} startIcon={runner.running ? <CircularProgress size={16} /> : undefined}>{RUN_LABELS[operation]}</Button>
        <Typography variant="caption">The worker checks photon, frequency, harmonic and phase-exposure budgets before allocation. Sparse or unevenly exposed data can have descriptive statistics without a supported probability reference.</Typography>
      </Stack></CardContent></Card></Grid>
      <Grid size={{ xs: 12, lg: 8 }}><Stack spacing={2}>
        {operation === 'search' && <PulsarScan source={source} draft={draft}
          isCurrent={() => Boolean(source?.dataset_id && liveSource(source.name, source.dataset_id) && authority.capture())} />}
        {operation === 'fold' && <PulsedFraction source={source}
          draft={parsed.request && 'frequency' in parsed.request ? parsed.request : null}
          isCurrent={() => Boolean(source?.dataset_id && liveSource(source.name, source.dataset_id) && authority.capture())} />}
        {runner.error ? <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert> : null}
        {runner.running ? job && ['pending', 'running'].includes(job.status) ? <Card variant="outlined"><CardContent><Stack spacing={1}>
          <Typography>{job.progress_message || 'Preparing the Pulsar worker'}</Typography><LinearProgress variant="determinate" value={Math.max(0, Math.min(100, job.progress * 100))} />
          <Button color="warning" onClick={cancel}>{CANCEL_LABELS[operation]}</Button>
        </Stack></CardContent></Card> : <Alert severity="info">Submitting the declared timing calculation to a scientific worker…</Alert> : null}
        {result ? <PulsarResults operation={operation} result={result} inputs={runner.resultInputs} currentInputs={currentInputs} identity={runner.resultIdentity} status={runner.resultStatus} warnings={runner.warnings} cancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} canHandoff={canHandoff} handoff={handoff} />
          : <Alert severity="info">{operation === 'search' ? 'Search a declared frequency grid to inspect candidate pulse frequencies.' : operation === 'fold' ? 'Select an event list and timing solution to inspect its folded pulse profile.' : 'Select an event list and timing solution to inspect pulse phase against observing time.'}</Alert>}
      </Stack></Grid>
    </Grid>
  </PageTemplate>;
}
